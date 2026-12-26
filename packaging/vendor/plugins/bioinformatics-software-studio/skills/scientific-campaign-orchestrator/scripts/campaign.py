#!/usr/bin/env python3
"""Local, opt-in Codex CLI supervisor for resumable scientific pipeline campaigns.

Never runs merely because the Plugin is installed. Never deletes user data,
merges branches, or bypasses a scientific verification step. Codex must be
installed and authenticated on the user's machine to execute live work.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scientific-data-lifecycle/scripts'))
import reference_storage as storage
sys.path.insert(0, str(Path(__file__).resolve().parent))
import reference_acceptance as reference

REL = Path('.development/bioinformatics-studio/continuous-campaign')
CANDIDATE_RE = re.compile(r'^[a-z][a-z0-9-]{1,62}$')
REQUIRED_EVIDENCE = ('scientific', 'manual_gui', 'regression', 'archive')
STORAGE_PAUSE = 'STORAGE_ACCEPTANCE_PENDING'
REFERENCE_PAUSE = 'REFERENCE_ACCEPTANCE_PENDING'
PAUSED_STATES = ('PAUSED_AT_20', 'STOPPED', 'PAUSED_ERROR', 'PAUSED_STORAGE',
                 'PAUSED_CALL_BUDGET', 'PAUSED_NO_CANDIDATES', STORAGE_PAUSE, REFERENCE_PAUSE)
GB = 1024 ** 3
# This process holds the inherited lease for the life of the Codex subprocess.
# A caught SIGTERM lets the guard wait while Codex receives process-group STOP.
CODEX_GUARD = '''
import os
import signal
import subprocess
import sys

signal.signal(signal.SIGTERM, lambda *_: None)
supervisor = int(sys.argv[1])
if os.getppid() != supervisor:
    raise SystemExit(1)
child = subprocess.Popen(sys.argv[2:])
while child.poll() is None:
    if os.getppid() != supervisor:
        os.killpg(os.getpgrp(), signal.SIGTERM)
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgrp(), signal.SIGKILL)
        break
    try:
        child.wait(timeout=0.1)
    except subprocess.TimeoutExpired:
        pass
raise SystemExit(child.returncode)
'''


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def today() -> str:
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f'.tmp-{os.getpid()}')
    with temporary.open('w', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write('\n')
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def load_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError(f'Expected JSON object: {path}')
    return value


def project_paths(project: str) -> tuple[Path, Path]:
    root = Path(project).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Project must be an existing directory')
    current = root
    for component in REL.parts:
        current = current / component
        if current.is_symlink():
            raise ValueError(f'Unsafe symlink in campaign directory: {current}')
    return root, root / REL


def state_paths(project: str) -> tuple[Path, Path, Path]:
    root, folder = project_paths(project)
    return root, folder, folder / 'state.json'


def save_state(path: Path, state: dict) -> None:
    state['updated_at'] = now()
    atomic_json(path, state)


def load_state(project: str) -> tuple[Path, Path, Path, dict]:
    root, folder, path = state_paths(project)
    state = load_json(path)
    if state.get('schema_version') != 1 or state.get('project') != str(root):
        raise ValueError('Campaign state schema or project mismatch; refusing to run')
    return root, folder, path, state


def append_event(folder: Path, event: str, **details) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'events.jsonl').open('a', encoding='utf-8') as f:
        f.write(json.dumps({'timestamp': now(), 'event': event, **details}, ensure_ascii=False) + '\n')


def check_within(root: Path, item: str, *, must_exist: bool = True) -> Path:
    if not isinstance(item, str) or not item or '\x00' in item:
        raise ValueError('Invalid evidence path')
    raw = Path(item)
    file = (root / raw).resolve(strict=must_exist)
    if not file.is_relative_to(root):
        raise ValueError(f'Evidence outside project: {item}')
    if must_exist and (not file.is_file() or file.stat().st_size == 0):
        raise ValueError(f'Evidence not a nonempty file: {item}')
    return file


@contextmanager
def worker_lease(folder: Path):
    fd = os.open(folder / 'worker.lease', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('A campaign supervisor or its Codex subprocess is still active') from exc
        yield fd
    finally:
        # Closing rather than unlocking lets an inherited guard keep the lease.
        os.close(fd)


def lock(folder: Path) -> Path:
    lock_path = folder / 'worker.lock'
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as e:
        try:
            previous = load_json(lock_path)
            pid = previous.get('pid')
            if not isinstance(pid, int) or pid <= 0:
                raise RuntimeError('Unverifiable worker lock; do not overwrite')
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                lock_path.unlink()  # crashed worker only; retry exclusively
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except PermissionError:
                raise RuntimeError('Worker lock process inaccessible; do not overwrite')
            else:
                raise RuntimeError(f'Worker PID {pid} still exists; no concurrent workers')
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError('Campaign worker.lock exists and cannot safely be recovered') from exc
    with os.fdopen(fd, 'w') as f:
        f.write(json.dumps({'pid': os.getpid(), 'created_at': now()}) + '\n')
    return lock_path



def clear_stale_lock(folder: Path) -> None:
    path = folder / 'worker.lock'
    if not path.exists():
        return
    try:
        data = load_json(path)
        pid = data.get('pid')
        if not isinstance(pid, int) or pid <= 0:
            raise RuntimeError('Unverifiable worker PID; do not discard lock')
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            path.unlink()
            return
        except PermissionError:
            raise RuntimeError('Worker PID inaccessible; do not discard lock')
        raise RuntimeError(f'Worker PID {pid} is still running; cannot clear lock')
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        raise RuntimeError('Unsafe worker.lock; inspect before resume') from exc

def stopped(folder: Path) -> str | None:
    path = folder / 'stop.json'
    if not path.exists():
        return None
    value = load_json(path)
    return value.get('mode', 'graceful')


def check_budget(root: Path, folder: Path, path: Path, state: dict) -> bool:
    free_gb = shutil.disk_usage(root).free / GB
    state['available_gb'] = round(free_gb, 3)
    need = float(state['disk_floor_gb']) + float(state['peak_scratch_budget_gb'])
    if not math.isfinite(need) or free_gb < need:
        state['status'] = 'PAUSED_STORAGE'
        state['last_error'] = f'Available {free_gb:.2f} GB below floor+scratch requirement {need:.2f} GB'
        save_state(path, state)
        append_event(folder, 'PAUSED_STORAGE', free_gb=round(free_gb, 3), required_gb=need)
        return False
    if state['call_day'] != today():
        state['call_day'] = today()
        state['calls_today'] = 0
    if state['calls_today'] >= state['max_calls_per_day']:
        state['status'] = 'PAUSED_CALL_BUDGET'
        state['last_error'] = 'Configured daily Codex call budget reached; no more calls without explicit resume/reset.'
        save_state(path, state)
        append_event(folder, 'PAUSED_CALL_BUDGET')
        return False
    return True


def cli_schema(step: str) -> dict:
    if step == 'RESEARCH':
        props = {'step': {'type': 'string', 'enum': ['RESEARCH']},
                 'status': {'type': 'string', 'enum': ['READY', 'NO_CANDIDATES', 'BLOCKED']},
                 'backlog_path': {'type': 'string'},
                 'summary': {'type': 'string'}}
    elif step == 'BUILD':
        props = {'step': {'type': 'string', 'enum': ['BUILD']},
                 'candidate_id': {'type': 'string'},
                 'status': {'type': 'string', 'enum': ['READY_FOR_QA', 'DEFER', 'BLOCKED']},
                 'evidence': {'type': 'object', 'properties': {k: {'type': 'string'} for k in REQUIRED_EVIDENCE},
                              'required': list(REQUIRED_EVIDENCE), 'additionalProperties': False},
                 'summary': {'type': 'string'}}
    elif step == 'QA':
        props = {'step': {'type': 'string', 'enum': ['QA']},
                 'candidate_id': {'type': 'string'},
                 'status': {'type': 'string', 'enum': ['ACCEPT', 'REJECT', 'BLOCKED']},
                 'summary': {'type': 'string'},
                 'verified_evidence': {'type': 'array', 'items': {'type': 'string'}},
                 'findings': {'type': 'array', 'items': {'type': 'object', 'properties': {
                     key: {'type': 'string'} for key in ('wording', 'component', 'required_action', 'acceptance')},
                     'required': ['wording', 'component', 'required_action', 'acceptance'],
                     'additionalProperties': False}},
                 'reference_review': {
                     'type': 'object', 'properties': {
                         **{k: {'type': 'string'} for k in reference.IDENTITY},
                         **{k: {'type': 'boolean'} for k in reference.REVIEW}},
                     'required': list(reference.IDENTITY + reference.REVIEW), 'additionalProperties': False},
                 'storage_review': {
                     'type': 'object', 'properties': {
                         **{k: {'type': 'string'} for k in (*storage.CONTEXT, 'archive_sha256','ledger_sha256')},
                         **{k: {'type': 'boolean'} for k in storage.REVIEW}},
                     'required': [*storage.CONTEXT,'archive_sha256','ledger_sha256',*storage.REVIEW],
                     'additionalProperties': False}}
    else:
        raise ValueError('Unknown step')
    return {'type': 'object', 'properties': props, 'required': list(props), 'additionalProperties': False}


def research_prompt(root: Path, folder: Path, run_dir: Path, state: dict) -> str:
    backlog_file = run_dir / 'new_backlog.json'
    completed = [x['id'] for x in state['candidates']]
    return '\n'.join([
        'STUDIO_PHASE=RESEARCH. One bounded research Goal; do NOT build any pipeline.',
        'Use the installed Bioinformatics Software Studio pipeline-research and scientific-workflow-composition skills.',
        'Project: ' + str(root),
        'Existing campaign state: ' + str(folder / 'state.json'),
        'Previous candidate IDs (never repeat): ' + json.dumps(completed),
        'If this is first research, survey high-value missing pipeline families ONCE, reusing existing AMBP research and coverage.',
        'If research was previously seeded, perform only targeted gap refresh for candidate replenishment, never restart the landscape.',
        'Research directly inspected official methods, independent verification and legal public datasets; never invent evidence.',
        'Record a landscape shortlist (up to 32 candidate IDs per refresh). Deep evidence dossiers follow existing limits (max 8 per research dossier).',
        'Assign QUEUED only when a concrete research question and evidence path can be investigated; missing evidence must be marked as gaps.',
        'Preserve all Owner data. Do not edit source code, campaign state or unrelated files.',
        f'Write JSON to {backlog_file} with schema: ' +
        '{"candidates":[{"id":"lowercase-slug","title":"...","priority":1,"domain":"...","evidence_note":"..."}],"evidence_index":"relative-or-absolute-path-or-empty"}.',
        'The campaign controller will validate and merge the shortlist. Prefer fewer credible candidates over invented ones.',
        'Return READY and the exact backlog_path when saved; NO_CANDIDATES if nothing credible, BLOCKED if source access unavailable.',
    ])


def build_prompt(root: Path, folder: Path, run_dir: Path, state: dict, candidate: dict, slot: Path) -> str:
    return '\n'.join([
        'STUDIO_PHASE=BUILD. Execute exactly ONE finite pipeline development Goal. No recursive campaign spawning.',
        'Use Bioinformatics Software Studio v0.5+ scientific-studio-orchestrator, pipeline-research,',
        'scientific-workflow-composition, tool-integration, validation, manual GUI, release QA and data lifecycle.',
        'Project: ' + str(root),
        'Persisted campaign state: ' + str(folder / 'state.json'),
        'Candidate: ' + json.dumps({k: candidate.get(k) for k in ('id', 'title', 'domain', 'evidence_note')}, ensure_ascii=False),
        'Development run directory: ' + str(run_dir),
        'Authorized finding assignments for this revision: ' + json.dumps(
            candidate.get('edrp_assignments', []), ensure_ascii=False),
        'Reference build storage: ' + str(slot),
        f'Use {Path(storage.__file__)} and its contract at '
        f'{Path(storage.__file__).parents[1] / "references/REFERENCE_STORAGE_CONTRACT.md"}.',
        'Allocate and seal each disposable build file through the CLI in the dedicated scratch slot; '
        'write only to the allocated inode. Preserve originals and shared data outside the slot.',
        'The archive evidence must be the schema v2 Results-Only manifest with actual independent-reader inputs. '
        'Put the archive in a separate directory outside the build slot. Verify the dry run before reporting READY_FOR_QA.',
        f'Retain {reference.RECEIPT} and its linked executable workflow, configuration, trace, registry and science files.',
        f'Follow {Path(__file__).parents[1] / "references/REFERENCE_ACCEPTANCE.md"} before independent QA.',
        'Claim only capabilities demonstrably used by the completed shared-engine run.',
        'This may be a continuation of interrupted work: inspect existing source and receipts before changing anything.',
        'Investigate detailed method evidence, scientific applicability and independent real public benchmark before coding.',
        'Prioritize validated reference reuse, then composition-only, then reusable missing capabilities.',
        'Provide a complete real Manual Mode reference pipeline or scientifically useful verified composition,',
        'real computation, independent scientific checks, GUI reopen/export, source compatibility and Results-Only archive.',
        'Use shared harness; no hardcoded result, synthetic-only claim, new private engine, or copying all raw files into git.',
        'Write four concise, nonempty evidence files within the project for scientific, manual_gui, regression, archive.',
        'Return READY_FOR_QA only if all four evidence files exist and content reports real executed verification.',
        'For missing evidence/data/resources return DEFER or BLOCKED with empty evidence strings; never fake success.',
        'Do not delete protected Owner data, alter another repo, merge main, deploy or incur unapproved costs.',
        'Disk floor (GB): ' + str(state['disk_floor_gb']) + '; peak scratch budget (GB): ' + str(state['peak_scratch_budget_gb']),
        'No Owner question for routine decisions; if unsafe/unavailable, defer and let campaign continue.',
        'Keep final response short and structured. The campaign controller owns state transitions.',
    ])


def qa_prompt(root: Path, folder: Path, run_dir: Path, candidate: dict, build: dict, plan: dict, verified: dict) -> str:
    return '\n'.join([
        'STUDIO_PHASE=QA. Independent scientific/release evaluation; do not edit source or Owner data.',
        'Use the scientific-validation and scientific-release-qa skills; challenge any claim without empirical evidence.',
        'Return one structured findings entry per unresolved issue with exact wording, component, required action and '
        'acceptance evidence. Use an empty list only when no issue is present.',
        'Project: ' + str(root),
        'Candidate ID: ' + candidate['id'],
        'Build summary and claimed evidence: ' + json.dumps(build, ensure_ascii=False),
        'Storage dry run: ' + json.dumps({key: plan[key] for key in
            (*storage.CONTEXT, 'archive_sha256', 'ledger_sha256', 'archive', 'logical_bytes')}, ensure_ascii=False),
        'Reference evidence identity: ' + json.dumps(verified, ensure_ascii=False),
        'Read the archived reference-build.json and its linked workflow, configuration, trace, registry and science receipts.',
        'Compare the executing application and shared engine, verify actual registered descriptors and scientific checks, '
        'then verify existing scientific and project artifacts were preserved.',
        'For ACCEPT supply reference_review with exactly the study_id, run_id and reference_sha256 from the reference identity '
        f'plus independent boolean observations for {", ".join(reference.REVIEW)}.',
        'Exact deletion manifest: ' + str(folder / 'reference-storage' / candidate['id'] / 'dry-run.json'),
        'Reopen and export the separate Results-Only archive in the app with build inputs unavailable to it. '
        'Verify the report and viewer render, provenance is complete, and the app has no remaining references '
        'to the ledger-owned build copies. Verify no active or incomplete run uses the build slot. '
        'Independently check all five archive gates.',
        'For ACCEPT supply storage_review with exactly the campaign_id, candidate_id, build_id, archive_sha256 '
        f'and ledger_sha256 from the dry run, plus independent boolean observations for {", ".join(storage.REVIEW)}.',
        'Inspect real tool execution receipts, source changes, scientific input/method assumptions, result agreement,',
        'real Manual GUI and reopen/export receipts, regression tests, Results-Only and provenance.',
        'The four evidence files must have passed substantive checks and the scope must be honestly documented.',
        'Perform read-only verification; reject an untested or simulated-only pipeline, misleading status or absent evidence.',
        'Return ACCEPT only for scientifically validated new pipeline; REJECT for repairable gaps; BLOCKED for nonrepairable gaps.',
        'List verified evidence file paths. Do not claim universal scientific validity from one benchmark.',
    ])


def invoke_codex(root: Path, folder: Path, state_path: Path, state: dict, run_dir: Path,
                 step: str, prompt: str, *, codex_bin: str, timeout_seconds: int, lease_fd: int) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    schema = run_dir / f'{step.lower()}-schema.json'
    answer = run_dir / f'{step.lower()}-answer.json'
    atomic_json(schema, cli_schema(step))
    answer.unlink(missing_ok=True)
    exe = shutil.which(codex_bin) if '/' not in codex_bin else str(Path(codex_bin).expanduser().resolve())
    if not exe or not Path(exe).is_file():
        raise RuntimeError('Codex CLI unavailable; install/login on this host before running campaign')
    args = [sys.executable, '-c', CODEX_GUARD, str(os.getpid()), exe, '--ask-for-approval', 'never', 'exec',
            '--sandbox', 'read-only' if step == 'QA' else 'workspace-write', '--output-schema', str(schema),
            '--output-last-message', str(answer), '-']
    with (run_dir / f'{step.lower()}-stdout.log').open('w', encoding='utf-8') as log, \
         (run_dir / f'{step.lower()}-stderr.log').open('w', encoding='utf-8') as err:
        # Charge the call before launching so a crash cannot undercount an invocation.
        state['calls_today'] += 1
        state['calls_total'] += 1
        save_state(state_path, state)
        proc = subprocess.Popen(args, cwd=root, stdin=subprocess.PIPE, stdout=log,
                                stderr=err, text=True, start_new_session=True, pass_fds=(lease_fd,))
        if proc.stdin is not None:
            proc.stdin.write(prompt)
            proc.stdin.close()
        started = time.monotonic()
        while proc.poll() is None:
            if stopped(folder) == 'immediate' or time.monotonic() - started > timeout_seconds:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                reason = 'Emergency STOP' if stopped(folder) == 'immediate' else 'Per-call timeout'
                raise RuntimeError(f'{step} interrupted: {reason}; checkpoint preserved for recovery')
            time.sleep(.05)
        if proc.returncode != 0:
            raise RuntimeError(f'{step}: Codex CLI returned {proc.returncode}; inspect {run_dir}')
    result = load_json(answer)
    if result.get('step') != step:
        raise ValueError(f'{step}: structured answer step mismatch')
    allowed = {
        'RESEARCH': {'READY', 'NO_CANDIDATES', 'BLOCKED'},
        'BUILD': {'READY_FOR_QA', 'DEFER', 'BLOCKED'},
        'QA': {'ACCEPT', 'REJECT', 'BLOCKED'},
    }[step]
    if result.get('status') not in allowed:
        raise ValueError(f'{step}: unknown result status')
    return result


def merge_backlog(root: Path, state: dict, report: dict) -> int:
    if report['status'] != 'READY':
        return 0
    path = check_within(root, report.get('backlog_path', ''))
    data = load_json(path)
    candidates = data.get('candidates', [])
    if not isinstance(candidates, list) or len(candidates) > 32:
        raise ValueError('Backlog research tranche must have 0..32 candidates')
    known = {x['id'] for x in state['candidates']}
    accepted = []
    for item in candidates:
        if not isinstance(item, dict):
            raise ValueError('Candidate is not an object')
        name = item.get('id')
        title = item.get('title')
        if not isinstance(name, str) or not CANDIDATE_RE.fullmatch(name) or not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise ValueError('Candidate missing safe id/title')
        prio = item.get('priority', 5)
        if isinstance(prio, bool) or not isinstance(prio, int) or not 1 <= prio <= 10:
            raise ValueError('Invalid candidate priority')
        if name in known or any(x['id'] == name for x in accepted):
            continue
        accepted.append({'id': name, 'title': title.strip(), 'priority': prio,
                         'domain': str(item.get('domain', ''))[:160],
                         'evidence_note': str(item.get('evidence_note', ''))[:600],
                         'status': 'QUEUED', 'attempts': 0, 'last_error': '', 'evidence': {}})
    state['candidates'].extend(accepted)
    return len(accepted)


def find_candidate(state: dict) -> dict | None:
    for x in state['candidates']:
        if x.get('status') == 'IN_PROGRESS':
            return x
    ready = sorted([x for x in state['candidates'] if x.get('status') == 'QUEUED'],
                   key=lambda x: (x.get('priority', 5), x['id']))
    return ready[0] if ready else None


def validate_evidence(root: Path, build: dict) -> dict:
    evidence = build.get('evidence')
    if not isinstance(evidence, dict):
        raise ValueError('Build evidence must be an object')
    return {k: str(check_within(root, evidence.get(k, ''))) for k in REQUIRED_EVIDENCE}


def save_milestone(folder: Path, state: dict) -> Path:
    """Write a compact Owner-readable checkpoint without opening model context."""
    dest = folder / 'milestones' / f'cycle-{state["cycle"]:03d}-total-{len(state["completed_ids"]):04d}.json'
    recent = [x for x in state['candidates'] if x.get('status') == 'VALIDATED'][-20:]
    atomic_json(dest, {'cycle': state['cycle'], 'as_of': now(),
                       'validated_total': len(state['completed_ids']),
                       'validated_this_cycle': state['completed_this_cycle'],
                       'pipelines': [{'id': x['id'], 'title': x['title'],
                                      'evidence': x.get('evidence', {}),
                                      'qa_summary': x.get('qa_summary', ''),
                                      'storage_receipt': x.get('storage_receipt')} for x in recent],
                       'calls_total': state['calls_total'],
                       'available_gb': state.get('available_gb'),
                       'scope_note': 'QA-assessed reports; inspect scientific evidence before broad validation claims.'})
    return dest


def status_view(state: dict, folder: Path) -> dict:
    return {'status': state['status'], 'mode': state['mode'], 'cycle': state['cycle'],
            'validated_total': len(state['completed_ids']),
            'validated_this_cycle': state['completed_this_cycle'],
            'queued': sum(x['status'] == 'QUEUED' for x in state['candidates']),
            'deferred': sum(x['status'] == 'DEFERRED' for x in state['candidates']),
            'active': state.get('active'), 'calls_total': state['calls_total'],
            'last_error': state.get('last_error', ''), 'stop_requested': stopped(folder),
            'campaign_dir': str(folder)}


def command_init(args) -> int:
    root, folder, path = state_paths(args.project)
    if path.exists():
        raise FileExistsError(f'Campaign already initialized: {path}. Use status/run/resume, never reset.')
    if args.mode not in ('continuous', 'batch20'):
        raise ValueError('Unknown mode')
    if (not all(math.isfinite(value) and value >= 1 for value in (args.disk_floor_gb, args.scratch_budget_gb))
            or args.daily_call_limit < 1 or args.timeout_minutes < 1):
        raise ValueError('Resource budgets must be positive')
    state = {'schema_version': 1, 'edrp_required': True, 'campaign_id': 'campaign-' + uuid.uuid4().hex[:12],
             'project': str(root), 'mode': args.mode, 'status': 'INITIALIZED',
             'created_at': now(), 'updated_at': now(), 'cycle': 1,
             'pause_every': 20, 'completed_this_cycle': 0, 'completed_ids': [],
             'candidates': [], 'research_seeded': False, 'research_rounds': 0,
             'active': None, 'disk_floor_gb': args.disk_floor_gb,
             'peak_scratch_budget_gb': args.scratch_budget_gb,
             'max_calls_per_day': args.daily_call_limit,
             'call_day': today(), 'calls_today': 0, 'calls_total': 0,
             'timeout_seconds': args.timeout_minutes * 60,
             'max_build_attempts': 2, 'full_regression_every': 5,
             'available_gb': None, 'last_error': ''}
    folder.mkdir(parents=True, exist_ok=True)
    save_state(path, state)
    append_event(folder, 'INITIALIZED', mode=args.mode, campaign_id=state['campaign_id'])
    print(json.dumps(status_view(state, folder), indent=2))
    return 0


def command_stop(args) -> int:
    _, folder, path, state = load_state(args.project)
    atomic_json(folder / 'stop.json', {'mode': 'immediate' if args.immediate else 'graceful', 'requested_at': now()})
    append_event(folder, 'STOP_REQUESTED', immediate=args.immediate)
    print('STOP_REQUESTED: ' + ('immediate active process cancellation' if args.immediate else 'after the current Codex step finishes'))
    return 0


def command_resume(args) -> int:
    _, folder, _, _ = load_state(args.project)
    with worker_lease(folder):
        _, _, path, state = load_state(args.project)
        clear_stale_lock(folder)
        if state['status'] == 'PAUSED_AT_20':
            state['cycle'] += 1
            state['completed_this_cycle'] = 0
        (folder / 'stop.json').unlink(missing_ok=True)
        state['status'] = 'READY'
        state['last_error'] = ''
        if args.reset_daily_budget:
            state['calls_today'] = 0
            state['call_day'] = today()
        save_state(path, state)
        append_event(folder, 'RESUMED', cycle=state['cycle'])
        print(json.dumps(status_view(state, folder), indent=2))
        return 0


def command_status(args) -> int:
    _, folder, _, state = load_state(args.project)
    print(json.dumps(status_view(state, folder), indent=2))
    return 0


def pause_storage(folder, path, state, reason, status=STORAGE_PAUSE):
    state['status'] = status
    state['last_error'] = str(reason)[:1000]
    save_state(path, state)
    append_event(folder, status, candidate=state['active'], reason=state['last_error'])


STORAGE_ERRORS = (OSError, ValueError, TypeError, KeyError, storage.StoragePending)


def run_loop(root: Path, folder: Path, path: Path, state: dict, args, lease_fd: int) -> int:
    if state['status'] in PAUSED_STATES:
        raise RuntimeError(f'Status {state["status"]}; inspect and issue resume before run')
    if stopped(folder):
        raise RuntimeError('Stop marker present; use resume after inspecting the checkpoint')
    successes_in_this_command = 0
    state['status'] = 'RUNNING'
    save_state(path, state)
    while True:
        if stopped(folder):
            state['status'] = 'STOPPED'
            save_state(path, state)
            append_event(folder, 'STOPPED', mode=stopped(folder))
            break
        if state['mode'] == 'batch20' and state['completed_this_cycle'] >= state['pause_every']:
            state['status'] = 'PAUSED_AT_20'
            save_state(path, state)
            append_event(folder, 'PAUSED_AT_20', count=state['completed_this_cycle'])
            break
        if args.max_completions and successes_in_this_command >= args.max_completions:
            state['status'] = 'READY'
            save_state(path, state)
            break
        candidate = find_candidate(state)
        # Storage finalization starts no model and may itself release disk space.
        if (not candidate or candidate.get('phase') != 'STORAGE') and not check_budget(root, folder, path, state):
            break
        if candidate is None:
            run_dir = folder / 'runs' / f'{state["calls_total"]+1:05d}-research'
            prompt = research_prompt(root, folder, run_dir, state)
            report = invoke_codex(root, folder, path, state, run_dir, 'RESEARCH', prompt,
                                  codex_bin=args.codex_bin, timeout_seconds=state['timeout_seconds'], lease_fd=lease_fd)
            new = merge_backlog(root, state, report)
            state['research_seeded'] = True
            state['research_rounds'] += 1
            save_state(path, state)
            append_event(folder, 'RESEARCH_COMPLETE', added=new, status=report['status'])
            if new == 0:
                state['status'] = 'PAUSED_NO_CANDIDATES'
                state['last_error'] = 'No new credible candidates in targeted research; cannot continue scientifically.'
                save_state(path, state)
                break
            continue
        if candidate['status'] != 'IN_PROGRESS':
            candidate['status'] = 'IN_PROGRESS'
            candidate['phase'] = 'BUILD'
            state['active'] = candidate['id']
            save_state(path, state)
        try:
            slot = storage.prepare(folder, state, candidate['id'])
        except STORAGE_ERRORS as exc:
            pause_storage(folder, path, state, exc)
            break
        run_dir = folder / 'runs' / f'{state["calls_total"]+1:05d}-{candidate["id"]}'
        if candidate.get('phase') == 'BUILD':
            if state.get('edrp_required') and candidate.get('edrp_findings'):
                from edrp import checked_file, from_file, reference as evidence_reference
                try:
                    journal = from_file(root, checked_file(root, (slot / 'edrp-journal.json').relative_to(root).as_posix()))
                    for key in candidate['edrp_findings']:
                        finding = journal.findings[key]
                        recorded = candidate.get('edrp_review_details', {}).get(key)
                        if recorded and any(finding['finding'].get(name) != recorded[name] for name in
                                            ('wording','component','required_action','acceptance')):
                            raise ValueError('The assignment changed the reviewer wording, scope or acceptance: ' + key)
                        if (finding['status'] not in {'ASSIGNED', 'REVISION_SUBMITTED', 'EVIDENCE_SUBMITTED',
                                                      'REBUTTAL_SUBMITTED'} or
                                finding['finding']['reviewed']['sha256'] != candidate['edrp_reviewed_sha256'] or
                                finding['finding']['source']['sha256'] != evidence_reference(
                                    root, candidate['edrp_review_source'])['sha256']):
                            raise ValueError('Register and assign the current QA finding before rebuilding: ' + key)
                    candidate['edrp_assignments'] = [journal.findings[key]['assignment']
                                                     for key in candidate['edrp_findings']]
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    pause_storage(folder, path, state, str(exc), REFERENCE_PAUSE)
                    break
            report = invoke_codex(root, folder, path, state, run_dir, 'BUILD',
                                  build_prompt(root, folder, run_dir, state, candidate, slot),
                                  codex_bin=args.codex_bin, timeout_seconds=state['timeout_seconds'], lease_fd=lease_fd)
            if report.get('candidate_id') != candidate['id']:
                raise ValueError('Build returned wrong candidate ID')
            if report['status'] != 'READY_FOR_QA':
                if (slot / 'scratch').is_dir() and any((slot / 'scratch').iterdir()):
                    pause_storage(folder, path, state, 'Incomplete build has retained scratch; review before advancement')
                    break
                candidate['status'] = 'DEFERRED'
                candidate['last_error'] = report.get('summary', '')[:800]
                state['active'] = None
                save_state(path, state)
                append_event(folder, 'CANDIDATE_DEFERRED', id=candidate['id'])
                continue
            try:
                candidate['evidence'] = validate_evidence(root, report)
            except (OSError, ValueError) as exc:
                pause_storage(folder, path, state, exc)
                break
            candidate['phase'] = 'QA'
            candidate.pop('edrp_qa_cache', None)
            candidate['build_report'] = report
            save_state(path, state)
            if stopped(folder):
                # Preserve QA phase and defer independent QA until restart.
                state['status'] = 'STOPPED'
                save_state(path, state)
                append_event(folder, 'STOPPED', mode=stopped(folder), after_phase='BUILD')
                break
        if candidate.get('phase') == 'QA':
            if state.get('edrp_required') and candidate.get('edrp_findings'):
                from edrp import require_progress
                try:
                    manifest = reference.validate(root, candidate['evidence']['archive'])
                    require_progress(root, (slot / 'edrp-journal.json').relative_to(root),
                                     candidate['edrp_findings'], before_sha=candidate['edrp_reviewed_sha256'],
                                     after_sha=manifest['reference_sha256'])
                except (OSError, ValueError, KeyError, TypeError, storage.StoragePending) as exc:
                    pause_storage(folder, path, state, str(exc), REFERENCE_PAUSE)
                    break
            if not check_budget(root, folder, path, state):
                break
            if stopped(folder):
                state['status'] = 'STOPPED'
                save_state(path, state)
                append_event(folder, 'STOPPED', mode=stopped(folder), before_phase='QA')
                break
            try:
                preview = storage.plan(root, slot, candidate['evidence']['archive'])
                atomic_json(slot / 'dry-run.json', preview)
            except STORAGE_ERRORS as exc:
                pause_storage(folder, path, state, exc)
                break
            try:
                verified_reference = reference.validate(root, candidate['evidence']['archive'])
            except STORAGE_ERRORS as exc:
                pause_storage(folder, path, state, exc, REFERENCE_PAUSE)
                break
            cached = candidate.get('edrp_qa_cache')
            qa_binding = [verified_reference['reference_sha256'], preview['archive_sha256'], preview['ledger_sha256']]
            if cached and cached['binding'] == qa_binding:
                from edrp import verify_ref
                verify_ref(root, cached['receipt'])
                qa = json.loads((root / cached['receipt']['path']).read_bytes())
            else:
                qa = invoke_codex(root, folder, path, state, run_dir, 'QA',
                                  qa_prompt(root, folder, run_dir, candidate, candidate['build_report'], preview,
                                            verified_reference),
                                  codex_bin=args.codex_bin, timeout_seconds=state['timeout_seconds'], lease_fd=lease_fd)
                if state.get('edrp_required'):
                    from edrp import reference as evidence_reference
                    receipt = run_dir / 'edrp-qa.json'
                    atomic_json(receipt, qa)
                    candidate['edrp_qa_cache'] = {'binding': qa_binding, 'receipt': evidence_reference(
                        root, receipt.relative_to(root).as_posix())}
                    save_state(path, state)
            if qa.get('candidate_id') != candidate['id']:
                raise ValueError('QA returned wrong candidate ID')
            conflicting_findings = bool(state.get('edrp_required') and qa.get('findings'))
            if qa['status'] == 'ACCEPT' and not conflicting_findings:
                verified = qa.get('verified_evidence', [])
                if not isinstance(verified, list) or len(verified) < len(REQUIRED_EVIDENCE):
                    raise ValueError('QA must explicitly verify four evidence types')
                verified_files = {str(check_within(root, x)) for x in verified}
                if not set(candidate['evidence'].values()).issubset(verified_files):
                    raise ValueError('QA did not explicitly verify every required build receipt')
                review = qa.get('storage_review')
                if not isinstance(review, dict) or not all(
                        review.get(k) == preview[k] for k in (*storage.CONTEXT, 'archive_sha256', 'ledger_sha256')
                ) or not all(review.get(k) is True for k in storage.REVIEW):
                    pause_storage(folder, path, state, 'Independent raw-absent viewer/report/export review is incomplete')
                    break
                try:
                    reference.require_review(qa.get('reference_review'), verified_reference)
                except storage.StoragePending as exc:
                    pause_storage(folder, path, state, exc, REFERENCE_PAUSE)
                    break
                if state.get('edrp_required'):
                    from edrp import require_gate
                    try:
                        require_gate(root, (slot / 'edrp-journal.json').relative_to(root), 'QA',
                                     verified_reference['reference_sha256'],
                                     finding_ids=candidate.get('edrp_finding_history', []))
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        pause_storage(folder, path, state, str(exc), REFERENCE_PAUSE)
                        break
                candidate['reference_qa'] = qa['reference_review']
                candidate['storage_qa'] = review
                candidate['storage_plan'] = preview
                candidate['qa_summary'] = qa.get('summary', '')[:1200]
                candidate['phase'] = 'STORAGE'
                save_state(path, state)
            else:
                candidate['attempts'] += 1
                candidate['last_error'] = qa.get('summary', '')[:800]
                if state.get('edrp_required'):
                    from edrp import fingerprint
                    report_path = run_dir / ('edrp-qa-' + fingerprint(qa)[:16] + '.json')
                    if not report_path.exists():
                        atomic_json(report_path, qa)
                    details = qa.get('findings') or [{'wording': qa.get('summary', ''),
                                                     'component': 'QA', 'required_action': 'Clarify the QA defect',
                                                     'acceptance': 'Independent candidate-specific verification'}]
                    candidate['edrp_findings'] = ['qa-' + fingerprint([qa, index])[:16]
                                                 for index in range(len(details))]
                    candidate['edrp_review_details'] = dict(zip(candidate['edrp_findings'], details, strict=True))
                    candidate['edrp_finding_history'] = sorted(set(candidate.get('edrp_finding_history', [])) |
                                                                set(candidate['edrp_findings']))
                    candidate['edrp_reviewed_sha256'] = verified_reference['reference_sha256']
                    candidate['edrp_review_source'] = str(report_path.relative_to(root))
                    if (qa['status'] == 'REJECT' or conflicting_findings) and candidate['attempts'] < state['max_build_attempts']:
                        candidate['phase'] = 'BUILD'
                    reason = ('QA ACCEPT conflicts with open findings. ' if conflicting_findings else '')
                    pause_storage(folder, path, state, reason + 'Register and assign the QA finding before the next build.',
                                  REFERENCE_PAUSE)
                    break
                if qa['status'] == 'REJECT' and candidate['attempts'] < state['max_build_attempts']:
                    candidate['phase'] = 'BUILD'
                else:
                    pause_storage(folder, path, state, 'Independent QA requires remediation before advancement: '
                                  + candidate['last_error'], REFERENCE_PAUSE)
                    break
                save_state(path, state)
        if candidate.get('phase') == 'STORAGE':
            if stopped(folder):
                state['status'] = 'STOPPED'
                save_state(path, state)
                append_event(folder, 'STOPPED', mode=stopped(folder), before_phase='STORAGE')
                break
            # A v0.5.2 checkpoint with no cleanup transaction can obtain the additional review.
            if ('reference_qa' not in candidate and not (slot / 'transaction.json').exists()
                    and not (slot / 'storage-acceptance.json').exists()):
                candidate['phase'] = 'QA'
                pause_storage(folder, path, state, 'Resume for the additional independent reference review', REFERENCE_PAUSE)
                break
            try:
                verified_reference = reference.validate(root, candidate['evidence']['archive'])
                reference.require_review(candidate.get('reference_qa'), verified_reference)
                if state.get('edrp_required'):
                    from edrp import require_gate
                    require_gate(root, (slot / 'edrp-journal.json').relative_to(root), 'QA',
                                 verified_reference['reference_sha256'],
                                 finding_ids=candidate.get('edrp_finding_history', []))
            except STORAGE_ERRORS as exc:
                pause_storage(folder, path, state, exc, REFERENCE_PAUSE)
                break
            try:
                storage.accept(root, slot, candidate['evidence']['archive'], candidate['storage_qa'],
                               candidate['storage_plan'])
            except STORAGE_ERRORS as exc:
                pause_storage(folder, path, state, exc)
                break
            storage_receipt = slot / 'storage-acceptance.json'
            ref_receipt = slot / 'reference-acceptance.json'
            try:
                atomic_json(ref_receipt, {**verified_reference, 'status': 'ACCEPTED',
                                         'review': candidate['reference_qa'], 'storage_receipt': str(storage_receipt),
                                         'storage_sha256': storage.digest(storage_receipt)})
            except OSError as exc:
                pause_storage(folder, path, state, exc, REFERENCE_PAUSE)
                break
            if candidate['id'] not in state['completed_ids']:
                state['completed_ids'].append(candidate['id'])
                state['completed_this_cycle'] += 1
                successes_in_this_command += 1
            candidate['storage_receipt'] = str(storage_receipt)
            candidate['reference_receipt'] = str(ref_receipt)
            candidate['status'] = 'VALIDATED'
            candidate['phase'] = 'DONE'
            state['active'] = None
            save_state(path, state)
            append_event(folder, 'PIPELINE_VALIDATED', id=candidate['id'],
                         total=len(state['completed_ids']), cycle=state['cycle'])
            if len(state['completed_ids']) % 20 == 0:
                milestone = save_milestone(folder, state)
                append_event(folder, 'MILESTONE_20', total=len(state['completed_ids']), report=str(milestone))
    print(json.dumps(status_view(state, folder), indent=2))
    return 0


def command_run(args) -> int:
    root, folder, path, state = load_state(args.project)
    if state['status'] in PAUSED_STATES or stopped(folder):
        raise RuntimeError(f'Campaign is paused/stopped ({state["status"]}); use resume before running')
    if args.detach:
        if (folder / 'worker.lock').exists():
            raise RuntimeError('Campaign worker.lock exists; cannot start second worker')
        # This starts a real local worker process; it is not a hosted ChatGPT task.
        log = (folder / 'supervisor.log').open('a', encoding='utf-8')
        argv = [sys.executable, str(Path(__file__).resolve()), '--project', str(root),
                'run', '--codex-bin', args.codex_bin]
        if args.max_completions:
            argv.extend(['--max-completions', str(args.max_completions)])
        proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=log, start_new_session=True)
        log.close()
        print(f'DETACHED_LOCAL_WORKER_PID={proc.pid} log={folder / "supervisor.log"}')
        return 0
    with worker_lease(folder) as lease_fd:
        root, folder, path, state = load_state(args.project)
        lock_path = lock(folder)
        try:
            return run_loop(root, folder, path, state, args, lease_fd)
        except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
            try:
                latest = load_json(path)
                latest['status'] = 'STOPPED' if stopped(folder) else 'PAUSED_ERROR'
                latest['last_error'] = str(exc)[:1000]
                save_state(path, latest)
                append_event(folder, 'PAUSED_ERROR', reason=str(exc)[:500])
            except Exception:
                pass
            raise
        finally:
            lock_path.unlink(missing_ok=True)


def cli(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, help='Existing science application repository/workspace')
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='Create non-destructive campaign state; does not run Codex')
    init.add_argument('--mode', choices=['batch20', 'continuous'], default='batch20',
                      help='batch20 pauses after 20 newly validated pipelines; continuous awaits STOP')
    init.add_argument('--disk-floor-gb', type=float, default=30)
    init.add_argument('--scratch-budget-gb', type=float, default=12)
    init.add_argument('--daily-call-limit', type=int, default=80)
    init.add_argument('--timeout-minutes', type=int, default=240)
    run = commands.add_parser('run', help='Run local Codex worker until STOP, safety pause or 20 validated')
    run.add_argument('--codex-bin', default='codex')
    run.add_argument('--detach', action='store_true', help='Spawn detached LOCAL process; needs host to stay on')
    run.add_argument('--max-completions', type=int, default=0, help='Optional testing/one-off completion cap')
    stop = commands.add_parser('stop', help='Set STOP marker watched by the running worker')
    stop.add_argument('--immediate', action='store_true', help='Interrupt current Codex process; may leave partial work')
    resume = commands.add_parser('resume', help='Clear STOP and reset 20-pipeline cycle if needed (does not run)')
    resume.add_argument('--reset-daily-budget', action='store_true', help='Explicitly reset daily call count')
    commands.add_parser('status', help='Show checkpoint state')
    a = parser.parse_args(argv)
    try:
        return {'init': command_init, 'run': command_run, 'stop': command_stop,
                'resume': command_resume, 'status': command_status}[a.command](a)
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(2, f'CAMPAIGN_BLOCKED: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(cli())
