"""Install or roll back the exact, offline-verified CEE v0.2.0 release."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
import tomllib

from cee import runtime, service, targets
from cee.store import digest
from cee.topic_history import RPC
from scripts import upgrade_cee002 as deployment
from scripts.deploy_macos import CLI, DESKTOP
from scripts.verify_cee004_install import OPTIONS


BASELINE = 'db61a0272c5b1943e087ae04d79c2c07960b22df'
SCHEMA = 'cee.020.final-preflight.v1'
GATES = {'exact_reproducible_archive','offline_regressions','isolated_upgrade_rollback',
         'native_history','native_plugin_promotion_rollback'}
PARAMS = OPTIONS | {'version':'0.2.0','previous_marker':b'<!-- CEE-LAST managed block v4 -->',
                    'candidate_marker':b'<!-- CEE-LAST managed block v5 -->',
                    'tracked':OPTIONS['tracked']+('evolution_targets','evolution_topics','evolution_experience',
                       'evolution_target_history','topic_history','topic_history_leads','evolution_policies',
                       'evolution_runs','evolution_native_releases')}
EVENTS = {'SessionStart','SubagentStart','UserPromptSubmit','Stop','Interrupt'}
NATIVE_EVENTS = {name[0].lower()+name[1:] for name in EVENTS}


def native_hooks(home, state):
    configuration = tomllib.loads((home/'config.toml').read_text())
    commands = {}
    for event, definitions in configuration.get('hooks',{}).items():
        if isinstance(definitions,list):
            for definition in definitions:
                for hook in definition.get('hooks',[]):
                    command = hook.get('command','')
                    if 'runtime_cee004.py' in command:
                        if event in commands:
                            raise ValueError('duplicate native CEE registration')
                        commands[event] = shlex.split(command)
    if set(commands) != EVENTS:
        raise ValueError('the expected five native CEE hooks are not present')
    authorized = None
    executable = state/'release/scripts/runtime_cee004.py'
    for command in commands.values():
        offset = command.index('--state')
        if Path(command[offset-1]) != executable or command[offset+2] != 'hook':
            raise ValueError('the native hook command differs from the stable CEE launcher')
        private = runtime.private_directory(Path(command[offset+1]))
        raw = runtime.private_file(private/'runtime.json',128*1024)
        if sha256(raw).hexdigest() != command[offset+3] or (authorized and authorized != private):
            raise ValueError('native CEE authority or checksum changed')
        authorized = private
    checks = []
    with TemporaryDirectory(prefix='cee020-native-hook-check-') as folder:
        workspace = Path(folder).resolve()
        for binary in (CLI,DESKTOP):
            with RPC(binary,workspace,home) as connection:
                connection.call('initialize',{'clientInfo':{'name':'cee-release-hook-check','version':'1'}})
                connection.call('initialized')
                rows = connection.call('hooks/list',{'cwds':[str(workspace)]})['data']
            hooks = rows[0]['hooks']
            selected = [row for row in hooks if row['sourcePath'] == str(home/'config.toml')
                        and row['eventName'] in NATIVE_EVENTS]
            if (len(selected) != len(EVENTS) or {h['eventName'] for h in selected} != NATIVE_EVENTS
                    or any(not h['enabled'] or h['trustStatus'] not in ('trusted','managed') for h in selected)
                    or rows[0]['errors']):
                raise ValueError('the supported backend did not verify exact CEE hook trust')
            checks.append({'events':sorted(h['eventName'] for h in selected),'hook_count':len(hooks),
                           'fingerprint':digest(sorted((h['key'],h['currentHash'],h['trustStatus']) for h in hooks))})
    return checks,authorized


def main(*, params=PARAMS, prior_version='0.1.4', baseline=BASELINE, gates=GATES, schema=SCHEMA):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rollback',action='store_true')
    parser.add_argument('--candidate',type=Path)
    parser.add_argument('--archive',type=Path)
    parser.add_argument('--manifest',required=True)
    parser.add_argument('--preflight',type=Path)
    args = parser.parse_args()
    home = Path.home()/'.codex'
    state = Path.home()/'.local/share/cee'

    class Location:
        directory = state

    if args.rollback:
        with service.lock(Location(),'cee-upgrade.lock'):
            restored = deployment.manual_rollback(args.manifest,**params)
            print(json.dumps(restored,sort_keys=True))
        return
    if not all((args.candidate,args.archive,args.preflight)):
        parser.error('the exact verified archive, extracted candidate and preflight receipt are required')
    with service.lock(Location(),'cee-upgrade.lock'):
        before,journal = native_hooks(home,state)
        hook_hash = sha256((home/'hooks.json').read_bytes()).hexdigest()
        registry_config = runtime.config_read(runtime.private_file(journal/'runtime.json',128*1024))

        def post(registry,working,report):
            after,active = native_hooks(home,state)
            check = service.health(registry)
            if (before != after or journal != active or sha256((home/'hooks.json').read_bytes()).hexdigest() != hook_hash
                    or check['last_tick'].get('collector_version') != params['version']
                    or runtime.health(registry_config) != 'ready' or 'skill_evolution' not in report):
                raise ValueError('collector, native hook or learning continuity failed')
            with registry.connection() as db:
                count = len(targets.list_targets(db))
                for table in ('topic_history','evolution_runs','evolution_native_releases'):
                    db.execute(f'SELECT 1 FROM {table} LIMIT 1')
            return {'native_hooks':after,'native_receipt_engine':'ready','modern_target_count':count,
                    'production_model_calls':0}

        result = deployment.install(args.candidate.resolve(strict=True),args.archive.resolve(strict=True),args.manifest,
            args.preflight.resolve(strict=True),**params,prior_version=prior_version,baseline=baseline,gates=gates,
            preflight_schema=schema,post_check=post)
    print(json.dumps(result,sort_keys=True))


if __name__ == '__main__':
    main()
