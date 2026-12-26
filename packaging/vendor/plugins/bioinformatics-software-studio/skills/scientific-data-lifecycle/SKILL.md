---
name: scientific-data-lifecycle
description: "Design, implement and verify results-only scientific study archives and safe post-validation data cleanup for bioinformatics software. Use when large FASTQ, BAM, CRAM, mzML, imaging, single-cell, reference, scratch or test files inflate storage; when studies must remain explorable after raw inputs are removed; or when planning data retention, provenance, reproducibility, migration, restore and non-destructive cleanup."
---

# Scientific Data Lifecycle — Results-Only Archives

**Retain scientific knowledge and the promised results experience; release disposable computational data only after verified archiving.** Apply this policy to each product's own storage architecture; never assume AMBP-specific paths, file types or study counts.

## Mandatory contract

When planning a new pipeline through `bioinformatics-pipeline-research`, estimate *peak execution scratch* and archive-viewer needs during method selection. Rank candidates using storage feasibility, but never trade away scientific validity or delete user originals to meet a storage target.

1. Map artifact provenance and ownership before changes. Distinguish *user-owned originals*, managed test/example inputs, project outputs, shared reference resources, indexes, cached downloads, temporary scratch, release packages and diagnostic evidence. Use actual disk usage and reference consumers, not filenames alone.
2. Define project states: `ACTIVE` (input available), `COMPLETED` (validated run; inputs may remain), `RESULTS_ONLY` (verified read-only archived results; absent inputs must not appear runnable), and `REHYDRATED` (source restored and verified for a **new** run). Preserve immutable run history. Never silently rewrite a completed run.
3. **Retain:** stable study/run IDs, sample/assay metadata, source accession/URL/rights, input size/checksum, method/tool/database/container versions, parameter and workflow graph, validation scope, reference provenance, concise QC/statistics, compact final scientific tables/plots, interactive viewer dependencies, exportable reports, result hashes and an explicit restoration recipe. Metadata must disclose when original inputs are no longer available or cannot be reacquired.
4. **Prune candidates:** app-owned, unreferenced development/test raw copies (FASTQ, BAM/CRAM, mzML, HDF5 etc.), intermediates, Nextflow/work scratch, temporary indexes and duplicate downloads **only when** none are needed for the retained viewing/export contract. File extensions do not determine safe deletion.
5. Classify every file as `PROTECTED`, `SHARED`, `RETAINED_RESULT`, `REGENERABLE`, `DISPOSABLE`, or `UNKNOWN`. Default unknown to **retain**. Preserve any artifact required for an active project, shared study, legal requirement, failed diagnostic or rollback. Never delete source data held outside application-managed paths.
6. For user-owned research, **require an explicit per-study archive action and clear disclosure** before deleting *any* user-managed input copy. Never touch externally referenced originals. Automatic pruning is for validated, application-owned example/test scratch in explicitly managed directories; do not infer consent from a successful workflow.

Campaign-owned benchmark downloads, QA workspace copies and intermediates have a temporary lifecycle. Record ownership before creating those copies. Reuse the retained source accession, size, hash and rights when rehydrating a future run. Carry the resolved versioned configuration, workflow definition, trace, report and viewer/export dependencies into the archive. Reconcile all campaign-owned copies before acceptance and keep user, shared and unknown artifacts protected.

## Two-stage evidence-backed archive

1. Freeze project/run manifest and collect source input checksums and reference counts. Record storage baseline and all dependent projects; detect symlinks, hardlinks, path traversal and cross-filesystem references.
2. Persist a self-contained compact archive (`metadata`, `results`, `viewer data`, `exports`, `provenance`). Include all resources required by **each promised** result viewer; do not keep multi-GB matrices merely because a plot was derived from them, but do not discard matrices required for an offered query/filter.
3. Independently reopen, browse, interpret and export archived results in a fresh process with the raw/intermediate directories **temporarily unavailable**. Verify scientific warnings and exact result hashes, not merely whether a card loads.
4. Record `scientific`, `persistence`, `viewer`, `export` and `provenance` gates as passed. For incomplete, failed or `NOT_TESTED` gates, block deletion. Retain failed-run diagnostics until resolved or explicitly disposed.
5. Produce a signed-off dry-run deletion manifest listing each owned file, logical/physical size, consumers, classification, reason and recovery limitations. Use `scripts/validate_archive.py` as an **additional offline guard**, never as proof of GUI/scientific success. Refuse shared or ambiguous files. No wildcard recursive deletes.
6. Remove only eligible managed files using the application's guarded cleanup implementation, preferably staging/quarantine with rollback until postflight passes. Verify exact paths and file identities again immediately before removal.
7. After pruning, reopen every affected study; rerun viewer/export and project-library integrity checks. Record reclaimed **physical** bytes, surviving files, original accession/hash and the irreversible loss of immediate rerun ability.
8. Only then mark `RESULTS_ONLY`. Rehydration must match the recorded original checksum and construct a fresh execution record; otherwise label the source non-reproducible from local data.

For supervisor-managed reference builds, use [REFERENCE_STORAGE_CONTRACT.md](references/REFERENCE_STORAGE_CONTRACT.md) for allocation, sealing, read-only inventory, independent acceptance and transaction recovery. The campaign cleanup scope is the exact ledger file set.

## Product UX and QA

Show a clear `Results only` label, what remains viewable, storage reclaimed, what cannot run without raw input, and a safe `Restore/import data to re-run` path. Never show a completed archived study as ready to resume from a missing BAM/FASTQ. Include disk usage by `protected / shared / archived results / disposable` and one understandable cleanup preview; hide filesystem engineering behind Advanced.

Extend release gates to cover: app restart; fresh install; all saved result viewers and exports; independent old/new result checksum comparison; multiple projects referencing one file; permission denial; interrupted cleanup recovery; missing external datasets; and rollback. Test with disposable copies, not the active Owner library.

## Outcomes and handoff

Report **before/after storage**, actual released space (including snapshot/APFS caveats), archive count, protected/retained/deleted files, results/metadata integrity, user consent scope, loss of immediate rerun capability, failed gates and exact rollback plan. Distinguish `ARCHIVE_VERIFIED`, `SAFE_TO_PRUNE`, `RESULTS_ONLY_VERIFIED`, and `BLOCKED`; do not claim deletion succeeded when only a plan exists.

Read `references/ARCHIVE_CONTRACT.md` before implementing storage logic or writing an archive manifest. Coordinate with `scientific-validation`, `scientific-workbench-ux` and `scientific-release-qa`; update product-specific code only within the explicitly authorized project Goal.
