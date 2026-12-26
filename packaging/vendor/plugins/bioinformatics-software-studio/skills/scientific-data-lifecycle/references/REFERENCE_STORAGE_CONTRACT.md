# Reference build storage

The supervisor creates a private slot at `reference-storage/<candidate-id>` in the campaign directory. Its `ledger.json` links a campaign, candidate and unique build ID. Additional disk space, file names and directory names convey no cleanup authority.

## Record disposable build files

Run the allocator before downloading or generating a disposable copy. Use the returned path and write in place so the allocated inode is preserved. Keep shared databases and original imports outside the slot. For a tool that writes atomically or emits undeclared files, direct it to a separately authorized workspace and register only a new disposable copy you can write to the allocated inode. Unregistered build files in the slot leave the candidate pending.

```bash
python3 reference_storage.py --slot "$slot" allocate input.tsv \
  --origin downloaded_benchmark --source 'Stable input accession or URL'
python3 reference_storage.py --slot "$slot" seal input.tsv
python3 reference_storage.py --slot "$slot" plan --project "$project" --manifest "$archive"
```

The allocator accepts `downloaded_benchmark`, `generated_build_copy`, `generated_intermediate` and `generated_index`. Seal after writing has finished. The slot refuses files with foreign ownership, multiple hardlinks, replacement identities, references, or changes after sealing. An allocation interrupted before its identity was recorded stays pending for review.

## Archive and verify

Write the schema v2 manifest in its own directory within the project, disjoint from the build slot. Keep all retained files within the same archive directory. Required fields are listed below.

| Field | Value |
| --- | --- |
| `schema_version`, `state` | `2`, `RESULTS_ONLY` |
| `campaign_id`, `candidate_id`, `build_id` | Exact values from the allocator ledger |
| `study_id`, `run_id` | Stable IDs of the verified study and run |
| `gates` | `scientific`, `persistence`, `viewer`, `export`, `provenance` all true |
| `retained` | Nonempty assets with relative `path`, `role`, and SHA-256 in `sha256`. Include each of `metadata`, `result`, `provenance`, `report`, `viewer`, and `export`. |
| `viewer_dependencies` | Nonempty list of retained relative paths required to render the results |
| `inputs` | Input records with `accession`, HTTP(S) `source_url`, `license`, positive `bytes`, and `sha256` |
| `provenance` | `workflow` description or retained workflow path, `tools` with `name` and pinned `version`, `parameters` object, and `reproduction` instructions. Record database and container versions when applicable. |

An independent reviewer opens the archive in a fresh app process where disposable inputs are inaccessible. The reviewer tests the table/chart viewer, report and exports, confirms the saved run and scientific checks, and verifies there are no remaining references or active/incomplete runs using those files. The supervisor matches that review to the manifest and ledger SHA-256 values, checks all file identities, writes the dry-run plan and journals quarantine before finalizing deletion. It revalidates retained hashes before and after finalization. Product release QA should also exercise the viewer and exports after cleanup.

`dry-run.json` lists canonical file paths, provenance, size, identity and hash. `transaction.json` lets the supervisor continue an interrupted quarantine or finalization under its exclusive lease. `storage-acceptance.json` records the independent review, exact removed entries, logical bytes and before/after available space. Filesystem snapshots and concurrent writes can affect available space.

On `STORAGE_ACCEPTANCE_PENDING`, examine the reason with campaign `status` and inspect the recorded receipts. Restore valid archive evidence or resolve the provenance conflict under the product's data policy before resuming. Preserve old receipts, especially a quarantine already in progress. A v0.5.1 candidate with old-format evidence must supply independently verified v2 evidence before it advances. Older acceptance records stay historical.

## Read-only inventory

```bash
python3 storage_inventory.py --root /path/to/runtime --root /path/to/datasets \
  --evidence /path/to/recorded-evidence.json > inventory.jsonl 2> inventory-summary.json
```

Supply optional `--evidence` JSON objects with an `artifacts` array, each row containing a canonical `path`, `classification`, `owner`, `evidence`, and `references`; include `sha256` when a recorded hash must match. Protection classes are `validated_result_or_viewer`, `user_imported`, `shared_resource`, and `unknown_or_ambiguous`. Use `--ledger` for verified allocator ledgers and `--summary-only` for aggregate output. A disposable classification still requires separate archive, reference and active-run verification. Unattributed data remain protected. Totals count device/inode pairs once across roots and report allocated blocks; APFS clones can still share disk extents.
