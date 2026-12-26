#!/usr/bin/env python3
"""Read-only readiness guard for a results-only scientific archive.

Do NOT use as proof of scientific correctness, independent GUI reopening or safe
post-deletion behavior. The application owns cleanup and must revalidate paths.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import stat
from pathlib import Path

GATES = {'scientific', 'persistence', 'viewer', 'export', 'provenance'}
ROLES = {'metadata', 'result', 'viewer', 'report', 'provenance', 'export'}
KINDS = {'example', 'test', 'user'}


def inside(root: Path, relative: object) -> Path | None:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        return None
    parts = Path(relative).parts
    if any(p in ('', '.', '..') for p in parts):
        return None
    p = root.joinpath(*parts)
    if p == root or not p.is_relative_to(root):
        return None
    return p


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as fh:
        while data := fh.read(1024 * 1024):
            digest.update(data)
    return digest.hexdigest()


def regular_unlinked(path: Path, root: Path) -> bool:
    if not root.is_dir() or root.is_symlink():
        return False
    p = path
    while p != root:
        if p.is_symlink():
            return False
        p = p.parent
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def validate(manifest_path: Path) -> tuple[list[str], dict]:
    errors: list[str] = []
    planned = []
    try:
        m = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return [f'Cannot read manifest: {exc}'], {'eligible_candidates': []}
    if not isinstance(m, dict):
        return ['Manifest must be an object'], {'eligible_candidates': []}
    if m.get('schema_version') != 1:
        errors.append('Unsupported schema_version')
    for key in ('study_id', 'run_id'):
        if not isinstance(m.get(key), str) or not m[key].strip():
            errors.append(f'Missing {key}')
    kind = m.get('study_class')
    if kind not in KINDS:
        errors.append('study_class must be example, test or user')
    if m.get('state') != 'COMPLETED':
        errors.append('Study not COMPLETED; cleanup disallowed')
    gates = m.get('gates')
    if not isinstance(gates, dict) or any(gates.get(k) is not True for k in GATES):
        errors.append('Scientific, persistence, viewer, export and provenance gates must all pass')
    roots = {}
    for key in ('archive_root', 'scratch_root'):
        val = m.get(key)
        if not isinstance(val, str) or not Path(val).is_absolute():
            errors.append(f'Invalid absolute {key}')
            continue
        root = Path(val)
        if not root.is_dir() or root.is_symlink() or root.resolve() != root:
            errors.append(f'{key} must be an existing canonical directory, not a symlink')
            continue
        roots[key] = root
    archive, scratch = roots.get('archive_root'), roots.get('scratch_root')
    if archive and scratch and (archive == scratch or archive in scratch.parents or scratch in archive.parents):
        errors.append('Archive and scratch roots must not overlap')
    retained = m.get('retained')
    retained_paths: set[str] = set()
    if not isinstance(retained, list) or not retained:
        errors.append('Retained results/metadata manifest is empty')
    else:
        roles = set()
        for i, item in enumerate(retained):
            if not isinstance(item, dict):
                errors.append(f'retained[{i}] invalid'); continue
            rel, role, digest = item.get('path'), item.get('role'), item.get('sha256')
            if role not in ROLES:
                errors.append(f'retained[{i}] has invalid role')
            else:
                roles.add(role)
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                errors.append(f'retained[{i}] invalid sha256')
            if archive is None or (p := inside(archive, rel)) is None or not regular_unlinked(p, archive):
                errors.append(f'retained[{i}] missing/unsafe path')
            else:
                retained_paths.add(rel)
                if isinstance(digest, str) and hash_file(p) != digest:
                    errors.append(f'retained[{i}] checksum mismatch')
        if not {'metadata', 'result', 'provenance'}.issubset(roles):
            errors.append('Retained manifest must include metadata, result and provenance roles')
    deps = m.get('viewer_dependencies')
    if not isinstance(deps, list) or not deps or any(p not in retained_paths for p in deps):
        errors.append('Every viewer dependency must be an existing retained file')
    inputs = m.get('inputs')
    if not isinstance(inputs, list) or not inputs:
        errors.append('Original input provenance is missing')
    else:
        for i, item in enumerate(inputs):
            if not isinstance(item, dict) or not item.get('accession') or not isinstance(item.get('sha256'),str) or len(item['sha256'])!=64 or any(c not in '0123456789abcdef' for c in item['sha256']):
                errors.append(f'inputs[{i}] needs source and original sha256')
    candidates = m.get('deletion_candidates')
    if not isinstance(candidates, list):
        errors.append('deletion_candidates must be an array')
        candidates = []
    if kind == 'user' and candidates and m.get('user_archive_authorized') is not True:
        errors.append('User study requires explicit archive authorization')
    for i, item in enumerate(candidates):
        if not isinstance(item, dict):
            errors.append(f'candidate[{i}] invalid'); continue
        if item.get('owner') != 'app_managed' or item.get('classification') != 'DISPOSABLE' or item.get('reference_count') != 0:
            errors.append(f'candidate[{i}] protected/shared/ambiguous; cannot prune'); continue
        rel = item.get('path')
        if scratch is None or (p := inside(scratch, rel)) is None or not regular_unlinked(p, scratch):
            errors.append(f'candidate[{i}] missing/unsafe path'); continue
        st = p.stat()
        planned.append({'path': str(p), 'logical_bytes': st.st_size, 'allocated_bytes_estimate': st.st_blocks*512, 'sha256': hash_file(p), 'inode': st.st_ino})
    if len({x['path'] for x in planned}) != len(planned):
        errors.append('Duplicate deletion candidate')
    report = {
        'read_only': True,
        'status': 'BLOCKED' if errors else 'SAFE_TO_PLAN',
        'study_id': m.get('study_id'),
        'run_id': m.get('run_id'),
        'eligible_candidates': planned if not errors else [],
        'total_logical_bytes': sum(x['logical_bytes'] for x in planned) if not errors else 0,
        'allocated_bytes_estimate': sum(x['allocated_bytes_estimate'] for x in planned) if not errors else 0,
        'warning': 'Dry-run only. No files were deleted. GUI/scientific assertions are not independently verified by this script.'
    }
    return errors, report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('manifest', type=Path)
    ap.add_argument('--report', type=Path)
    args = ap.parse_args()
    errors, report = validate(args.manifest)
    output = json.dumps({'errors': errors, **report}, indent=2)
    if args.report:
        args.report.write_text(output+'\n',encoding='utf-8')
    print(output)
    return 1 if errors else 0

if __name__ == '__main__':
    raise SystemExit(main())
