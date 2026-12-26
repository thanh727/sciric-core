"""First-release artifact verification, native install, registration and recovery."""

from base64 import b64decode, b64encode
from hashlib import sha256
import json
import re
from secrets import token_hex
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import builder, evolution, native_release, runtime, service, targets, upgrade
from .store import digest, encode, scope_key


def staged(registry, spec, state):
    implementation = state['implementation']
    area = upgrade._area(registry, spec['package'])
    upgrade.verify_stage(area, implementation['manifest'])
    return upgrade.tree(area / 'staged' / implementation['manifest'])


def verify(registry, spec, state, data):
    """Verify the immutable candidate using separately selected unittest files."""
    files = staged(registry, spec, state)
    revision = state['implementation']['revision']
    requirements = data['requirements']
    test_directory = builder.exact_directory(data['test_directory'], Path(spec['workspace']))
    test_files = upgrade.tree(test_directory)
    if (not test_files or path_in(test_directory, Path(state['implementation']['directory']))
            or any('/' in path or not re.fullmatch(r'test[A-Za-z0-9_]*\.py', path) for path in test_files) or set(requirements) != spec['requirements'].keys()
            or not all(isinstance(paths, list) and paths and set(paths) <= test_files.keys() for paths in requirements.values())):
        raise ValueError('map every mandatory requirement to independent local test files')
    with TemporaryDirectory(dir=registry.directory, prefix='builder-acceptance-') as folder:
        scratch = Path(folder)
        candidate = scratch / 'package'
        tests = scratch / 'acceptance'
        evolution.materialize(candidate, files)
        evolution.materialize(tests, test_files)
        environment = {'PATH': os.defpath, 'HOME': str(scratch), 'TMPDIR': str(scratch),
                       'PYTHONNOUSERSITE': '1', 'CEE_BUILDER_TEST_ROOT': str(candidate)}
        profile = ('(version 1)(allow default)(deny network*)'
                   f'(deny file-write* (require-not (subpath {json.dumps(str(scratch))})))'
                   f'(deny file-read* (subpath {json.dumps(str(Path.home()))}))'
                   f'(allow file-read* (subpath {json.dumps(str(scratch))}))')
        command = ['/usr/bin/sandbox-exec', '-p', profile, sys.executable, '-B', '-W', 'error::ResourceWarning',
                   '-m', 'unittest', 'discover', '-s', str(tests), '-p', 'test*.py', '-v']
        result = subprocess.run(command, cwd=candidate, env=environment, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=90, check=False)
        output = (result.stdout + result.stderr)[-16000:]
        match = re.search(rb'^Ran ([0-9]+) tests? in ', output, re.M)
        count = int(match[1]) if match else 0
        executed = {f'{module}.py' for module in re.findall(r'\((test[A-Za-z0-9_]*)\.',output.decode(errors='replace'))}
        all_mapped = all(set(paths) <= executed for paths in requirements.values())
        shipped = [p for p in files if p.startswith('tests/') and Path(p).name.startswith('test') and p.endswith('.py')]
        shipped_checked = False
        if shipped:
            command[command.index('-s')+1] = str(candidate/'tests')
            regression = subprocess.run(command,cwd=candidate,env=environment,stdin=subprocess.DEVNULL,
                                        capture_output=True,timeout=90,check=False)
            regression_log = (regression.stdout + regression.stderr)[-16000:]
            shipped_checked = regression.returncode == 0 and bool(re.search(rb'^Ran [1-9]\d* tests? in ',regression_log,re.M))
            if not shipped_checked:
                output += b'\nPackaged regression execution failed\n' + regression_log
    return {'revision': revision, 'receipt': digest([revision,token_hex(16),sha256(output).hexdigest()]),
            'tests': count, 'exit': result.returncode,
            'requirements': sorted(requirements), 'suite': digest(builder.hashes(test_files)),
            'log_tail': output.decode(errors='replace'), 'packaged_regression': shipped_checked, 'all_passed': bool(
                count and all_mapped and (not shipped or shipped_checked) and result.returncode == 0
                and b'OK' in output and b'skipped=' not in output)}


def path_in(path, parent):
    return path == parent or path.is_relative_to(parent)


def verify_release(state):
    revision = state['implementation']['revision']
    checks = state.get('reviews', {})
    if not all(checks.get(stage, {}).get('passed') and checks[stage]['revision'] == identity for stage, identity in (
            ('architecture', state['architecture_id']), ('implementation', revision), ('final', revision))):
        raise ValueError('all independent review checkpoints must pass for the exact release revision')
    if not (state.get('acceptance', {}).get('revision') == revision and state['acceptance']['all_passed']):
        raise ValueError('release requires current successful functional tests')
    if any(f['severity'] in ('critical','major') and not f.get('closed') for f in state['findings'].values()):
        raise ValueError('an open material finding prevents release')


def archive(registry, spec, state, data):
    from .builder_research import pin_sources
    verify_release(state)
    if pin_sources(spec.get('sources', {})) != spec['pins']:
        raise ValueError('authorized source changed since requirement analysis')
    if builder.hashes(builder.source(spec,state['implementation']['directory'])) != state['implementation']['files']:
        raise ValueError('working files changed after the reviewed package was staged')
    files = staged(registry, spec, state)
    output = Path(data['output'])
    builder.exact_directory(output.parent, Path(spec['workspace']))
    if output.suffix != '.zip' or output.is_symlink():
        raise ValueError('use a new ZIP path within the selected workspace')
    with TemporaryDirectory(dir=output.parent, prefix='.cee-builder-') as temporary:
        item = Path(temporary) / 'release.zip'
        with ZipFile(item, 'x', ZIP_DEFLATED) as stream:
            for path, content in sorted(files.items()):
                entry = ZipInfo(path, (2020,1,1,0,0,0))
                entry.external_attr = 0o100644 << 16
                entry.compress_type = ZIP_DEFLATED
                stream.writestr(entry, content, compresslevel=9)
        with ZipFile(item) as stream:
            if upgrade.verify({n:stream.read(n) for n in stream.namelist()})[1] != state['implementation']['manifest']:
                raise ValueError('first-release archive verification failed')
        if output.exists():
            if output.read_bytes() != item.read_bytes():
                raise ValueError('release path is already bound to different bytes')
        else:
            os.link(item, output)
    return {'archive': str(output), 'sha256': sha256(output.read_bytes()).hexdigest(),
            'manifest': state['implementation']['manifest']}


def git(directory, *args):
    env = os.environ | {'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0',
                        'GIT_AUTHOR_DATE':'2020-01-01T00:00:00Z','GIT_COMMITTER_DATE':'2020-01-01T00:00:00Z'}
    result = subprocess.run(['git','-C',str(directory),'-c','core.hooksPath=/dev/null','-c','core.autocrlf=false',*args],
                            env=env,capture_output=True,text=True,timeout=25,check=False)
    if result.returncode:
        raise ValueError(f'initial local source Git operation {args[0]} failed')
    return result.stdout.strip()


def prepare_source(spec, state, files, data):
    workspace = Path(spec['workspace'])
    repo = Path(data['repository'])
    builder.exact_directory(repo.parent, workspace)
    if repo.exists() or repo.is_symlink():
        raise ValueError('select a new initial canonical source repository directory')
    with TemporaryDirectory(dir=repo.parent, prefix='.cee-source-') as temporary:
        checkout = Path(temporary) / 'source'
        evolution.materialize(checkout, {p: v for p,v in files.items() if p != upgrade.MARKER})
        git(checkout,'init','-q','-b','main')
        git(checkout,'add','--force','--all')
        git(checkout,'-c','user.name=CEE','-c','user.email=cee@localhost','commit','-qm',f"Initial {spec['package']} release")
        commit = git(checkout,'rev-parse','HEAD')
        checkout.rename(repo)
    result = []
    for skill in state['architecture']['components']:
        prefix = f'skills/{skill}/'
        paths = [path for path in sorted(files) if path.startswith((prefix, 'shared/'))]
        key = dict(workspace=spec['scope'], package=spec['package'], skill=skill, version=spec['version'],
                   source_digest=state['implementation']['manifest'])
        target = {'schema':targets.SCHEMA,'id':f"{spec['package']}.{skill}",'scope':key,'project':spec['project'],
                  'kind':'owned','mode':'evolve','source':{'repository':str(repo),'commit':commit,
                  'manifest':'.codex-plugin/plugin.json','paths':paths,'tests':{'directory':'tests','pattern':'test*.py'}}}
        targets.validate(target)
        evolution.snapshot(target)
        result.append(target)
    return result


def founding_lessons(db, spec):
    links = []
    for lesson in spec.get('founding', []):
        row = db.execute("SELECT scope,revision FROM lessons WHERE id=? AND state IN ('approved','validated') "
                         "AND basis IN ('observed','controlled')",(lesson,)).fetchone()
        if not row:
            raise ValueError('founding lessons must be independently validated and explicitly selected')
        scope = json.loads(row[0])
        if scope['workspace'] != spec['scope'] or not runtime.admitted(db,{'scope':scope,'project':spec['project']}):
            raise ValueError('founding lesson is outside the authorized local project')
        links.append({'lesson':lesson,'revision':row[1],'scope':scope})
    return links


def install(registry, key, data):
    from scripts.deploy_macos import CLI, DESKTOP
    from scripts.verify_runtime import run
    with service.lock(registry, 'builder.lock'), service.lock(registry, 'native-plugin-release.lock'):
        with registry.connection() as db:
            spec,state = builder.load(db,key)
        home = runtime.private_directory(data['home'])
        workspace = Path(spec['workspace'])
        config = home / 'config.toml'
        if (state['phase'] != 'packaged' or data['approved_manifest'] != state.get('package',{}).get('manifest')
                or data.get('approved_home') != str(home) or not config.is_file()):
            raise ValueError('first install requires an accepted exact package and explicitly authorized Codex home')
        verify_release(state)
        if sha256(Path(state['package']['archive']).read_bytes()).hexdigest() != state['package']['sha256']:
            raise ValueError('release archive changed after verification')
        files = staged(registry,spec,state)
        market = 'cee-build-' + spec['package']
        plugin = f"{spec['package']}@{market}"
        before = runtime.private_file(config, 1024 * 1024)
        original = native_release.config(home)
        if (market in original.get('marketplaces', {}) or any(p.split('@')[0] == spec['package']
                for p in original.get('plugins', {}))):
            raise ValueError('existing plugin or marketplace identity collision')
        collision = set(state['architecture']['components'])
        from .builder_research import inventory
        if any(row['name'].split(':')[-1] in collision for row in inventory(workspace,home)):
            raise ValueError('an enabled native skill already owns a requested name')
        with registry.connection() as db:
            founding_lessons(db,spec)
            if any(targets.status(db,f"{spec['package']}.{s}")['registered'] for s in collision):
                raise ValueError('existing CEE target identity collision')
        repository = prepare_source(spec,state,files,data)
        root = registry.directory / ('builder-market-' + key)
        root.mkdir(mode=0o700)
        evolution.materialize(root/'plugin',files)
        folder = root/'.agents/plugins'
        folder.mkdir(parents=True)
        (folder/'marketplace.json').write_text(encode({'name':market,'interface':{'displayName':spec['package']},
            'plugins':[{'name':spec['package'],'source':{'source':'local','path':'./plugin'},
            'policy':{'installation':'AVAILABLE','authentication':'ON_INSTALL'},'category':'Productivity'}]}))
        state['install'] = {'home':str(home),'backup':b64encode(before).decode(),'market':market,'plugin':plugin,
                            'root':str(root),'targets':repository,'config_before':digest(original)}
        state['phase'] = 'installing'
        with registry.connection() as db:
            builder.save(db,key,state,'install-prepared',{'manifest':data['approved_manifest'],'home':str(home)})
        try:
            run(CLI,home,root,'plugin','marketplace','add','.')
            run(CLI,home,root,'plugin','add',plugin)
            after = native_release.config(home)
            if (strip_config(after,market,plugin) != strip_config(original,market,plugin) or
                    after.get('plugins',{}).get(plugin,{}).get('enabled') is not True):
                raise ValueError('native install changed unrelated settings')
            receipts = [native_release.inspect(binary,home,workspace,
                        {'marketplace':market,'package':spec['package'],'skill':skill},spec['version'],files)
                        for binary in (CLI,DESKTOP) for skill in state['architecture']['components']]
            with service.lock(registry,'target-policy.lock'), registry.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                links = founding_lessons(db,spec)
                routes = {}
                for item in repository:
                    targets.add_record(db,item)
                    scope = item['scope']
                    routes[item['id']] = 'existing-scoped-grant-required'
                    if runtime.admitted(db,item):
                        db.execute('''INSERT INTO native_topic_sources(target,workspace,scope,marketplace,home)
                                    VALUES (?,?,?,?,?)''',(item['id'],str(workspace),scope_key(scope),market,str(home)))
                        routes[item['id']] = 'existing-collector-ready'
                    targets.history_event(db,item['id'],'builder_first_release',{'run':key,'founding':links})
                state['phase'] = 'registered'
                state['install'].update(receipts=receipts,config_after=digest(after),
                    learning=routes, founding=links, baseline=state['implementation']['manifest'])
                builder.save(db,key,state,'registered',receipts)
        except BaseException:
            restore(registry,key,spec,state)
            raise
        return builder.status(registry,key)


def strip_config(config, market, plugin):
    result = config.copy()
    for category, entry in (('plugins',plugin),('marketplaces',market)):
        items = {k: v for k, v in result.get(category,{}).items() if k != entry}
        if items:
            result[category] = items
        else:
            result.pop(category,None)
    return result


def restore(registry,key,spec,state):
    from scripts.deploy_macos import CLI
    from scripts.verify_runtime import run
    info = state['install']
    home = runtime.private_directory(info['home'])
    workspace = Path(spec['workspace'])
    current = native_release.config(home)
    before = strip_config(current,info['market'],info['plugin'])
    config = home/'config.toml'
    if info['plugin'] in current.get('plugins',{}):
        run(CLI,home,workspace,'plugin','remove',info['plugin'])
    if info['market'] in current.get('marketplaces',{}):
        run(CLI,home,workspace,'plugin','marketplace','remove',info['market'])
    if strip_config(native_release.config(home),info['market'],info['plugin']) != before:
        raise ValueError('unrelated settings changed during first-release removal; recovery journal retained')
    import tomllib
    original = tomllib.loads(b64decode(info['backup']).decode())
    if before == strip_config(original,info['market'],info['plugin']):
        service.atomic(config,b64decode(info['backup']))
    with service.lock(registry,'target-policy.lock'), registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        for item in info['targets']:
            row = targets.status(db,item['id'])
            if row['registered'] and row['descriptor'] == item and not row['removed']:
                db.execute('UPDATE evolution_targets SET removed=1 WHERE id=?',(item['id'],))
                targets.history_event(db,item['id'],'remove',{'first_release':key})
        info.pop('backup',None)
        state['phase'] = 'removed'
        builder.save(db,key,state,'restore',{'config':digest(before)})


def recover(registry,key):
    with service.lock(registry,'builder.lock'),service.lock(registry,'native-plugin-release.lock'):
        with registry.connection() as db:
            spec,state = builder.load(db,key)
        if state['phase'] not in {'installing','registered'}:
            raise ValueError('no incomplete or installed first release to remove')
        if state['phase'] == 'registered':
            # Removal must not target a package that has subsequently evolved.
            info = state['install']
            from scripts.deploy_macos import CLI
            files = staged(registry,spec,state)
            market = info['market']
            local = Path(info['root'])/'plugin'
            if upgrade.verify(upgrade.tree(local))[1] != state['implementation']['manifest']:
                raise ValueError('installed version changed; use the existing version rollback policy')
            native_release.inspect(CLI,Path(info['home']),Path(spec['workspace']),
                                   {'marketplace':market,'package':spec['package'],
                                    'skill':next(iter(state['architecture']['components']))},spec['version'],files)
        restore(registry,key,spec,state)
        return builder.status(registry,key)
