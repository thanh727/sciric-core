"""Read-only artifact inventory; path, format and size never confer ownership."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import stat
import sys

from reference_storage import (StoragePending, allowed_record, digest, read, snapshot)

DISPOSABLE = 'campaign_owned_disposable'
RETAINED = 'validated_result_or_viewer'
USER = 'user_imported'
SHARED = 'shared_resource'
UNKNOWN = 'unknown_or_ambiguous'
PRIORITY = {name: i for i, name in enumerate((DISPOSABLE, UNKNOWN, RETAINED, USER, SHARED))}


def walk_files(root, errors):
    def onerror(exc):
        errors.append(str(exc))

    for base, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
        dirs.sort()
        for name in list(dirs):
            path = Path(base, name)
            if path.is_symlink():
                dirs.remove(name)
                files.append(name)
        for name in sorted(files):
            path = Path(base, name)
            try:
                yield path, path.lstat()
            except OSError as exc:
                onerror(exc)


def claims(roots, evidence_paths, ledger_paths):
    index = defaultdict(list)
    for source in evidence_paths:
        for row in read(source)['artifacts']:
            path = row['path']
            label = row['classification']
            if label not in (RETAINED, USER, SHARED, UNKNOWN) or not row.get('evidence'):
                raise ValueError('External inventory evidence cannot assert disposal eligibility')
            index[path].append(row)
    for source in ledger_paths:
        ledger = read(source)
        scratch = source.parent / 'scratch'
        if not any(scratch.is_relative_to(root) for root in roots):
            continue
        st = scratch.stat()
        if (scratch.resolve() != scratch or ledger['scratch_root'] != str(scratch) or
            (st.st_dev, st.st_ino) != (ledger['scratch_device'], ledger['scratch_inode']) or
            (source.parent / 'transaction.json').exists()):
            raise ValueError(f'Unsafe or interrupted ledger: {source}')
        for name, item in ledger['artifacts'].items():
            allowed_record(name, item)
            path = scratch / name
            label = UNKNOWN
            if item.get('state') == 'sealed' and path.is_file() and path.resolve() == path:
                try:
                    current = snapshot(path)
                    if all(item.get(key) == value for key, value in current.items()):
                        label = DISPOSABLE
                except (OSError, StoragePending):
                    pass
            index[str(path)].append({'classification': label, 'owner': 'campaign' if label == DISPOSABLE else 'unknown',
                                     'evidence': f'{source}#{item["artifact_id"]}', 'references': item['references']})
    return index


def classify(path, st, evidence):
    confirmed = []
    for row in evidence:
        if row.get('sha256'):
            if not stat.S_ISREG(st.st_mode) or path.resolve() != path or digest(path) != row['sha256']:
                continue
        confirmed.append(row)
    labels = {entry['classification'] for entry in confirmed}
    if st.st_nlink > 1 and stat.S_ISREG(st.st_mode):
        confirmed.append({'classification': SHARED, 'owner': 'shared', 'evidence': f'filesystem link count {st.st_nlink}',
                          'references': []})
        labels.add(SHARED)
    # A contradictory claim can only reduce eligibility. Credible preservation overrides disposal.
    label = max(labels, key=PRIORITY.__getitem__) if labels else UNKNOWN
    owners = {row.get('owner', 'unknown') for row in confirmed if row['classification'] == label}
    return label, owners.pop() if len(owners) == 1 else 'unknown', confirmed


def inventory(roots, evidence_paths=(), ledger_paths=(), output=None):
    roots = list(map(Path, roots))
    for root in roots:
        if not root.is_dir() or root.resolve() != root or not root.is_absolute():
            raise ValueError(f'Inventory root must be an existing canonical directory: {root}')
    if any(a.is_relative_to(b) or b.is_relative_to(a) for i,a in enumerate(roots) for b in roots[i+1:]):
        raise ValueError('Inventory roots overlap')
    errors = []
    index = claims(roots, evidence_paths, ledger_paths)
    # Distinguish apparent file sizes from inode-deduplicated allocations.
    totals = defaultdict(Counter)
    physical = {}
    files_per_root = defaultdict(Counter)
    for root in roots:
        for path, st in walk_files(root, errors):
            label, owner, evidence = classify(path, st, index.get(str(path), []))
            size = st.st_size
            allocated = st.st_blocks * 512
            totals[label].update(paths=1, logical_bytes=size)
            files_per_root[str(root)].update(paths=1, logical_bytes=size)
            inode = (st.st_dev, st.st_ino)
            prev = physical.get(inode)
            if prev is None or PRIORITY[label] > PRIORITY[prev[0]]:
                physical[inode] = (label, size, allocated)
            if output is not None:
                record = {'path': str(path), 'classification': label, 'owner': owner,
                          'logical_bytes': size, 'allocated_bytes': allocated, 'device': st.st_dev,
                          'inode': st.st_ino, 'links': st.st_nlink, 'evidence': evidence,
                          'confidence': 'recorded' if label != UNKNOWN else 'unresolved'}
                output.write(json.dumps(record) + '\n')
    for label, size, allocated in physical.values():
        totals[label].update(unique_inodes=1, unique_inode_logical_bytes=size, unique_inode_allocated_bytes=allocated)
    return {'status': 'READ_ONLY_INVENTORY' if not errors else 'INCOMPLETE_READ_ONLY_INVENTORY',
            'by_class': totals, 'by_root': files_per_root, 'errors': errors, 'eligible_deletions_authorized': False,
            'allocation_note': 'Counts each inode once across roots. APFS clones and snapshots can share extents.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, action='append', required=True)
    parser.add_argument('--evidence', type=Path, action='append', default=[])
    parser.add_argument('--ledger', type=Path, action='append', default=[])
    parser.add_argument('--summary-only', action='store_true')
    args = parser.parse_args()
    try:
        summary = inventory(args.root, args.evidence, args.ledger, None if args.summary_only else sys.stdout)
    except (OSError, ValueError, KeyError, TypeError, StoragePending) as exc:
        parser.exit(2, f'INVENTORY_BLOCKED: {exc}\n')
    print(json.dumps(summary), file=sys.stdout if args.summary_only else sys.stderr)
    return 1 if summary['errors'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
