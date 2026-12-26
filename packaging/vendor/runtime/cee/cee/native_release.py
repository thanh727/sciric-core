"""Promote a scoped plugin through its existing local Codex marketplace."""

import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import tomllib

from . import evolution, runtime, service, targets, upgrade
from .store import digest, encode, identifier, now
from .topic_history import RPC


DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_native_releases (
        candidate TEXT PRIMARY KEY, target TEXT NOT NULL, stage TEXT NOT NULL,
        record TEXT NOT NULL, updated TEXT NOT NULL)""",
)
FIELDS = {'mode','package','marketplace','root','path','codex_home','skill'}


def validate_policy(policy):
    if (not isinstance(policy,dict) or set(policy) != FIELDS or policy['mode'] != 'local_marketplace'
            or not all(identifier(policy[f]) for f in ('package','marketplace','skill'))
            or policy['package'] == 'cee' or policy['marketplace'] == 'cee-local'):
        raise ValueError('a distinct scoped Codex local marketplace is required')
    targets.relative(policy['path'])
    for field in ('root','codex_home'):
        path = Path(policy[field])
        if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
            raise ValueError('release policy requires exact local directories')
    return policy


def write_stage(registry, candidate, target, stage, record):
    with registry.connection() as db:
        db.execute('INSERT OR REPLACE INTO evolution_native_releases VALUES (?,?,?,?,?)',
                   (candidate,target,stage,encode(record),now()))
        if stage in ('native_verified','rolled_back'):
            targets.history_event(db,target,stage,{'candidate':candidate,'source_commit':record['commit']})


def release_entry(db, candidate):
    row = db.execute('SELECT stage,record FROM evolution_native_releases WHERE candidate=?',(candidate,)).fetchone()
    return (row[0],json.loads(row[1])) if row else (None,None)


def config(home):
    return tomllib.loads((home/'config.toml').read_text())


def scope(policy):
    from scripts.deploy_macos import CLI, DESKTOP
    validate_policy(policy)
    root = runtime.private_directory(policy['root'])
    home = runtime.private_directory(policy['codex_home'])
    source = root / policy['path']
    if source.resolve(strict=True) != source or not source.is_dir() or source.stat().st_uid != os.getuid():
        raise ValueError('registered marketplace package has an unexpected source path')
    market, package = policy['marketplace'],policy['package']
    document = json.loads((root/'.agents/plugins/marketplace.json').read_text())
    plugin = f'{package}@{market}'
    plugins = document.get('plugins',[])
    target = [x for x in plugins if x.get('name') == package]
    if (document.get('name') != market or len(target) != 1 or
            target[0].get('source') != {'source':'local','path':'./'+policy['path']}):
        raise ValueError('marketplace does not serve the registered local package')
    configured = config(home)
    registration = configured.get('marketplaces',{}).get(market,{})
    if registration.get('source_type') != 'local' or registration.get('source') != str(root) or configured.get(
            'plugins',{}).get(plugin,{}).get('enabled') is not True:
        raise ValueError('the exact marketplace and plugin must already be installed and enabled')
    return CLI,DESKTOP,home,source,plugin


def inspect(binary, home, workspace, policy, version, files):
    cache = home/'plugins/cache'/policy['marketplace']/policy['package']/version
    if upgrade.tree(cache) != files:
        raise ValueError('installed native plugin files differ from the package')
    skill = f"{policy['package']}:{policy['skill']}"
    expected = cache/'skills'/policy['skill']/'SKILL.md'
    with RPC(binary,workspace,home) as rpc:
        rpc.call('initialize',{'clientInfo':{'name':'cee-release-verifier','version':'1'}})
        rpc.call('initialized')
        data = rpc.call('skills/list',{'cwds':[str(workspace)],'forceReload':True})['data']
    found = [item for row in data for item in row['skills'] if item['name'] == skill and item['enabled']]
    if len(found) != 1 or Path(found[0]['path']).resolve(strict=True) != expected:
        raise ValueError('native runtime did not discover the exact enabled skill version')
    return {'client':Path(binary).as_posix(),'version':version,'skill':skill}


def source_commit(registry, identity, descriptor, receipt):
    """Create a named Git source candidate without updating the active checkout."""
    repo = targets.source_path(descriptor['source']['repository'])
    files = upgrade.tree(Path(receipt['package']))
    if upgrade.verify(files)[1] != receipt['manifest']:
        raise ValueError('candidate package changed before source integration')
    files.pop(upgrade.MARKER)
    baseline = descriptor['source']['commit']
    ref = f"refs/heads/cee-evolution/{descriptor['target']}/{identity[:16]}"
    env = os.environ | {'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0'}

    def git(directory,*args,check=True):
        return subprocess.run(['git','-C',str(directory),'-c','core.hooksPath=/dev/null','-c','core.autocrlf=false',*args],
                              env=env,capture_output=True,text=True,timeout=30,check=check).stdout.strip()

    if any(line.startswith('100755 ') for line in git(repo,'ls-tree','-r',baseline).splitlines()):
        raise ValueError('native promotion requires a package without executable-mode dependencies')
    commit = git(repo,'rev-parse','--verify',ref,check=False)
    if not commit:
        with TemporaryDirectory(dir=registry.directory,prefix='source-candidate-') as temporary:
            root = Path(temporary)
            checkout = root/'checkout'
            evolution.materialize(checkout,files)
            git(checkout,'init','-q')
            git(checkout,'fetch','--no-tags','--no-write-fetch-head',str(repo),baseline)
            git(checkout,'update-ref','HEAD',baseline)
            git(checkout,'add','--force','--all')
            git(checkout,'-c','user.name=CEE','-c','user.email=cee@localhost','commit','-qm',
                f"Prepare {descriptor['scope']['package']} {receipt['scope']['version']} from validated evidence")
            commit = git(checkout,'rev-parse','HEAD')
            git(repo,'fetch','--no-tags','--no-write-fetch-head',str(checkout),commit)
        spec = {'scope':receipt['scope'],'source':descriptor['source'] | {'commit':commit}}
        evolution.snapshot(spec)
        git(repo,'update-ref',ref,commit,'0'*40)
    if git(repo,'rev-parse',f'{commit}^') != baseline:
        raise ValueError('source commit does not advance the enrolled baseline')
    evolution.snapshot({'scope':receipt['scope'],'source':descriptor['source'] | {'commit':commit}})
    return commit,ref


def install(cli, desktop, home, workspace, plugin, policy, version, files, expected_config):
    from scripts.verify_runtime import run
    run(cli,home,workspace,'plugin','remove',plugin)
    run(cli,home,workspace,'plugin','add',plugin)
    if config(home) != expected_config:
        raise ValueError('native plugin installation changed configured activation or unrelated settings')
    return [inspect(binary,home,workspace,policy,version,files) for binary in (cli,desktop)]


def transfer(source, staged):
    # Rename within the marketplace filesystem. Keep the prior source as a verified journal copy.
    with TemporaryDirectory(dir=source.parent,prefix='.cee-promote-') as folder:
        saved = Path(folder)/'prior'
        pending = Path(folder)/'next'
        shutil.copytree(staged,pending)
        source.rename(saved)
        try:
            pending.rename(source)
        except OSError:
            saved.rename(source)
            raise


def promote(registry, identity):
    """Run within an owner-authorized release window for the target, never from a turn hook."""
    with service.lock(registry,'native-plugin-release.lock'):
        with registry.connection() as db:
            name,key,descriptor,state,receipt = evolution.load_plan(db,identity)
            spec = evolution.check_plan(db,name,key,descriptor)
            row = db.execute('SELECT policy FROM evolution_policies WHERE target=? AND scope=?',(name,key)).fetchone()
            if state != 'validated' or not row or 'package' not in receipt:
                raise ValueError('native promotion requires a validated candidate and an exact local policy')
            authorized = json.loads(row[0])
            if (authorized['lesson'],authorized['revision']) != (descriptor['lesson'],descriptor['revision']):
                raise ValueError('candidate does not match the scoped release policy')
            policy = authorized['release']
            existing,_ = release_entry(db,identity)
            if existing:
                raise ValueError('candidate already has a release journal')
        if (not isinstance(policy,dict) or policy['package'] != spec['scope']['package']
                or policy['skill'] != spec['scope']['skill']):
            raise ValueError('the release policy does not cover this exact skill')
        cli,desktop,home,source,plugin = scope(policy)
        baseline = evolution.snapshot(spec)
        prior = upgrade.tree(source)
        if {k:v for k,v in prior.items() if k != upgrade.MARKER} != baseline:
            raise ValueError('native marketplace source does not match the current enrolled release')
        for binary in (cli,desktop):
            inspect(binary,home,source,policy,spec['scope']['version'],prior)
        manifest = upgrade.verify(upgrade.tree(Path(receipt['package'])))[0]
        # Reuse exact Owner and package gates, including recovery authority, before touching Codex.
        for kind in ('approve_upgrade','accept_package','approve_rollback'):
            attestation = upgrade._attest(registry,kind,receipt['scope'],manifest,receipt['manifest'],name)
            if kind == 'accept_package' and 'package_regression' not in attestation['gates']:
                raise ValueError('target package regression acceptance is required')
        commit,ref = source_commit(registry,identity,descriptor,receipt)
        folder = registry.directory/'native-release'/identity
        folder.mkdir(parents=True,mode=0o700)
        evolution.materialize(folder/'prior',prior)
        expected = config(home)
        record = {'policy':policy,'prior_version':spec['scope']['version'],'prior_tree':digest_file_tree(prior),
                  'commit':commit,'ref':ref,'version':receipt['scope']['version'],
                  'manifest':receipt['manifest'],'config':digest(expected),
                  'config_without_plugin':config_without_plugin(expected,plugin)}
        write_stage(registry,identity,name,'installing',record)
        try:
            with service.lock(registry,'target-policy.lock'):
                with registry.connection() as db:
                    evolution.check_plan(db,name,key,descriptor)
                    if db.execute('SELECT policy FROM evolution_policies WHERE target=? AND scope=?',
                                  (name,key)).fetchone() != row or config(home) != expected:
                        raise ValueError('release policy or runtime configuration changed')
                transfer(source,Path(receipt['package']))
                files = upgrade.tree(source)
                if upgrade.verify(files)[1] != record['manifest']:
                    raise ValueError('native source package was changed')
                record['clients'] = install(cli,desktop,home,source,plugin,policy,record['version'],files,expected)
            evolution.activate(registry,identity)
            evolution.adopt(registry,identity,commit)
            write_stage(registry,identity,name,'native_verified',record)
        except Exception:
            restore(registry,identity,name,record,receipt)
            raise
        return {'stage':'native_verified','live_outcome':'unobserved',**record}


def digest_file_tree(files):
    from hashlib import sha256
    return digest({path:sha256(data).hexdigest() for path,data in files.items()})


def config_without_plugin(document,plugin):
    return digest(document | {'plugins':{k:v for k,v in document.get('plugins',{}).items() if k != plugin}})


def restore(registry,identity,name,record,receipt):
    from scripts.deploy_macos import CLI, DESKTOP
    policy = record['policy']
    validate_policy(policy)
    home = runtime.private_directory(policy['codex_home'])
    source = runtime.private_directory(policy['root'])/policy['path']
    plugin = f"{policy['package']}@{policy['marketplace']}"
    folder = registry.directory/'native-release'/identity
    prior = upgrade.tree(folder/'prior')
    current = config(home)
    if (digest_file_tree(prior) != record['prior_tree']
            or config_without_plugin(current,plugin) != record['config_without_plugin']):
        raise ValueError('outside configuration or rollback evidence changed during release')
    if source.exists() or source.is_symlink():
        active_files = upgrade.tree(source)
        if not (digest_file_tree(active_files) == record['prior_tree']
                or upgrade.verify(active_files)[1] == receipt['manifest']):
            raise ValueError('native source was independently modified')
        if active_files != prior:
            transfer(source,folder/'prior')
    else:
        with TemporaryDirectory(dir=source.parent,prefix='.cee-restore-') as scratch:
            shutil.copytree(folder/'prior',Path(scratch)/'source')
            (Path(scratch)/'source').rename(source)
    from scripts.verify_runtime import run
    if plugin not in current.get('plugins',{}):
        run(CLI,home,source,'plugin','add',plugin)
    else:
        run(CLI,home,source,'plugin','remove',plugin)
        run(CLI,home,source,'plugin','add',plugin)
    if digest(config(home)) != record['config']:
        raise ValueError('restored runtime configuration changed')
    record['rollback_clients'] = [inspect(binary,home,source,policy,record['prior_version'],prior)
                                  for binary in (CLI,DESKTOP)]
    from .store import scope_key
    with registry.connection() as db:
        state = evolution.active_version(db,scope_key(receipt['scope']))
    if state and state[1] == identity:
        evolution.rollback(registry,identity)
    write_stage(registry,identity,name,'rolled_back',record)
    return {'stage':'rolled_back','version':record['prior_version']}


def rollback(registry, candidate):
    with service.lock(registry,'native-plugin-release.lock'):
        with registry.connection() as db:
            stage,record = release_entry(db,candidate)
            name,_,_,_,receipt = evolution.load_plan(db,candidate)
        if stage not in ('native_verified','installing'):
            raise ValueError('no active or interrupted native release to roll back')
        return restore(registry,candidate,name,record,receipt)
