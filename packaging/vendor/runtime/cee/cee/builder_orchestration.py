"""CEE domain adapter for the existing CRO plugin workflow scheduler."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module, util
import json
import os
from pathlib import Path
import sys
from time import time

from . import builder, builder_release, runtime, service, targets, upgrade
from .store import SHA, digest, encode, identifier

CONTRACT = 'cro.plugin.workflow.v2'


CRO_WORKFLOW_VERSIONS = frozenset({'0.2.2','0.2.3','0.2.4','0.2.5'})
CRO_MODULES = ('cro_plugin_workflow','cro_workflow_host','cro_context_index')


def active_cro_tools(home):
    bundled = os.environ.get("SCIRIC_CEE_BUNDLED_CRO")
    if bundled:
        root = Path(bundled)
        release = root.parents[3]
        manifest = root.parent / ".codex-plugin/plugin.json"
        expected = release / "native/plugins/cro/tools"
        if root != expected or release.parent.name != "releases":
            raise ValueError("bundled CRO runtime is outside the canonical Core release")
        for path in (root, manifest, *(root / (name + ".py") for name in CRO_MODULES)):
            if path.resolve(strict=True) != path:
                raise ValueError("bundled CRO runtime path is not canonical")
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ValueError("bundled CRO runtime is not owner-controlled")
        if json.loads(manifest.read_text())["version"] not in CRO_WORKFLOW_VERSIONS:
            raise ValueError("bundled CRO workflow version is unsupported")
        return root
    receipt = home/'.local/share/cro-observe/workflow-release.json'
    record = json.loads(runtime.private_file(receipt,32768))
    version = record['version']
    if record['phase'] != 'active' or version not in CRO_WORKFLOW_VERSIONS:
        raise ValueError('CRO workflow release is inactive or unsupported')
    release = home/'.local/share/cro-releases'/f'CRO-{version}'
    if record['path'] != str(release):
        raise ValueError('active CRO workflow receipt points outside its versioned release')
    root = release/'plugins/cro/tools'
    manifest = root.parent/'.codex-plugin/plugin.json'
    for path in (release,root,manifest,*(root/(name+'.py') for name in CRO_MODULES)):
        if path.resolve(strict=True) != path:
            raise ValueError('CRO workflow release path is not canonical')
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError('CRO workflow release path is not owner-controlled')
    metadata = json.loads(manifest.read_text())
    if (metadata['name'],metadata['version']) != ('cro',version):
        raise ValueError('installed CRO workflow manifest disagrees with the active receipt')
    return root


@contextmanager
def installed_cro():
    if os.environ.get('CEE_BUILDER_CRO') == 'off':
        raise ImportError('CRO disabled by existing execution policy')
    try:
        root = active_cro_tools(Path.home())
    except (ValueError, OSError, KeyError, TypeError) as problem:
        raise ImportError('compatible active CRO workflow host unavailable') from problem
    sys.path.insert(0,str(root))
    try:
        for name in CRO_MODULES:
            spec = util.find_spec(name)
            if spec is None or spec.origin != str(root/(name+'.py')):
                raise ImportError('CRO workflow host identity mismatch')
        scheduler,host,context = (import_module(name) for name in CRO_MODULES)
        if host.CONTRACT != CONTRACT:
            raise ImportError('CRO workflow contract mismatch')
        yield scheduler,host,context
    finally:
        sys.path.remove(str(root))


def run(registry, key, options):
    if os.environ.get('CEE_CRO_WORKER') is not None:
        return {'mode':'worker-child','status':'BLOCKED','reason':'recursive workflow dispatch is disabled'}
    try:
        with installed_cro() as (scheduler,host,context):
            return coordinate(registry,key,options,scheduler,host,context)
    except ImportError as problem:
        return {'run':key,'mode':'unavailable','status':'HOLD','reason':str(problem),
                'fallback':'explicit scoped foreground or standalone CEE operations'}


def cancel(registry,key):
    builder.status(registry,key)
    folder = registry.directory/('builder-cro-'+digest([key,CONTRACT]))
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError('no active Builder orchestration to cancel')
    service.atomic(folder/'cancel',b'cancel')
    return {'run':key,'status':'cancel-requested'}


def coordinate(registry,key,options,scheduler,host,context):
    if 'repair' in options and (not isinstance(options['repair'],list) or not options['repair']
                               or not all(identifier(x) for x in options['repair'])):
        raise ValueError('select exact outstanding finding IDs')
    adapter = BuilderClient(registry,key,options,scheduler,host,context)
    with service.lock(registry,'builder-orchestration.lock'):
        limits = adapter.directory/'limits.json'
        if limits.exists():
            policy = json.loads(limits.read_text())
        else:
            seconds = options.get('seconds', 1800)
            dispatches = options.get('max_dispatches', 32)
            if type(seconds) is not int or not 1 <= seconds <= 7200 or type(dispatches) is not int or not 1 <= dispatches <= 128:
                raise ValueError('invalid bounded workflow limits')
            policy = {'deadline':time()+seconds,'max_dispatches':dispatches}
            service.atomic(limits,encode(policy).encode())
        if options.get('resume') is True:
            (adapter.directory/'cancel').unlink(missing_ok=True)
        if policy['deadline'] <= time():
            return {'run':key,'mode':'interrupted','status':'HOLD','reason':'original workflow deadline expired'}
        state = scheduler.orchestrate(adapter,adapter.directory,**policy)
    metrics = scheduler.resource_summary(state)
    active_local = metrics['dispatches'].get('local',0) > 0
    if state['status'] == 'UNCERTAIN':
        mode = 'interrupted'
    elif metrics['native_turns']:
        mode = 'native-dispatched'
    elif active_local:
        mode = 'active-local'
    else:
        mode = 'advisory'
    return {'run':key,'contract':CONTRACT,'mode':mode,'status':state['status'],'reason':state.get('reason'),
            'worker_status':'native-observed' if metrics['native_turns'] else 'simulated' if metrics['simulated_turns']
            else 'held-or-not-required',
            'completed':list(state['accepted']),'last_dispatch':next(
                (event['decision']['task'] for event in reversed(state['events']) if event['kind']=='dispatch'),None),
            'resources':metrics}


class BuilderClient:
    def __init__(self,registry,key,options,scheduler,host,context):
        self.registry,self.key,self.options = registry,key,options
        self.api,self.host,self.context = scheduler,host,context
        info = builder.status(registry,key)
        self.spec = info['spec']
        self.actions = options.get('actions',{})
        self.packets = options.get('public_packets',{})
        if not isinstance(self.actions,dict) or not isinstance(self.packets,dict):
            raise ValueError('actions and explicitly public packets must be task maps')
        self.repair = sorted(options.get('repair',[]))
        self.findings = {}
        if self.repair:
            for label in self.repair:
                item = info.get('findings',{}).get(label)
                if not item or item['checkpoint'] != 'implementation':
                    raise ValueError('repair must bind an existing implementation finding')
                self.findings[label] = item['assignment']
            self.revision = digest([key, self.findings])
        else:
            self.revision = digest([key,CONTRACT])
        self.directory = registry.directory/('builder-cro-'+self.revision)
        self.directory.mkdir(mode=0o700,exist_ok=True)
        if self.directory.is_symlink() or self.directory.stat().st_uid != os.getuid() or self.directory.stat().st_mode & 0o077:
            raise ValueError('a private CEE workflow directory is required')
        skills = ('builder',)
        self.capabilities = (scheduler.Capability('local','local','cee-local',skills),
            scheduler.Capability('manual','foreground','existing-foreground',skills),
            scheduler.Capability('public-model','model','isolated-native-worker',skills),
            scheduler.Capability('verify','local','cee-independent-receipt-verifier',skills,True),
            scheduler.Capability('review-model','model','isolated-independent-reviewer',skills,True))
        if self.repair:
            self.tasks = (self.task('implementation',(),model=True),
                          self.task('test',('implementation',)),
                          self.task('implementation-review',('test',),independent=True))
        else:
            self.tasks = (self.task('analysis',()),self.task('raw',('analysis',),model=True),
                          self.task('discovery',('raw',)),self.task('research',('discovery',),model=True),
                          self.task('design',('research',),model=True,complexity='high'),
                          self.task('architecture-assessment',('design',),model=True,independent=True),
                          self.task('architecture-review',('architecture-assessment',),independent=True))

    def task(self,key,needs,*,model=False,independent=False,complexity='medium'):
        options = ('verify','review-model') if independent and model else ('verify',) if independent else (
                  ('local','public-model','manual') if model else ('local',))
        return self.api.Task(key,key,needs,options,('builder',),('bound-domain-result',),
                             complexity=complexity,independent=independent)

    def cancelled(self):
        return (self.directory/'cancel').exists()

    def eligible_capabilities(self,task):
        key = task.id
        if task.independent:
            if key.endswith('-assessment') and key in self.packets and not self.existing(key.removesuffix('-assessment')+'-review'):
                return ('review-model',)
            return ('verify',)
        if key in self.actions or self.existing(key) or 'public-model' not in task.options:
            return ('local',)
        if key in self.packets:
            return ('public-model',)
        return ('manual',)

    def resource_hints(self,task,_feedback):
        return {'plugin_approved_component_repair':True,'unresolved_complexity':'low'} if self.repair and task.id == 'implementation' else None

    def existing(self,key):
        state = builder.status(self.registry,self.key)
        evidence = {
            'analysis':self.key,'raw':state.get('raw',{}).get('manifest'),
            'research':digest(state['research']) if 'research' in state else None,
            'design':state.get('architecture_id'),
            'implementation':state.get('implementation',{}).get('manifest'),
            'test':state.get('acceptance',{}).get('receipt') if state.get('acceptance',{}).get('all_passed')
            and state['acceptance']['revision']==state.get('implementation',{}).get('revision') else None,
            'package':state.get('package',{}).get('manifest'),
            'install':state.get('install',{}).get('baseline') if state['phase']=='registered' else None,
            'registration':state.get('install',{}).get('baseline') if state['phase']=='registered' else None,
            'learning':state.get('install',{}).get('baseline') if state['phase']=='registered' else None}
        if key.endswith('-review'):
            point = key.removesuffix('-review')
            receipt = state.get('reviews',{}).get(point,{})
            current = state.get('architecture_id') if point=='architecture' else state.get('implementation',{}).get('revision')
            return receipt.get('evidence') if receipt.get('passed') and receipt.get('revision')==current else None
        if self.repair and key in {'implementation','test'}:
            if state.get('implementation',{}).get('revision') in {state['findings'][label]['revision'] for label in self.repair}:
                return None
        return evidence.get(key)

    def prepare_context(self,task,decision,_deps,_feedback):
        if decision.method != 'model':
            return None
        packet = self.packets[task.id]
        keys = {'public_transfer','prompt','inputs','sha256'}
        if (not isinstance(packet,dict) or set(packet) != keys or packet['public_transfer'] is not True
                or not builder.text(packet['prompt'],8192) or not isinstance(packet['inputs'],list)
                or len(packet['inputs']) > 12 or digest({k:packet[k] for k in keys-{'sha256'}})!=packet['sha256']):
            raise ValueError('public prompt and input references must be explicitly bound by the foreground')
        records,paths = [],{}
        workspace = Path(self.spec['workspace'])
        for item in packet['inputs']:
            if set(item) != {'id','path','sha256'} or not identifier(item['id']) or not SHA.fullmatch(item['sha256']):
                raise ValueError('invalid exact public section reference')
            relative = targets.relative(item['path'])
            if (any(part.startswith('.') or part.lower() in builder.PRIVATE_NAMES for part in relative.parts)
                    or item['id'] in paths):
                raise ValueError('section is private or duplicated')
            paths[item['id']] = (workspace / relative,item['sha256'])
            records.append(self.context.Evidence(item['id'],item['id'],item['sha256'],'whole-file',item['sha256'],
                                                 self.key,(task.id,),'unvalidated'))

        def section(scope,artifact,_section):
            path,expected = paths[artifact]
            if scope != self.key or path.resolve(strict=True)!=path or not path.is_file() or path.stat().st_size>24576:
                raise ValueError('selected section is not a bounded canonical public file')
            with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as file:
                data = file.read(24577)
            if len(data)>24576 or sha256(data).hexdigest()!=expected or builder.PRIVATE_CONTENT.search(data):
                raise ValueError('public source changed or contains credential-like content')
            return self.context.Section(expected,data.decode('utf-8'))

        index = self.context.ContextIndex(self.key,records,section,
            lambda scope,actor,step,artifact,part: (scope,actor,step,part)==(self.key,decision.actor,task.id,'whole-file')
            and artifact in paths)
        result = index.construct(actor=decision.actor,task=task.id,instructions=packet['prompt'],required=tuple(paths))
        return result | {'packet':packet['sha256'],'resolve':section,'paths':tuple(paths)}

    def execute(self,task,decision,deps,feedback,deadline):
        key = task.id
        existing = self.existing(key)
        if decision.method == 'foreground':
            return self.api.Execution('BLOCKED',{}, {'reason':'explicit foreground input required for '+key})
        if decision.method == 'model':
            prepared = feedback['task_context']
            def authorize(intent,identity):
                if (prepared['packet'] != self.packets[key]['sha256'] or intent['task'] != key or self.cancelled()
                        or intent['prompt_sha256'] != sha256(prepared['text'].encode()).hexdigest()):
                    return None
                for item in prepared['paths']:
                    prepared['resolve'](self.key,item,'whole-file')
                return {'intent_sha256':identity,'revoked':False,'allow_codex_transfer':True,
                        'expires_at':datetime.fromtimestamp(deadline,tz=timezone.utc).isoformat()}
            return self.host.public_worker(decision,workflow=self.revision,prompt=prepared['text'],authority=authorize,
                work_root=self.directory,deadline=deadline,cancelled=self.cancelled,
                accept=lambda answer:self.accept_worker(key,answer,deps))
        try:
            payload = self.actions.get(key)
            if key=='discovery':
                outcome = self.discover_sources(payload)
            elif key.endswith('-assessment'):
                outcome = {'assessment':'existing-review-verifier-required'}
            elif existing is not None:
                outcome = {'domain':existing}
            elif key.startswith('component-'):
                if not payload:
                    return self.api.Execution('BLOCKED',{}, {'reason':'scoped component input required'})
                outcome = self.save_component(key,payload['files'])
            elif key == 'implementation' and payload is None and not self.repair:
                outcome = self.apply(key,{'directory':str(self.assemble(deps))})
            elif payload is None:
                return self.api.Execution('BLOCKED',{}, {'reason':'awaiting existing domain evidence for '+key})
            else:
                outcome = self.apply(key,payload)
        except (ValueError,FileNotFoundError,KeyError,TypeError) as issue:
            return self.api.Execution('BLOCKED',{}, {'reason':str(issue)[:240]})
        if not any(outcome.values()):
            return self.api.Execution('BLOCKED',{}, {'reason':'CEE quality gate remains open for '+key})
        return self.api.Execution('COMPLETED',outcome,{'actor':decision.actor,'method':decision.method})

    def discover_sources(self,payload):
        # Native discovery is an optional read bound to the chosen Codex home.
        # Explicitly admitted source rows may have already been produced by the foreground.
        if payload is None:
            return {'discovery':'foreground-observations'}
        from .builder_research import inventory
        home = builder.exact_directory(payload['home'])
        facts = inventory(Path(self.spec['workspace']),home)
        stamp = digest(facts)
        service.atomic(self.directory/('discovery-'+stamp+'.json'),encode(facts).encode())
        return {'discovery':stamp}

    def accept_worker(self,key,answer,deps):
        value = json.loads(answer)
        if key.startswith('component-'):
            return self.save_component(key,value['files'])
        if key.endswith('-assessment'):
            if not isinstance(value,dict) or set(value)!={'findings','assessment'} or not isinstance(value['findings'],list):
                raise ValueError('review worker must return a findings array and qualified assessment')
            receipt = digest(value)
            service.atomic(self.directory/(key+'-'+receipt+'.json'),encode(value).encode())
            return {'assessment':receipt}
        if key in {'raw','implementation'}:
            files = self.author_files(value['files'])
            if key=='implementation' and self.repair:
                files = self.merge_repair(files)
            path = self.materialize(key,files)
            return self.apply(key,{'directory':str(path)})
        if key not in {'research','design'}:
            raise ValueError('worker result cannot authorize this CEE operation')
        return self.apply(key,value)

    def apply(self,key,payload):
        if key in ('architecture-review','implementation-review','final-review'):
            builder.advance(self.registry,self.key,'review',payload)
        elif key=='install':
            builder_release.install(self.registry,self.key,payload)
        elif key in ('raw','research','design','implementation','test','package'):
            builder.advance(self.registry,self.key,'implement' if key=='implementation' else key,payload)
        else:
            raise ValueError('operation is outside the Builder domain adapter')
        return {'domain':self.existing(key)}

    @staticmethod
    def author_files(values):
        if not isinstance(values,dict) or not values or len(values)>80 or not all(isinstance(v,str) for v in values.values()):
            raise ValueError('worker must return a bounded files map')
        result = {}
        for path,value in values.items():
            parts = targets.relative(path).parts
            if any(p.startswith('.') or p.lower() in builder.PRIVATE_NAMES for p in parts):
                raise ValueError('worker authored a private or protected path')
            result[path] = value.encode()
        if sum(map(len,result.values()))>256*1024:
            raise ValueError('worker artifact exceeds its bound')
        return result

    def save_component(self,key,values):
        component = key.removeprefix('component-')
        result = self.author_files(values)
        if any(not path.startswith((f'skills/{component}/','shared/','tests/')) for path in result):
            raise ValueError('worker returned a path outside its assigned component')
        path = self.materialize(key,result)
        return {'directory':str(path),'revision':digest(builder.hashes(result))}

    def materialize(self,key,files):
        from .evolution import materialize
        # The component worktree stays inside the owner-selected workspace so
        # existing CEE review, packaging and stale-source checks remain in force.
        workspace = Path(self.spec['workspace'])
        root = workspace/f'cee-workflow-{self.revision[:16]}'
        root.mkdir(mode=0o700,exist_ok=True)
        builder.exact_directory(root,workspace)
        path = root/(key+'-'+digest(builder.hashes(files))[:16])
        if path.exists():
            if upgrade.tree(path)!=files:
                raise ValueError('existing worker artifact content changed')
        else:
            materialize(path,files)
        return path

    def assemble(self,deps):
        files = {}
        for key,item in deps.items():
            if not key.startswith('component-'):
                continue
            part = upgrade.tree(Path(item['artifacts']['directory']))
            if any(path in files and files[path]!=data for path,data in part.items()):
                raise ValueError('multiple components returned conflicting shared files')
            files.update(part)
        return self.materialize('assemble',files)

    def merge_repair(self,files):
        from cro_targeted_retry import apply_retry,plan_retry
        state = builder.status(self.registry,self.key)
        if any(state['findings'][label].get('closed') for label in self.repair):
            raise ValueError('repair authority changed')
        source = builder.source(self.spec,state['implementation']['directory'])
        if builder.hashes(source)!=state['implementation']['files']:
            raise ValueError('repair baseline changed')
        permitted = {path for finding in self.findings.values() for path in finding['scope']}
        if not files.keys() <= permitted:
            raise ValueError('repair exceeded the authorized finding paths')
        hashes = builder.hashes(source)
        for path in files:
            hashes.setdefault(path,None)
        plan = plan_retry(hashes,list(files),resolve_component=lambda key:key,
                          authorize=lambda selected:set(selected)<=permitted)
        next_hashes = apply_retry(hashes,plan,builder.hashes(files),validate=lambda merged:all(
            fingerprint==hashes[key] for key,fingerprint in merged.items() if key not in files))
        merged = source | files
        if builder.hashes(merged)!=next_hashes:
            raise ValueError('repair bytes do not match the accepted targeted plan')
        return merged

    def validate(self,task,execution,_deps,_correction):
        ok = any(execution['artifacts'].get(k) for k in ('revision','domain','assessment','discovery'))
        return self.api.Review('PASS' if ok else 'HOLD',{'bound-domain-result':ok},execution['artifacts'],
                               '' if ok else 'CEE quality gate remains open')

    def evidence_valid(self,item):
        key = item['decision']['task']
        proof = item['artifacts']
        if key=='discovery':
            stamp = proof.get('discovery')
            if stamp == 'foreground-observations':
                return True
            try:
                return bool(SHA.fullmatch(stamp or '') and digest(json.loads((self.directory/('discovery-'+stamp+'.json')).read_text()))==stamp)
            except (OSError,ValueError):
                return False
        if key.endswith('-assessment'):
            identity = proof.get('assessment')
            if identity=='existing-review-verifier-required':
                return True
            try:
                return bool(SHA.fullmatch(identity or '') and digest(json.loads((self.directory/(key+'-'+identity+'.json')).read_text()))==identity)
            except (OSError,ValueError):
                return False
        if key.startswith('component-'):
            try:
                return digest(builder.hashes(upgrade.tree(Path(proof['directory']))))==proof['revision']
            except (OSError,ValueError,KeyError):
                return False
        if key in {'implementation','test','design'}:
            current = self.existing(key)
            if current == proof.get('domain'):
                return True
            state = builder.status(self.registry,self.key)
            return key == 'implementation' and any(v['manifest']==proof.get('domain') for v in state.get('revisions',{}).values())
        return proof.get('domain')==self.existing(key)

    def discover(self,task,_result):
        if task.id!='architecture-review' or self.repair:
            return ()
        architecture = builder.status(self.registry,self.key)['architecture']
        members = []
        for name in architecture['order']:
            deps = ('architecture-review',*(f'component-{p}' for p in architecture['components'][name]['needs']))
            members.append(self.task('component-'+name,deps,model=True,complexity='low' if architecture['level']<=2 else 'medium'))
        members.extend((self.task('implementation',tuple(x.id for x in members)),
                        self.task('implementation-assessment',('implementation',),model=True,independent=True),
                        self.task('implementation-review',('implementation-assessment',),independent=True),
                        self.task('test',('implementation-review',)),
                        self.task('final-assessment',('test',),model=True,independent=True),
                        self.task('final-review',('final-assessment',),independent=True),
                        self.task('package',('final-review',)),self.task('install',('package',)),
                        self.task('registration',('install',)),self.task('learning',('registration',))))
        return tuple(members)

    def reopen(self,*_):
        return ()
