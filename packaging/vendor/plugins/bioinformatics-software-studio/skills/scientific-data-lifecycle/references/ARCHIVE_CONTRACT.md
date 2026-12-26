# Results-only archive manifest contract

Use **one manifest per immutable study run**. Adapt paths to each product; this is an example schema for an offline readiness check, not a general executable deletion authorization.

```json
{
  "schema_version": 1,
  "study_id": "study-uuid",
  "run_id": "run-uuid",
  "study_class": "example",
  "state": "COMPLETED",
  "archive_root": "/absolute/managed/archive/run-uuid",
  "scratch_root": "/absolute/managed/scratch/run-uuid",
  "gates": {"scientific": true, "persistence": true, "viewer": true, "export": true, "provenance": true},
  "inputs": [{"accession": "source-id", "sha256": "sha256-of-original-input", "available_after_archive": false}],
  "retained": [{"path": "metadata.json", "role": "metadata", "sha256": "64-character-hash"},
               {"path": "results/table.tsv", "role": "result", "sha256": "64-character-hash"}],
  "viewer_dependencies": ["results/table.tsv"],
  "deletion_candidates": [{"path": "temp/work.dat", "classification": "DISPOSABLE", "owner": "app_managed", "reference_count": 0}],
  "user_archive_authorized": false
}
```

## Expectations

- `archive_root` and `scratch_root` are existing, **disjoint** canonical directories managed by the app. `retained.path` is relative to `archive_root`; `deletion_candidates.path` is relative to `scratch_root`.
- Every retained file has a checked SHA-256 digest. Every viewer dependency must be a retained file. A viewer requiring lost matrices or inputs makes the archive invalid until its promises are reduced transparently.
- `gates` are *attestations* supplied by independent tests. `validate_archive.py` checks presence/consistency/hashes/paths; it cannot execute a GUI or prove that the attestations are true.
- `study_class` is `example`, `test`, or `user`. For `user`, `user_archive_authorized` must be `true` before proposing any removal of managed user data; external original inputs remain protected even with consent.
- Candidates must be real, regular, unlinked and **unshared** files inside the declared scratch root. Unknown ownership, missing references, hard links, symlinks, untrusted paths, or shared dependencies must block cleanup.
- The offline guard emits a plan only. The product must recheck file identity and dependencies before performing guarded removal, then independently reopen results **after** deletion. Do not claim physical space reclaimed until measured.
- Original input checksums, provenance, and restoration sources must remain with `RESULTS_ONLY` studies. If an input is unrecoverable, disclose that exact repeatability cannot be guaranteed.
- For workspaces on APFS, snapshots, clones, sparse allocations and filesystem compression can make apparent byte totals differ from actual freed disk capacity. Measure available space before/after and report limitations.
