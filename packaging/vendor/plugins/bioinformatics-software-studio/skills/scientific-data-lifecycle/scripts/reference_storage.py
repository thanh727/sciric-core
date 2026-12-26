"""Reference Results-Only gate and ledger-scoped cleanup."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import NamedTemporaryFile
import uuid

from validate_archive import GATES, ROLES

KEY = re.compile(r'[a-z][a-z0-9-]{1,62}')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,159}')
SHA = re.compile(r'[0-9a-f]{64}')
REVIEW = ('raw_unavailable', 'archive_reopened', 'viewer_reopened', 'report_reopened',
          'export_verified', 'provenance_verified', 'no_remaining_input_references', 'no_active_or_incomplete_runs')
CONTEXT = ('campaign_id', 'candidate_id', 'build_id')
ORIGINS = {'downloaded_benchmark', 'generated_build_copy', 'generated_intermediate', 'generated_index'}


class StoragePending(RuntimeError):
    """The current candidate must remain active until storage evidence passes."""


def now():
    return datetime.now(timezone.utc).isoformat()


def require(condition, reason):
    if not condition:
        raise StoragePending(reason)


def read(path):
    require(not path.is_symlink() and path.is_file() and path.resolve() == path, f'Unsafe or missing receipt: {path}')
    with path.open(encoding='utf-8') as stream:
        data = json.load(stream)
    require(isinstance(data, dict), f'Receipt is not an object: {path}')
    return data


def save(path, value):
    require(path.parent.resolve() == path.parent and not path.is_symlink(), f'Unsafe receipt destination: {path}')
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.storage-', delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def file_within(root, name):
    require(isinstance(name, str) and name and not Path(name).is_absolute() and '..' not in Path(name).parts,
            f'Expected relative retained path: {name}')
    path = root / name
    require(path.is_file() and path.resolve() == path and path.is_relative_to(root),
            f'Missing or unsafe retained file: {path}')
    require(path.stat().st_size > 0, f'Empty retained file: {path}')
    return path


def workspace_file(root, value):
    require(isinstance(value, str) and value, 'Missing archive manifest path')
    path = root / Path(value)
    require(path.is_relative_to(root), 'Archive manifest must be inside the project')
    return file_within(root, str(path.relative_to(root)))


def snapshot(path, fd=None):
    """Hash a single-link regular file and reject identity or content changes."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as file:
        st = os.fstat(file.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid(),
                f'Shared, foreign-owned or nonregular artifact: {path}')
        hashed = file_digest(file, 'sha256').hexdigest()
        end = os.fstat(file.fileno())
        require((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink) ==
                (end.st_dev, end.st_ino, end.st_size, end.st_mtime_ns, end.st_ctime_ns, end.st_nlink),
                f'Artifact changed while checking: {path}')
    return {'device': st.st_dev, 'inode': st.st_ino, 'uid': st.st_uid, 'bytes': st.st_size,
            'allocated_bytes_estimate': st.st_blocks * 512, 'sha256': hashed}


def prepare(folder, state, candidate_id):
    require(KEY.fullmatch(candidate_id) is not None, 'Invalid storage candidate ID')
    base = folder / 'reference-storage'
    base.mkdir(mode=0o700, exist_ok=True)
    require(base.resolve() == base and base.is_dir(), 'Unsafe reference storage root')
    slot = base / candidate_id
    if not slot.exists() and not slot.is_symlink():
        slot.mkdir(mode=0o700)
    require(slot.resolve() == slot, 'Unsafe reference storage slot')
    with lock(slot):
        ledger = slot / 'ledger.json'
        if not ledger.exists() and not ledger.is_symlink():
            require(not set(os.listdir(slot)) - {'lease'}, 'Uninitialized storage slot has contents')
            (slot / 'scratch').mkdir(mode=0o700)
            (slot / 'quarantine').mkdir(mode=0o700)
            save(ledger, {'schema_version': 1, 'campaign_id': state['campaign_id'], 'candidate_id': candidate_id,
                          'build_id': uuid.uuid4().hex, 'creation_context': 'reference_build', 'created_at': now(),
                          'scratch_root': str(slot / 'scratch'),
                          'scratch_device': (slot / 'scratch').stat().st_dev,
                          'scratch_inode': (slot / 'scratch').stat().st_ino, 'artifacts': {}})
        record = read(ledger)
        require(record['campaign_id'] == state['campaign_id'] and record['candidate_id'] == candidate_id,
                'Storage ledger does not match campaign candidate')
    return slot


@contextmanager
def lock(slot):
    require(slot.is_dir() and slot.resolve() == slot, f'Unsafe storage slot: {slot}')
    fd = os.open(slot / 'lease', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid(), 'Unsafe storage lease')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def directory(path):
    require(path.resolve() == path, f'Unsafe directory: {path}')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        require(st.st_uid == os.getuid() and not st.st_mode & 0o077, f'Nonprivate managed directory: {path}')
        yield fd
    finally:
        os.close(fd)


def context(record):
    return {key: record[key] for key in CONTEXT}


def scratch_identity(ledger, slot, fd):
    st = os.fstat(fd)
    require(ledger.get('scratch_root') == str(slot / 'scratch') and
            (st.st_dev, st.st_ino) == (ledger.get('scratch_device'), ledger.get('scratch_inode')),
            'Scratch root identity changed')


def allocate(slot, name, origin, source):
    require(NAME.fullmatch(name) is not None and origin in ORIGINS and source.strip(),
            'Expected safe artifact name, origin and source or derivation')
    with lock(slot), directory(slot / 'scratch') as fd:
        ledger = read(slot / 'ledger.json')
        scratch_identity(ledger, slot, fd)
        require(not (slot / 'transaction.json').exists(), 'Cleanup has started')
        require(name not in ledger['artifacts'] and name not in os.listdir(fd), 'Artifact already allocated')
        record = {'artifact_id': uuid.uuid4().hex, 'owner': 'campaign', 'retention': 'disposable',
                  'origin': origin, 'source': source, 'created_at': now(), 'state': 'allocating', 'references': []}
        ledger['artifacts'][name] = record
        save(slot / 'ledger.json', ledger)
        new = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            st = os.fstat(new)
            record.update(state='allocated', device=st.st_dev, inode=st.st_ino, uid=st.st_uid)
            save(slot / 'ledger.json', ledger)
        finally:
            os.close(new)
    return slot / 'scratch' / name


def allowed_record(name, entry):
    require(NAME.fullmatch(name) is not None and entry.get('owner') == 'campaign' and
            entry.get('retention') == 'disposable' and entry.get('origin') in ORIGINS and
            entry.get('references') == [] and entry.get('artifact_id') and entry.get('source') and
            entry.get('created_at'), f'Unproven or shared artifact: {name}')


def seal(slot, name):
    with lock(slot), directory(slot / 'scratch') as fd:
        ledger = read(slot / 'ledger.json')
        scratch_identity(ledger, slot, fd)
        require(not (slot / 'transaction.json').exists(), 'Cleanup has started')
        entry = ledger['artifacts'].get(name, {})
        allowed_record(name, entry)
        require(entry.get('state') in ('allocated', 'sealed'), f'No complete allocation: {name}')
        current = snapshot(name, fd)
        require(all(entry.get(key) == current[key] for key in ('device', 'inode', 'uid')),
                f'Allocation identity changed: {name}')
        if entry['state'] == 'sealed':
            require(all(entry.get(key) == value for key, value in current.items()), f'Sealed artifact changed: {name}')
        else:
            entry.update(**current, state='sealed')
            save(slot / 'ledger.json', ledger)
    return current


def archive_evidence(project, slot, ledger, manifest_name):
    manifest = workspace_file(project, manifest_name)
    archive = read(manifest)
    require(archive.get('schema_version') == 2 and archive.get('state') == 'RESULTS_ONLY' and
            all(archive.get(key) == value for key, value in context(ledger).items()),
            'Archive is missing, incomplete or for another build')
    require(all(isinstance(archive.get(k), str) and archive[k].strip() for k in ('study_id', 'run_id')),
            'Archive study and run identity missing')
    gates = archive.get('gates', {})
    require(isinstance(gates, dict) and all(gates.get(key) is True for key in GATES),
            'Archive evidence gates are incomplete')
    root = manifest.parent
    require(root != project and not (root == slot or root.is_relative_to(slot) or slot.is_relative_to(root)),
            'Archive and build storage must be disjoint')
    retained = {}
    roles = set()
    entries = archive.get('retained')
    require(isinstance(entries, list), 'Retained file inventory is missing')
    for entry in entries:
        require(isinstance(entry, dict), 'Invalid retained file entry')
        path = file_within(root, entry['path'])
        role = entry['role']
        require(role in ROLES and path not in retained and digest(path) == entry['sha256'],
                f'Retained artifact missing role, duplicated or changed: {path}')
        roles.add(role)
        retained[path] = entry['sha256']
    require({'metadata', 'result', 'provenance', 'report', 'viewer', 'export'} <= roles,
            'Archive must retain metadata, results, provenance, report, viewer and export')
    require(manifest not in retained, 'Manifest cannot retain itself')
    deps = archive.get('viewer_dependencies')
    require(isinstance(deps, list) and deps and all(file_within(root, item) in retained for item in deps),
            'Viewer dependencies are missing')
    inputs = archive.get('inputs')
    require(isinstance(inputs, list) and inputs, 'Input provenance is missing')
    for entry in inputs:
        require(isinstance(entry, dict) and all(isinstance(entry.get(k), str) and entry[k].strip() for k in ('accession','source_url','license','sha256'))
                and entry['source_url'].startswith(('https://', 'http://')) and SHA.fullmatch(entry['sha256'])
                and type(entry.get('bytes')) is int and entry['bytes'] > 0,
                'Input provenance must preserve accession, URL, license, size and checksum')
    provenance = archive.get('provenance', {})
    require(isinstance(provenance, dict) and isinstance(provenance.get('parameters'), dict)
            and all(isinstance(provenance.get(key), str) and provenance[key].strip()
                    for key in ('workflow', 'reproduction')), 'Workflow reproduction provenance is incomplete')
    tools = provenance.get('tools')
    require(isinstance(tools, list) and tools and all(isinstance(tool, dict) and
            all(isinstance(tool.get(key), str) and tool[key].strip() for key in ('name', 'version'))
            for tool in tools), 'Tool names and pinned versions are missing')
    return manifest, retained


def scan(ledger, scratch, quarantine, phase, retained=()):
    source = set(os.listdir(scratch))
    moved = set(os.listdir(quarantine))
    entries = ledger['artifacts']
    require(not (source & moved or (source | moved) - entries.keys()),
            'Untracked, duplicated or unknown files in build storage')
    require(phase != 'planning' or not moved, 'Interrupted cleanup must recover its recorded transaction')
    for name, entry in entries.items():
        allowed_record(name, entry)
        require(entry.get('state') == 'sealed', f'Unsealed artifact: {name}')
        require(entry.get('sha256') not in retained, f'Artifact is also retained by the archive: {name}')
        if name in source or name in moved:
            current = snapshot(name, scratch if name in source else quarantine)
            require(all(entry.get(key) == value for key, value in current.items()),
                    f'Sealed artifact identity or content changed: {name}')
        else:
            require(phase == 'finalizing', f'Artifact disappeared without cleanup receipt: {name}')
    return source, moved


def plan(project, slot, manifest_name):
    with lock(slot), directory(slot / 'scratch') as scratch, directory(slot / 'quarantine') as quarantine:
        ledger = read(slot / 'ledger.json')
        scratch_identity(ledger, slot, scratch)
        manifest, retained = archive_evidence(project, slot, ledger, manifest_name)
        scan(ledger, scratch, quarantine, 'planning', retained.values())
        return {**context(ledger), 'status': 'DRY_RUN', 'archive': str(manifest),
                'archive_sha256': digest(manifest), 'ledger_sha256': digest(slot / 'ledger.json'),
                'files': sorted(ledger['artifacts']),
                'artifacts': [{**entry, 'path': str(slot / 'scratch' / name)}
                              for name, entry in sorted(ledger['artifacts'].items())],
                'available_bytes': shutil.disk_usage(slot).free,
                'logical_bytes': sum(item['bytes'] for item in ledger['artifacts'].values())}


def accept(project, slot, manifest_name, review, expected):
    """Called by the supervisor under its exclusive worker lease after independent QA."""
    with lock(slot), directory(slot / 'scratch') as scratch, directory(slot / 'quarantine') as quarantine:
        ledger_path = slot / 'ledger.json'
        ledger = read(ledger_path)
        scratch_identity(ledger, slot, scratch)
        manifest, retained = archive_evidence(project, slot, ledger, manifest_name)
        identity = {**context(ledger), 'archive_sha256': digest(manifest), 'ledger_sha256': digest(ledger_path)}
        require(all(expected.get(key) == value and review.get(key) == value for key, value in identity.items()),
                'Independent QA refers to another archive or ledger')
        require(all(review.get(key) is True for key in REVIEW), 'Independent raw-absent viewer/report/export review failed')
        receipt_path = slot / 'storage-acceptance.json'
        transaction = slot / 'transaction.json'
        if receipt_path.exists():
            receipt = read(receipt_path)
            require(all(receipt.get(key) == value for key, value in identity.items()) and
                    receipt.get('status') == 'ACCEPTED' and not os.listdir(scratch) and not os.listdir(quarantine),
                    'Previous acceptance conflicts with current storage')
            return receipt
        if transaction.exists():
            record = read(transaction)
            require(all(record.get(key) == value for key, value in identity.items()) and
                    record['phase'] in ('quarantine', 'finalizing'), 'Unsafe cleanup transaction')
        else:
            scan(ledger, scratch, quarantine, 'planning', retained.values())
            record = {**identity, 'phase': 'quarantine', 'started_at': now(),
                      'available_before': shutil.disk_usage(slot).free}
            save(transaction, record)
        source, _ = scan(ledger, scratch, quarantine, record['phase'], retained.values())
        for name in sorted(source):
            os.rename(name, name, src_dir_fd=scratch, dst_dir_fd=quarantine)
        _, moved = scan(ledger, scratch, quarantine, record['phase'], retained.values())
        archive_evidence(project, slot, ledger, manifest_name)
        require(digest(manifest) == identity['archive_sha256'], 'Manifest changed during quarantine')
        record['phase'] = 'finalizing'
        save(transaction, record)
        for name in sorted(moved):
            entry = ledger['artifacts'][name]
            require(all(entry.get(key) == value for key, value in snapshot(name, quarantine).items()),
                    f'Quarantined artifact changed: {name}')
            os.unlink(name, dir_fd=quarantine)
        require(not os.listdir(scratch) and not os.listdir(quarantine), 'Owned build storage is not empty')
        archive_evidence(project, slot, ledger, manifest_name)
        require(digest(manifest) == identity['archive_sha256'], 'Manifest changed during finalization')
        receipt = {**identity, 'status': 'ACCEPTED', 'completed_at': now(), 'review': review,
                   'deleted': ledger['artifacts'], 'logical_bytes_deleted': sum(
                       item['bytes'] for item in ledger['artifacts'].values()),
                   'available_before': record['available_before'], 'available_after': shutil.disk_usage(slot).free}
        save(receipt_path, receipt)
        return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slot', type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    add = commands.add_parser('allocate')
    add.add_argument('name')
    add.add_argument('--origin', required=True, choices=sorted(ORIGINS))
    add.add_argument('--source', required=True)
    commands.add_parser('seal').add_argument('name')
    dry = commands.add_parser('plan')
    dry.add_argument('--project', type=Path, required=True)
    dry.add_argument('--manifest', required=True)
    args = parser.parse_args()
    try:
        if args.command == 'allocate':
            print(allocate(args.slot.absolute(), args.name, args.origin, args.source))
        elif args.command == 'seal':
            print(json.dumps(seal(args.slot.absolute(), args.name), indent=2))
        else:
            print(json.dumps(plan(args.project.absolute(), args.slot.absolute(), args.manifest), indent=2))
    except (OSError, ValueError, KeyError, TypeError, StoragePending) as exc:
        parser.exit(2, f'STORAGE_ACCEPTANCE_PENDING: {exc}\n')


if __name__ == '__main__':
    main()
