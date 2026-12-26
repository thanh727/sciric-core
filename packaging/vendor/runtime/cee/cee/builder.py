"""Durable, local development checkpoints shared by both native Builder skills."""

from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from . import evolution, service, targets, trust, upgrade
from .store import digest, encode, identifier, now

DDL = (
    '''CREATE TABLE IF NOT EXISTS builder_runs (
        id TEXT PRIMARY KEY, workspace TEXT NOT NULL, spec TEXT NOT NULL,
        state TEXT NOT NULL, updated TEXT NOT NULL)''',
)
MODES = {'experience', 'requirement', 'project', 'repository', 'composite', 'reengineering'}
ACTIONS = {'REUSE', 'INTEGRATE', 'ADAPT', 'REFERENCE', 'DEVELOP', 'REJECT'}
RESEARCH = {'local', 'github', 'external', 'domain', 'knowledge'}
CHECKPOINTS = ('architecture', 'implementation', 'final')
EXPERTS = (
    'experience-analyst', 'requirements-analyst', 'knowledge-architect', 'skill-discovery',
    'opensource-research', 'domain-research', 'capability-integration', 'skill-architect',
    'workflow-architect', 'multi-agent-architect', 'software-developer', 'domain-specialist',
    'independent-domain-reviewer', 'architecture-reviewer', 'resource-efficiency-reviewer',
    'functional-test-expert', 'final-quality-reviewer',
)
NAME = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z', re.ASCII)
QUALITY = ('functional', 'domain', 'reliability', 'resource', 'reuse', 'maintenance', 'installation')
PRIVATE_NAMES = {'auth.json', 'credentials.json', 'sessions', 'telemetry', 'history.jsonl', 'transcript', 'transcripts'}
PRIVATE_CONTENT = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b')


def name(value):
    return isinstance(value, str) and len(value) <= 48 and NAME.fullmatch(value) is not None


def text(value, bound=2048):
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= bound


def exact_directory(value, parent=None):
    path = Path(value)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError('an exact canonical directory is required')
    if parent is not None and (not path.is_relative_to(parent) or path == parent):
        raise ValueError('directory must be inside the selected Builder workspace')
    return path


def begin(registry, spec):
    required = {'kind', 'package', 'workspace', 'project', 'scope', 'objective', 'requirements', 'producer'}
    if (not isinstance(spec, dict) or not required <= spec.keys() or spec.keys() - required - {
            'version', 'mode', 'topics', 'sources', 'reengineering', 'trajectories', 'coverage', 'founding'}
            or spec['kind'] not in {'skill', 'plugin'} or not name(spec['package'])
            or spec['package'] in {'cee', 'cro'} or not text(spec['objective'])
            or not all(identifier(spec[key]) for key in ('project', 'scope', 'producer'))):
        raise ValueError('invalid Builder request')
    workspace = targets.source_path(spec['workspace'])
    if not isinstance(spec['requirements'], dict) or not 1 <= len(spec['requirements']) <= 24 or not all(
            name(key) and text(value) for key, value in spec['requirements'].items()):
        raise ValueError('each mandatory requirement needs a stable name and a measurable outcome')
    topics = spec.get('topics', [])
    if not isinstance(topics, list) or len(topics) > 8 or not all(identifier(item) for item in topics):
        raise ValueError('only exact selected topics may be included')
    sources = spec.get('sources', {})
    if not isinstance(sources, dict) or sources.keys() - {'project', 'repository'}:
        raise ValueError('select exact authorized source directories')
    from .builder_research import pin_sources
    pins = pin_sources(sources)
    mode = spec.get('mode') or ('reengineering' if spec.get('reengineering') else
                               'composite' if len(sources) + bool(topics) > 1 else
                               'experience' if topics else next(iter(sources), 'requirement'))
    if mode not in MODES:
        raise ValueError('unsupported Builder mode')
    trajectories = spec.get('trajectories', [])
    fields = {'reference', 'objective', 'attempt', 'problem', 'correction', 'outcome', 'reusable'}
    if not isinstance(trajectories, list) or len(trajectories) > 20 or not all(
            isinstance(item, dict) and item.keys() == fields and all(text(v, 512) for v in item.values())
            for item in trajectories):
        raise ValueError('experience requires minimized, referenced trajectories')
    coverage = spec.get('coverage', 'visible-only' if topics else 'requirements')
    if coverage not in {'visible-only', 'partial-native', 'native-reviewed', 'requirements'}:
        raise ValueError('report supported context coverage')
    version = spec.get('version', '0.1.0')
    evolution.version(version)
    founding = spec.get('founding', [])
    if not isinstance(founding, list) or len(founding) > 24 or not all(identifier(ref) for ref in founding):
        raise ValueError('founding knowledge requires exact validated lesson IDs')
    if (mode in {'repository', 'project'} and mode not in sources) or (mode == 'reengineering' and not sources):
        raise ValueError('selected build mode requires a pinned authorized source')
    spec = spec | {'workspace': str(workspace), 'version': version, 'mode': mode, 'coverage': coverage, 'pins': pins}
    key = digest(spec)
    with registry.connection() as db:
        db.execute('INSERT OR IGNORE INTO builder_runs VALUES (?,?,?,?,?)',
                   (key, str(workspace), encode(spec), encode({'phase': 'analyzed', 'journal': []}), now()))
    return status(registry, key)


def load(db, key):
    row = db.execute('SELECT spec,state FROM builder_runs WHERE id=?', (key,)).fetchone()
    if not row:
        raise ValueError('unknown Builder run')
    return tuple(map(json.loads, row))


def status(registry, key):
    with registry.connection() as db:
        spec, state = load(db, key)
    if 'install' in state:
        state['install'].pop('backup', None)
    return {'run': key, 'spec': spec, **state}


def save(db, key, state, operation, receipt):
    state['journal'].append({'operation': operation, 'receipt': digest(receipt), 'at': now()})
    db.execute('UPDATE builder_runs SET state=?,updated=? WHERE id=?', (encode(state), now(), key))


def hashes(files):
    return {path: sha256(data).hexdigest() for path, data in files.items()}


def source(spec, directory):
    root = exact_directory(directory, Path(spec['workspace']))
    files = upgrade.tree(root)
    for path, content in files.items():
        parts = targets.relative(path).parts
        if (any(part.lower() in PRIVATE_NAMES or part.startswith('.') for part in parts)
                or parts[0] not in {'skills', 'shared', 'tests', 'docs', 'assets', 'scripts', 'references',
                                    'README.md', 'LICENSE', 'NOTICE', 'CHANGELOG.md'}
                or PRIVATE_CONTENT.search(content)):
            raise ValueError(f'file is not eligible for this skills package: {path}')
    for path in files:
        if len(Path(path).parts) > 1 and Path(path).parts[0] in {'README.md', 'LICENSE', 'NOTICE', 'CHANGELOG.md'}:
            raise ValueError('root metadata must be a regular file')
    return files


def skills(files):
    result = []
    for path, data in files.items():
        parts = Path(path).parts
        if len(parts) != 3 or parts[0] != 'skills' or parts[2] != 'SKILL.md':
            continue
        header = data.decode('utf-8').split('---\n', 2)
        if (not name(parts[1]) or len(header) != 3 or header[0] or not header[2].strip()
                or not re.search(r'^name: '+re.escape(parts[1])+r'\s*$', header[1], re.M)
                or not re.search(r'^description: \S', header[1], re.M)):
            raise ValueError(f'invalid discoverable skill metadata: {path}')
        result.append(parts[1])
    return sorted(result)


def checkpoint_raw(registry, spec, state, data):
    from .builder_research import pin_sources
    if pin_sources(spec.get('sources', {})) != spec['pins']:
        raise ValueError('authorized source changed since requirement analysis')
    files = source(spec, data['directory'])
    found = skills(files)
    if not found or spec['kind'] == 'skill' and len(found) != 1:
        raise ValueError('checkpoint the actual raw skill or plugin files')
    stamp = digest(hashes(files))
    with TemporaryDirectory(dir=registry.directory, prefix='builder-raw-') as scratch:
        stage = Path(scratch) / 'package'
        write_package(stage, spec, files)
        raw = upgrade.stage(registry, stage, f"raw-{spec['package']}")
    state.update(phase='raw', raw={'revision': stamp, 'manifest': raw['manifest'], 'skills': found})


def research(spec, state, data):
    from .builder_research import validate
    result = validate(spec, data)
    state.update(phase='researched', research=result)


def architecture(spec, state, data):
    from .builder_research import cro_plan, topological
    components = data['components']
    roles = data['roles']
    level = data['level']
    if (not isinstance(components, dict) or not 1 <= len(components) <= 16
            or not all(name(k) for k in components) or type(level) is not int or level not in range(1, 6)
            or spec['kind'] == 'skill' and (len(components) != 1 or level == 5)
            or spec['kind'] == 'plugin' and len(components) > 1 and level != 5
            or not isinstance(roles, list) or not roles or len(roles) != len(set(roles))
            or any(role not in EXPERTS for role in roles)
            or not all(text(data.get(k)) for k in ('trigger', 'non_trigger', 'recovery', 'resource', 'maintenance'))):
        raise ValueError('invalid proportional Builder architecture')
    if not all(isinstance(value, dict) and set(value) == {'needs', 'inputs', 'outputs', 'requirements'}
               and text(value['inputs']) and text(value['outputs'])
               and isinstance(value['requirements'], list) and set(value['requirements']) <= spec['requirements'].keys()
               for value in components.values()):
        raise ValueError('component requirements, dependency and artifact contracts are required')
    if set().union(*(set(v['requirements']) for v in components.values())) != spec['requirements'].keys():
        raise ValueError('every mandatory requirement needs a component implementation path')
    order = topological({key: value['needs'] for key, value in components.items()})
    data = data | {'order': order}
    state.update(phase='designed', architecture=data, architecture_id=digest(data), cro=cro_plan(data))


def write_package(path, spec, files):
    manifest = {'name': spec['package'], 'version': spec['version'], 'description': f"Local Codex package for {spec['package']}",
                'skills': './skills/'}
    files = files | {'.codex-plugin/plugin.json': encode(manifest).encode() + b'\n'}
    marker = upgrade.make_manifest(files, spec['package'], spec['version'])
    evolution.materialize(path, files | {upgrade.MARKER: encode(marker).encode() + b'\n'})


def implement(registry, spec, state, data):
    from .builder_research import pin_sources
    if pin_sources(spec.get('sources', {})) != spec['pins']:
        raise ValueError('authorized source changed since requirement analysis')
    files = source(spec, data['directory'])
    if skills(files) != sorted(state['architecture']['components']):
        raise ValueError('implementation skills differ from the reviewed architecture')
    current = hashes(files)
    revision = digest(current)
    if 'implementation' in state:
        previous = state['implementation']['files']
        changed = {p for p in current.keys() | previous.keys() if current.get(p) != previous.get(p)}
        findings = [finding for finding in state['findings'].values() if not finding.get('closed')]
        if not changed or not findings or changed - {p for f in findings for p in f['paths']}:
            raise ValueError('revision changes must address open findings and preserve unrelated files')
        from .builder_research import cro_plan
        addressed = [f for f in findings if changed.intersection(f['paths'])]
        state['retry'] = cro_plan(state['architecture'], {f['component'] for f in addressed})
        for finding in addressed:
            submission = {'assignment':finding['assignment']['id'],'before':state['implementation']['revision'],
                          'after':revision,'changed':sorted(changed.intersection(finding['paths']))}
            finding.setdefault('submissions',[]).append(submission | {'id':digest(submission)})
    with TemporaryDirectory(dir=registry.directory, prefix='builder-implementation-') as scratch:
        stage = Path(scratch) / 'package'
        write_package(stage, spec, files)
        package = upgrade.stage(registry, stage, spec['package'])
    previous_revision = state.get('implementation',{}).get('revision')
    track = state.setdefault('revisions',{})
    if revision in track:
        raise ValueError('revision returns to previously reviewed bytes; use a fresh evidence disposition')
    track[revision] = {'predecessor':previous_revision,'manifest':package['manifest'],'files':current}
    state.update(phase='implemented', implementation={'revision': revision, 'files': current,
                 'manifest': package['manifest'], 'directory': data['directory']},
                 findings=state.get('findings', {}), reviews=state.get('reviews', {}))


def review_scope(spec, key):
    return {'workspace': spec['scope'], 'package': spec['package'], 'skill': 'builder', 'version': spec['version'],
            'source_digest': key}


def review(db, key, spec, state, data):
    """Reuse CEE's enrolled reviewer authentication, without target enrollment."""
    envelope = data['envelope']
    secret = trust._read_key(data['credential'])
    if (envelope['kind'] != 'artifact_review' or envelope['scope'] != review_scope(spec,key)
            or envelope['actor'] == spec['producer'] or envelope.get('basis') not in ('observed', 'controlled')
            or trust.authenticate(db, envelope, data['signature'], secret) != 'reviewer'):
        raise ValueError('independent, correctly scoped reviewer evidence is required')
    payload = envelope['payload']
    stage = payload['checkpoint']
    if stage not in CHECKPOINTS:
        raise ValueError('unknown review checkpoint')
    revision = state['architecture_id'] if stage == 'architecture' else state['implementation']['revision']
    if payload['revision'] != revision:
        raise ValueError('review must bind the current exact revision')
    if stage == 'final' and (state.get('acceptance', {}).get('revision') != revision
                             or not state['acceptance']['all_passed']):
        raise ValueError('final review requires current successful functional verification')
    if stage == 'implementation' and state['reviews'].get('architecture', {}).get('revision') != state['architecture_id']:
        raise ValueError('architecture review is required before implementation review')
    if stage == 'final' and state['reviews'].get('implementation', {}).get('revision') != revision:
        raise ValueError('final review requires current implementation review')
    evidence = payload['evidence']
    if not identifier(evidence):
        raise ValueError('an independent execution or inspection reference is required')
    used = state.setdefault('review_evidence', [])
    if evidence in used or envelope['id'] in used:
        raise ValueError('existing evidence cannot attest a new review')
    supplied = payload['findings']
    closures = payload['closes']
    if not isinstance(supplied, list) or not isinstance(closures, list):
        raise ValueError('review findings and closures must be explicit lists')
    findings = state.setdefault('findings', {})
    for finding in supplied:
        label = finding['id']
        component = finding['component']
        paths = finding['paths']
        if (not identifier(label) or label in findings or component not in state['architecture']['components']
                or finding['severity'] not in {'critical', 'major', 'minor'}
                or not all(text(finding[k]) for k in ('observation','correction','acceptance'))
                or not isinstance(paths, list) or not paths or not all(targets.relative(p) for p in paths)
                or any(not (p.startswith(f'skills/{component}/') or p.startswith(('shared/', 'tests/', 'scripts/', 'docs/')))
                       for p in paths)):
            raise ValueError('a finding must have a stable identity, component and bounded correction paths')
        opened = finding | {'revision':revision,'checkpoint':stage,'evidence':evidence,
                            'reviewer':envelope['actor'],'round':envelope['id'],
                            'package':spec['package'],'version':spec['version'],
                            'blocking':finding['severity'] in {'critical','major'}}
        assignment = {'finding':label,'finding_digest':digest(opened),'producer':spec['producer'],
                      'component':component,'scope':paths,'task':finding['correction'],
                      'acceptance':finding['acceptance'],'outcomes':['corrected','verified-already']}
        findings[label] = opened | {'assignment':assignment | {'id':digest(assignment)},
                                    'acceptance_when_opened':state.get('acceptance', {}).get('receipt')}
    for closure in closures:
        found = findings.get(closure['id'])
        if (not found or found.get('closed') or found['checkpoint'] != stage
                or closure['origin'] != found['revision'] or closure['assignment'] != found['assignment']['id']
                or not text(closure['observation']) or not text(closure['checks']) or closure['mode'] not in {'corrected', 'verified-already'}
                or (closure['mode'] == 'corrected' and (revision == found['revision']
                    or stage == 'implementation' and not any(
                        sub['id'] == closure.get('submission') and sub['after'] == revision
                        for sub in found.get('submissions',[]))))
                or (stage == 'implementation' and not (
                    state.get('acceptance', {}).get('revision') == revision and state['acceptance']['all_passed']
                    and closure['verification'] == state['acceptance']['receipt']
                    and closure['verification'] != found['acceptance_when_opened']))
                or not text(closure['verification'])):
            raise ValueError('finding disposition requires independent exact-revision evidence')
        found['closed'] = closure | {'revision':revision,'evidence':evidence,'verifier':envelope['actor']}
    blocking = [label for label,f in findings.items() if f['checkpoint'] == stage
                and f['severity'] in {'major','critical'} and not f.get('closed')]
    criteria = payload['criteria']
    if not isinstance(criteria, dict) or set(criteria) != set(QUALITY) or not all(type(v) is bool for v in criteria.values()):
        raise ValueError('the review must evaluate the seven quality dimensions')
    used.extend((evidence, envelope['id']))
    result = {'revision':revision,'evidence':evidence,'reviewer':envelope['actor'],'passed':not blocking
              and all(criteria.values()),'blocking':blocking,'criteria':criteria,'round':envelope['id']}
    state.setdefault('reviews', {})[stage] = result
    state.setdefault('review_rounds',[]).append(result | {'checkpoint':stage,'findings':[f['id'] for f in supplied],
                                                        'closures':[c['id'] for c in closures]})


def defer(db,key,spec,state,data):
    envelope = data['envelope']
    if (envelope['kind'] != 'artifact_feedback' or envelope['scope'] != review_scope(spec,key)
            or envelope['basis'] not in {'observed','controlled'}
            or trust.authenticate(db,envelope,data['signature'],trust._read_key(data['credential'])) != 'owner'):
        raise ValueError('deferral requires existing scoped owner authority')
    payload = envelope['payload']
    finding = state.get('findings',{}).get(payload['id'])
    if (not finding or not finding['blocking'] or finding.get('closed') or finding.get('deferral')
            or payload['assignment'] != finding['assignment']['id']
            or not all(text(payload[k]) for k in ('gate','specialist','required_verification'))):
        raise ValueError('deferral must bind an open material finding to a responsible specialist and gate')
    finding['deferral'] = payload | {'owner':envelope['actor'],'authority':envelope['id']}


def advance(registry, key, operation, data):
    with service.lock(registry, 'builder.lock'):
        with registry.connection() as db:
            spec, state = load(db, key)
            phase = state['phase']
            if operation == 'raw' and phase == 'analyzed':
                checkpoint_raw(registry, spec, state, data)
            elif operation == 'research' and phase == 'raw':
                research(spec, state, data)
            elif operation == 'design' and phase in {'researched', 'designed'}:
                if phase == 'designed' and state.get('reviews', {}).get('architecture', {}).get('passed'):
                    raise ValueError('a passing architecture is immutable for this build')
                architecture(spec, state, data)
            elif operation == 'implement' and phase in {'designed', 'implemented'}:
                checked = state.get('reviews', {}).get('architecture', {})
                if not checked.get('passed') or checked['revision'] != state['architecture_id']:
                    raise ValueError('resolve architecture review before implementing')
                implement(registry, spec, state, data)
            elif operation == 'review' and phase in {'designed', 'implemented'}:
                review(db, key, spec, state, data)
            elif operation == 'defer' and phase in {'designed', 'implemented'}:
                defer(db,key,spec,state,data)
            elif operation == 'test' and phase == 'implemented':
                from .builder_release import verify
                state['acceptance'] = verify(registry, spec, state, data)
            elif operation == 'package' and phase in {'implemented', 'packaged'}:
                from .builder_release import archive
                state['package'] = archive(registry, spec, state, data)
                state['phase'] = 'packaged'
            else:
                raise ValueError(f'{operation} is unavailable during {phase}')
            receipt = {k: v for k, v in data.items() if k not in ('credential', 'signature')}
            save(db, key, state, operation, receipt)
        return status(registry, key)
