"""Evidence-bound source candidates and version lineage for selected local targets."""

from contextlib import closing
import difflib
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import service, targets, upgrade
from .selective import opted_out
from .store import digest, encode, identifier, now, scope_key


DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_plans (
        id TEXT PRIMARY KEY, target TEXT NOT NULL, scope TEXT NOT NULL, descriptor TEXT NOT NULL,
        state TEXT NOT NULL, result TEXT NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evolution_lesson_paths (
        target TEXT NOT NULL, lesson TEXT NOT NULL, revision INTEGER NOT NULL, paths TEXT NOT NULL,
        reference TEXT NOT NULL, PRIMARY KEY(target,lesson,revision))""",
    """CREATE TABLE IF NOT EXISTS evolution_inheritance (
        candidate TEXT NOT NULL, target TEXT NOT NULL, scope TEXT NOT NULL, lesson TEXT NOT NULL,
        revision INTEGER NOT NULL, disposition TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(candidate,lesson))""",
    "CREATE INDEX IF NOT EXISTS evolution_inheritance_scope ON evolution_inheritance(scope,lesson,revision)",
    """CREATE TABLE IF NOT EXISTS evolution_activation (
        target TEXT NOT NULL, candidate TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE,
        transaction_id TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evolution_opportunities (
        target TEXT NOT NULL, lesson TEXT NOT NULL, revision INTEGER NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(target,lesson,revision))""",
)
VERS = re.compile(r'(?P<prefix>v?)(?P<base>(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))'
                  r'(?:(?P<separator>[-.]?)(?P<kind>dev|alpha|a|beta|b|rc)(?P<join>[-.]?)(?P<number>[0-9]+)?)?'
                  r'(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?\Z', re.ASCII)
PHASES = {'dev':0,'a':1,'alpha':1,'b':2,'beta':2,'rc':3,None:4}


def version_parts(value):
    found = VERS.fullmatch(value) if isinstance(value, str) and len(value) <= 64 else None
    if not found:
        raise ValueError('unsupported target release version')
    return found


def version(value):
    parsed = version_parts(value)
    return (*map(int,parsed['base'].split('.')), PHASES[parsed['kind']], int(parsed['number'] or 0))


def next_release(value):
    parsed = version_parts(value)
    if parsed['kind']:
        join = parsed['join'] if parsed['number'] is not None else '.'
        return (parsed['prefix']+parsed['base']+parsed['separator']+parsed['kind']+
                join+str(int(parsed['number'] or 0)+1))
    major,minor,patch = map(int,parsed['base'].split('.'))
    return f"{parsed['prefix']}{major}.{minor}.{patch+1}"


def target(db, name):
    row = targets.status(db, name)
    if row['effective_mode'] != 'evolve':
        raise ValueError('source evolution requires an active EVOLVE target')
    spec = row['descriptor']
    targets.validate(spec | {'mode': 'evolve'})
    if opted_out(db, spec['scope']):
        raise ValueError('the workspace opted out')
    return spec


def queue_validated(db, lesson, evidence):
    row = db.execute('''SELECT t.id,l.revision,l.basis,l.kind,l.state FROM lessons l JOIN evolution_targets t
                        ON t.scope=l.scope WHERE l.id=? AND t.mode='evolve' AND t.paused=0 AND t.removed=0''',
                     (lesson,)).fetchone()
    if (not row or row[2] not in ('observed','controlled')
            or row[3] in ('owner_policy','owner_preference') and row[4] != 'approved'):
        return
    db.execute('INSERT OR IGNORE INTO evolution_opportunities VALUES (?,?,?,?)', (row[0],lesson,row[1],evidence))


def opportunities(db, name):
    rows = db.execute('''SELECT e.lesson,e.revision,e.evidence FROM evolution_opportunities e
                         JOIN lessons l ON l.id=e.lesson AND l.revision=e.revision
                         JOIN evolution_targets t ON t.id=e.target AND t.scope=l.scope
                         WHERE e.target=? AND l.state IN ('validated','approved') ORDER BY e.lesson LIMIT 100''',
                      (name,))
    return [{'lesson':lesson,'revision':revision,'verification_evidence':reference}
            for lesson,revision,reference in rows]


def snapshot(spec):
    source = spec['source']
    repo = targets.source_path(source['repository'])
    tree_path = subprocess.check_output(['git', '-C', str(repo), 'rev-parse', '--show-toplevel'],
                                        text=True, timeout=5).strip()
    if Path(tree_path).resolve() != repo:
        raise ValueError('source must name the exact Git repository root')
    if not os.access(repo, os.W_OK) or repo.stat().st_uid != os.getuid():
        raise PermissionError('source requires the local owner’s existing repository access')
    archive = subprocess.check_output(['git', '-C', str(repo), 'archive', '--format=tar', source['commit']], timeout=20)
    if len(archive) > upgrade.MAX_BYTES * 2:
        raise ValueError('repository archive exceeds the isolated candidate limit')
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as packed:
        for member in packed:
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or '.git' in path.parts:
                raise ValueError('repository contains an unsafe path')
            if member.isdir():
                continue
            if not member.isfile() or member.name in files or len(files) >= upgrade.MAX_FILES:
                raise ValueError('candidate source requires bounded regular files')
            with closing(packed.extractfile(member)) as data:
                files[member.name] = data.read()
    identity = upgrade.make_manifest(files, spec['scope']['package'], spec['scope']['version'])
    manifest = json.loads(files[source['manifest']])
    if (digest(identity) != spec['scope']['source_digest'] or manifest.get('name') != spec['scope']['package']
            or manifest.get('version') != spec['scope']['version']):
        raise ValueError('repository commit does not match the exact enrolled source scope')
    return files


def plan(registry, name, proposal_id, edits, *, host_evidence=None):
    if not identifier(proposal_id) or not isinstance(edits, list) or not 1 <= len(edits) <= 8:
        raise ValueError('an existing improvement and bounded exact edits are required')
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        spec = target(db, name)
        key = scope_key(spec['scope'])
        proposal, lesson_id, revision = validated(db, key, proposal_id)
        next_version = proposal['target_version']
        if version(next_version) <= version(spec['scope']['version']):
            raise ValueError('candidate version must advance the selected baseline')
        paths = set()
        for edit in edits:
            if (not isinstance(edit, dict) or set(edit) != {'path','before','after'}
                    or str(targets.relative(edit['path'])) not in spec['source']['paths']
                    or edit['path'] in paths
                    or PurePosixPath(edit['path']).is_relative_to(spec['source']['tests']['directory'])
                    or not all(isinstance(edit[k], str) and 0 < len(edit[k].encode()) <= 16384 for k in ('before', 'after'))
                    or edit['before'] == edit['after']):
                raise ValueError('edits must be exact, in scope and preserve the independent test files')
            paths.add(edit['path'])
        descriptor = {'target': name, 'source': spec['source'], 'scope': spec['scope'], 'project': spec['project'],
                      'proposal': proposal_id, 'lesson': lesson_id, 'revision': revision,
                      'version': next_version, 'edits': edits}
        if host_evidence is not None:
            if not identifier(host_evidence):
                raise ValueError('the host receipt must have an opaque execution reference')
            descriptor['host_evidence'] = host_evidence
        candidate = digest(descriptor)
        db.execute('INSERT OR IGNORE INTO evolution_plans VALUES (?,?,?,?,?,?,?)',
                   (candidate, name, key, encode(descriptor), 'planned', '{}', now()))
        return {'candidate': candidate, 'target': name, 'supporting_lesson': lesson_id,
                'changed_paths': sorted(paths), 'version': next_version, 'model_calls': 0, 'status': 'planned'}


def propose(registry, name, lesson, *, next_version=None):
    """Turn an independently validated lesson into a proposal under the selected target policy."""
    from . import improvement

    if not identifier(lesson):
        raise ValueError('an exact validated lesson is required')
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        spec = target(db,name)
        key = scope_key(spec['scope'])
        row = db.execute('''SELECT proposal,kind,basis,state,revision FROM lessons WHERE id=? AND scope=?''',
                         (lesson,key)).fetchone()
        if (not row or row[2] not in ('controlled','observed') or row[3] not in ('validated','approved')
                or row[1] in ('owner_policy','owner_preference') and row[3] != 'approved'):
            raise ValueError('proposal requires a current validated lesson in this target')
        current = version(spec['scope']['version'])
        candidate = next_version or next_release(spec['scope']['version'])
        if version(candidate) <= current:
            raise ValueError('candidate version must advance the selected baseline')
        sources = [source[0] for source in db.execute('''SELECT evidence FROM lesson_sources WHERE lesson=?
                                                        ORDER BY evidence LIMIT 16''',(lesson,))]
        if not sources:
            raise ValueError('the lesson has no available source evidence')
        learned = json.loads(row[0])
        constraints = db.execute('''SELECT limitations,required_validation FROM selective_constraints WHERE lesson=?''',
                                 (lesson,)).fetchone()
        payload = {'schema':'cee.improvement.v1','lesson':lesson,'revision':row[4],'trigger':'validated_lesson',
                   'evidence':sources,'target_version':candidate,'target_digest':spec['scope']['source_digest'],
                   'problem':learned['finding'],'cause':None,'change':learned['guidance'],
                   'applicability':learned['applicability']['task_family'],
                   'limitations':json.loads(constraints[0]) if constraints else [],'benefit':'reusable_validated_method',
                   'risks':['regression'],'validation':constraints[1] if constraints else 'existing_target_regression',
                   'authority':'scoped_owner','rollback':'restore_previous_verified_package'}
        improvement.validate(payload)
        # The proposal is a deterministic projection of existing evidence, not a new producer receipt.
        identity = digest([key,row[2],payload])
        saved = db.execute('INSERT OR IGNORE INTO improvement_plans VALUES (?,?,?,?,?,?,?)',
                           (identity,lesson,key,row[2],sources[0],now(),encode(payload)))
        if saved.rowcount:
            targets.history_event(db,name,'improvement_proposed',{'proposal':identity,'lesson':lesson})
        return {'status':'proposed','id':identity,'version':candidate,'lesson':lesson,
                'eligible_paths':spec['source']['paths'],'expected_validation':spec['source']['tests'],'model_calls':0}


def validated(db, key, proposal_id):
    row = db.execute('''SELECT p.payload,l.id,l.revision,l.state,l.kind FROM improvement_plans p
                        JOIN lessons l ON l.id=p.lesson AND l.scope=p.scope AND l.basis=p.basis
                        WHERE p.id=? AND p.scope=? AND p.basis IN ('controlled','observed')''',
                     (proposal_id, key)).fetchone()
    if (not row or row[3] not in ('validated','approved')
            or row[4] in ('owner_policy','owner_preference') and row[3] != 'approved'):
        raise ValueError('candidate requires a current validated evidence-bound improvement proposal')
    proposal = json.loads(row[0])
    if proposal['revision'] != row[2] or proposal['target_digest'] != json.loads(key)['source_digest']:
        raise ValueError('the lesson revision or source no longer matches the improvement proposal')
    return proposal, row[1], row[2]


def materialize(directory, files):
    directory.mkdir(mode=0o700)
    for relative, data in files.items():
        dest = directory / relative
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(data)


def tests(directory, selection, scratch, *, python=sys.executable):
    from tempfile import TemporaryFile

    command = [python, '-B', '-m', 'unittest', 'discover', '-s', selection['directory'], '-p', selection['pattern']]
    env = {'PATH': os.defpath, 'HOME': str(scratch), 'TMPDIR': str(scratch), 'PYTHONNOUSERSITE': '1'}
    started = monotonic()
    with TemporaryFile(dir=scratch) as output:
        process = subprocess.run(command, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                 stderr=subprocess.STDOUT, timeout=90)
        output.seek(0, os.SEEK_END)
        size = output.tell()
        output.seek(max(0, size - 65536))
        tail = output.read().decode('utf-8', 'replace')
    ran = re.findall(r'^Ran (\d+) tests? in ', tail, re.MULTILINE)
    return {'exit': process.returncode, 'tests': int(ran[-1]) if ran else 0,
            'assertion_failure': bool(re.search(r'^FAILED \(failures=[1-9][0-9]*\)$', tail, re.MULTILINE)),
            'all_passed': bool(re.search(r'^OK$',tail,re.MULTILINE)),
            'seconds': round(monotonic() - started, 4), 'log_tail_sha256': hashlib.sha256(tail.encode()).hexdigest()}


def candidate_area(registry):
    area = registry.directory / 'skill-candidates'
    area.mkdir(mode=0o700, exist_ok=True)
    if area.is_symlink() or area.stat().st_uid != os.getuid() or area.stat().st_mode & 0o077:
        raise ValueError('candidate area must be private')
    return area


def load_plan(db, identity):
    if not isinstance(identity, str) or not re.fullmatch('[0-9a-f]{64}', identity):
        raise ValueError('an exact candidate digest is required')
    row = db.execute('SELECT target,scope,descriptor,state,result FROM evolution_plans WHERE id=?', (identity,)).fetchone()
    if row is None:
        raise ValueError('unknown skill candidate')
    return row[0], row[1], json.loads(row[2]), row[3], json.loads(row[4])


def check_plan(db, name, key, descriptor):
    spec = target(db, name)
    if (scope_key(spec['scope']) != key or spec['project'] != descriptor['project']
            or spec['source'] != descriptor['source']):
        raise ValueError('the target has changed since planning')
    _, lesson, revision = validated(db, key, descriptor['proposal'])
    if (lesson, revision) != (descriptor['lesson'], descriptor['revision']):
        raise ValueError('the candidate no longer matches the validated lesson')
    return spec


def build(registry, identity):
    """Build one retry-safe candidate. Source and runtime package pointers are read-only here."""
    with service.lock(registry, 'skill-evolution.lock'):
        area = candidate_area(registry)
        from . import component
        with registry.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            name, key, descriptor, state, receipt = load_plan(db, identity)
            spec = check_plan(db, name, key, descriptor)
            profile = component.profile(db,name,key)
            if state in ('validated','failed'):
                return receipt
            if state == 'running':
                return {'status': 'interrupted_review_required', 'candidate': identity}
            db.execute("UPDATE evolution_plans SET state='running' WHERE id=?", (identity,))
        try:
            if profile or component.requires_source_workflow(spec):
                return component.build(registry,identity,name,key,descriptor,spec,profile,area)
            with TemporaryDirectory(dir=area) as temp:
                scratch = Path(temp)
                original = snapshot(spec)
                changed = dict(original)
                for edit in descriptor['edits']:
                    path = edit['path']
                    prior = original.get(path, b'').decode('utf-8')
                    if prior.count(edit['before']) != 1:
                        raise ValueError('each proposed edit must match its exact source once')
                    changed[path] = prior.replace(edit['before'], edit['after'], 1).encode('utf-8')
                manifest_path = spec['source']['manifest']
                changed[manifest_path] = (json.dumps(json.loads(original[manifest_path]) | {'version': descriptor['version']},
                                                     ensure_ascii=False, indent=2) + '\n').encode()
                changed['CHANGELOG.md'] = original.get('CHANGELOG.md', b'# Changelog\n') + (
                    f"\n## {descriptor['version']}\n\n- Evidence-bound capability update. Lesson `{descriptor['lesson']}`.\n").encode()
                paths = sorted(path for path, data in changed.items() if original.get(path) != data)
                baseline, candidate = scratch / 'baseline', scratch / 'candidate'
                materialize(baseline, original)
                materialize(candidate, changed)
                before = tests(baseline, spec['source']['tests'], scratch)
                after = tests(candidate, spec['source']['tests'], scratch)
                # The same independently retained test must fail on the old source and pass on the candidate.
                if (not before['assertion_failure'] or after['exit'] != 0 or not after['all_passed'] or before['tests'] == 0
                        or before['tests'] != after['tests']):
                    raise ValueError('a comparable red-to-green regression was not verified')
                if upgrade.tree(candidate) != changed or upgrade.tree(baseline) != original:
                    raise ValueError('validation changed package evidence')
                manifest = upgrade.make_manifest(changed, spec['scope']['package'], descriptor['version'])
                manifest_id = digest(manifest)
                (candidate / upgrade.MARKER).write_text(encode(manifest) + '\n')
                upgrade.verify(upgrade.tree(candidate))
                diff = ''.join(line for path in paths for line in difflib.unified_diff(
                    original.get(path, b'').decode().splitlines(keepends=True), changed[path].decode().splitlines(keepends=True),
                    f'a/{path}', f'b/{path}'))
                with ZipFile(scratch / 'candidate.zip', 'w', ZIP_DEFLATED) as bundle:
                    for path, data in sorted(upgrade.tree(candidate).items()):
                        info = ZipInfo(path, date_time=(2020, 1, 1, 0, 0, 0))
                        info.compress_type = ZIP_DEFLATED
                        bundle.writestr(info, data)
                with ZipFile(scratch / 'candidate.zip') as bundle:
                    if upgrade.verify({path:bundle.read(path) for path in bundle.namelist()})[1] != manifest_id:
                        raise ValueError('candidate archive differs from its staged package')
                destination = area / identity
                with registry.connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    check_plan(db, name, key, descriptor)
                    next_scope = spec['scope'] | {'version': descriptor['version'], 'source_digest': manifest_id}
                    record_inheritance(db, identity, name, key, scope_key(next_scope), descriptor['lesson'], paths)
                    destination.mkdir(mode=0o700)
                    candidate.rename(destination / 'package')
                    (scratch / 'candidate.zip').rename(destination / 'candidate.zip')
                    service.atomic(destination / 'candidate.patch', diff.encode())
                    receipt = {'status': 'validated', 'candidate': identity, 'manifest': manifest_id,
                               'scope': next_scope, 'changed_paths': paths, 'lesson': descriptor['lesson'],
                               'baseline_tests': before, 'candidate_tests': after, 'package': str(destination / 'package'),
                               'archive': str(destination / 'candidate.zip'), 'diff': str(destination / 'candidate.patch'),
                               'diff_sha256': hashlib.sha256(diff.encode()).hexdigest(), 'model_calls': 0}
                    db.execute("UPDATE evolution_plans SET state='validated',result=? WHERE id=?",
                               (encode(receipt), identity))
                    targets.history_event(db, name, 'candidate_validated', {'candidate': identity, 'manifest': manifest_id})
                return receipt
        except (ValueError, OSError, KeyError, tarfile.TarError, subprocess.SubprocessError) as error:
            receipt = {'status': 'failed', 'candidate': identity, 'reason': str(error), 'model_calls': 0}
            with registry.connection() as db:
                db.execute("UPDATE evolution_plans SET state='failed',result=? WHERE id=?", (encode(receipt), identity))
            return receipt


def bind_lesson(registry, name, lesson, paths, reference):
    if not identifier(reference) or not isinstance(paths, list) or not paths or len(paths) > 24:
        raise ValueError('exact dependency paths and an applicability reference are required')
    clean = sorted({str(targets.relative(path)) for path in paths})
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        spec = target(db, name)
        row = db.execute('SELECT revision,state,kind FROM lessons WHERE id=? AND scope=?',
                         (lesson, scope_key(spec['scope']))).fetchone()
        if (not row or row[1] not in ('validated','approved')
                or row[2] in ('owner_policy','owner_preference') and row[1] != 'approved'):
            raise ValueError('only a validated scoped lesson can be bound')
        files = snapshot(spec)
        if any(path not in files for path in clean):
            raise ValueError('unverified dependency path')
        db.execute('INSERT INTO evolution_lesson_paths VALUES (?,?,?,?,?) ON CONFLICT(target,lesson,revision) DO NOTHING',
                   (name, lesson, row[0], encode(clean), reference))
        prior = db.execute('SELECT paths,reference FROM evolution_lesson_paths WHERE target=? AND lesson=? AND revision=?',
                           (name, lesson, row[0])).fetchone()
        if prior != (encode(clean), reference):
            raise ValueError('a lesson revision is already pinned to different dependencies')
        return {'lesson': lesson, 'revision': row[0], 'paths': clean}


def record_inheritance(db, identity, name, old_key, new_key, integrated, paths):
    rows = db.execute('''SELECT l.id,l.revision,l.state,d.paths FROM lessons l
                         LEFT JOIN evolution_lesson_paths d ON d.lesson=l.id AND d.revision=l.revision AND d.target=?
                         WHERE l.scope=?''', (name, old_key)).fetchall()
    for lesson, revision, status, dependency in rows:
        if status in ('retired','rejected','reopened'):
            outcome, reason = ('REGRESSION','reopened') if status == 'reopened' else ('RETIRED',status)
        elif status not in ('validated','approved'):
            outcome, reason = 'REVALIDATION_REQUIRED','lesson_not_validated'
        elif lesson == integrated:
            outcome, reason = 'INTEGRATED','candidate_regression_passed'
        elif dependency is None or set(json.loads(dependency)) & set(paths):
            outcome, reason = 'REVALIDATION_REQUIRED','dependency_unknown_or_changed'
        else:
            outcome, reason = 'ACTIVE','verified_dependencies_unchanged'
        db.execute('INSERT INTO evolution_inheritance VALUES (?,?,?,?,?,?,?)',
                   (identity, name, new_key, lesson, revision, outcome, reason))


def inheritance(db, identity):
    return [{'lesson': l, 'revision': rev, 'disposition': state, 'reason': reason} for l, rev, state, reason in
            db.execute('SELECT lesson,revision,disposition,reason FROM evolution_inheritance WHERE candidate=? ORDER BY lesson',
                       (identity,))]


def active_version(db, scope):
    row = db.execute('SELECT target,candidate,transaction_id FROM evolution_activation WHERE scope=?', (scope,)).fetchone()
    if not row:
        return None
    root = Path(db.execute('PRAGMA database_list').fetchone()[2]).parent
    marker = root / 'packages' / row[0] / 'active.json'
    try:
        observed = json.loads(upgrade._read_marker(marker) or b'null')
    except (ValueError, OSError):
        return None
    if observed is None or observed.get('transaction') != row[2]:
        return None
    return row


def activate(registry, identity):
    with service.lock(registry, 'skill-evolution.lock'), service.lock(registry,'target-policy.lock'):
        with registry.connection() as db:
            name, key, descriptor, state, receipt = load_plan(db, identity)
            check_plan(db, name, key, descriptor)
            if state != 'validated' or name == 'global':
                raise ValueError('only a validated isolated skill candidate is eligible')
            if 'package' not in receipt:
                raise ValueError('this verified source candidate requires its existing package release workflow')
        staged = upgrade.stage(registry, receipt['package'], name)
        if staged['manifest'] != receipt['manifest']:
            raise ValueError('staged manifest differs from the validated candidate')
        previous = upgrade._read_marker(registry.directory/'packages'/name/'active.json')
        if previous is not None and json.loads(previous).get('manifest') not in (
                descriptor['scope']['source_digest'], staged['manifest']):
            raise ValueError('active package has advanced beyond the planned baseline')
        result = upgrade.activate(registry, name, staged['manifest'], receipt['scope'])
        with registry.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR REPLACE INTO evolution_activation VALUES (?,?,?,?)',
                       (name, identity, scope_key(receipt['scope']), result['transaction']))
            if result['status'] != 'already_active':
                db.execute('UPDATE evolution_topics SET evolved_at=? WHERE target=? AND scope=?', (now(), name, key))
                targets.history_event(db, name, 'activated', {'candidate': identity, 'transaction': result['transaction']})
        return result


def rollback(registry, identity):
    with service.lock(registry, 'skill-evolution.lock'), service.lock(registry,'target-policy.lock'):
        with registry.connection() as db:
            name, key, descriptor, state, receipt = load_plan(db, identity)
            if state != 'validated':
                raise ValueError('unknown validated candidate')
            row = active_version(db, scope_key(receipt['scope']))
            if row is None or row[1] != identity:
                raise ValueError('candidate is no longer active')
        result = upgrade.rollback(registry, name, row[2], receipt['scope'])
        with registry.connection() as db:
            current = targets.status(db,name)
            if current.get('descriptor',{}).get('scope') == receipt['scope']:
                restored = current['descriptor'] | {'scope':descriptor['scope'],'source':descriptor['source']}
                db.execute('UPDATE evolution_targets SET scope=?,descriptor=? WHERE id=?', (key,encode(restored),name))
            targets.history_event(db, name, 'rolled_back', {'candidate': identity, 'transaction': row[2]})
        return result


def adopt(registry, identity, commit):
    """Bind a later source epoch to an explicitly committed, exactly active edition."""
    with (service.lock(registry,'skill-evolution.lock'), service.lock(registry,'target-policy.lock'),
          registry.connection() as db):
        db.execute('BEGIN IMMEDIATE')
        name, key, _, state, receipt = load_plan(db,identity)
        if state != 'validated':
            raise ValueError('an exact validated active candidate is required')
        spec = target(db,name)
        next_key = scope_key(receipt['scope'])
        active = active_version(db,next_key)
        if active is None or active[:2] != (name,identity):
            raise ValueError('only the active candidate can become the next source baseline')
        if scope_key(spec['scope']) not in (key,next_key):
            raise ValueError('the selected target is pinned to a different source epoch')
        next_spec = spec | {'scope':receipt['scope'],'source':spec['source'] | {'commit':commit}}
        targets.validate(next_spec)
        snapshot(next_spec)
        edition = db.execute('SELECT target FROM evolution_target_editions WHERE scope=?', (next_key,)).fetchone()
        if edition is not None and edition[0] != name:
            raise ValueError('the edition is already bound to another target')
        if next_spec != spec:
            db.execute('UPDATE evolution_targets SET scope=?,descriptor=? WHERE id=?', (next_key,encode(next_spec),name))
            db.execute('INSERT OR IGNORE INTO evolution_target_editions VALUES (?,?)', (next_key,name))
            targets.history_event(db,name,'source_adopted',{'candidate':identity,'commit':commit})
        return {'status':'source_adopted','candidate':identity,'scope':receipt['scope'],'source_commit':commit}
