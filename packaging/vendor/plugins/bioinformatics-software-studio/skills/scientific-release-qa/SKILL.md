---
name: scientific-release-qa
description: "Run independent quality gates, non-destructive project persistence checks, scientific evidence indexing, regression, packaging and final handoff for scientific software. Use before release or Owner acceptance, after a major pipeline implementation, after upgrades, or when verifying saved datasets, runs and analysis reports remain available across installation and restart."
---

# Scientific Release & QA

Release is not a badge; it is a set of independently verifiable evidence and an honest user-facing handoff.

## Gate sequence

1. Freeze source commit/version, runtime, dataset manifests, user/project storage boundaries and the previously accepted feature set. Record counts and checksums where available.
2. Test current feature functionality with real scientific outputs, including edge and failure cases. Separate `PASS`, `PASS_LIMITED`, `FAIL`, `BLOCKED`, `NOT_TESTED`.
3. Exercise visible GUI through Manual mode without optional AI, including new project, actual execution, interpretation, export and reopen. Tests of existing projects may use cached receipts; do not claim new end-to-end execution without a new run.
4. Validate non-destructive persistence: demo and user projects append; imports/duplicates get new IDs; old results remain immutable, and upgrades do not reset the library. Use an isolated copy for potentially destructive tests.
5. Verify **both** reference pipeline completeness in Manual Mode and independent Tool Registry capability reuse. Execute a Zero-New-Code Composition test when applicable; its typed graph and compatibility checks are not substitutes for real scientific testing. Run targeted unit/integration tests plus cross-pipeline regression for shared adapters. Check tool/database versions and scientific warnings survive save/reopen.
6. Stage clean installation and rollback in a disposable environment. Confirm original project library and external immutable datasets are untouched.
7. Invoke `scientific-data-lifecycle` for completed example/test runs: verify compact result archive, raw-absent viewer/export and provenance; inspect safe cleanup manifest, post-deletion reopening and measured storage reclaimed. User-owned studies stay protected absent consent. Record whether rerunning requires rehydration.
8. Produce source archive/runtime, SHA-256 index, versioned scientific reports, limitations, screenshots, reproducible instructions and one Owner review entry point.
9. Hand off only after essential gates pass. `validate_handoff.py` from the orchestrator checks record structure and evidence hashes; scientific quality still needs an independent human/agent method review.

For a reference build, verify that the normal product entry point executed the saved configuration in the shared engine. Compare the registered tool descriptor hashes and exercised versions against the workflow and its run. Check existing projects and results against the release baseline. Require the archived [reference receipt](../scientific-campaign-orchestrator/references/REFERENCE_ACCEPTANCE.md), an independent raw-absent reopen and export, and a Storage Acceptance receipt that confirms the ledger-owned build copies are gone.

## Report contract

Include: version and commit, exact installer path, executable status, dataset provenance, capability versions, validation level per pipeline, project/run preservation, test counts with actual logs, defects and limitations, checksum manifest, reproducible launch instructions and rollback path. Include results-only study count, data removal manifest, before/after physical storage, protected datasets and reproducibility limits when archiving is applicable.

Do not merge protected branches, publish publicly, or delete historical data without explicit authorization. Do not claim all pipelines universally validated from one demo each.

## Coverage and composition reporting

For releases that expand pipeline/tool capability, include: (a) scoped list and denominator of common reference workflows and which are Manual end-to-end tested; (b) scoped inventory of capability families with independent invocation and reuse evidence; (c) tested cross-tool compositions, source-diff verification and scientific results. Report `SUPPORTED`, `LIMITED_SCOPE`, `MISSING` separately and never claim universal coverage. A reference pipeline may pass while a tool is not reusable, or vice versa; either gap remains visible.
