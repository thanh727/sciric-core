# Evidence-backed Pipeline Research Contract

This contract describes a **bounded research dossier**. The included validator is deliberately read-only and performs syntax/traceability checks, not Internet verification or scientific peer review. Each product may add fields; do not remove the mandatory scientific evidence.

## Research and selection states

- `DISCOVERY_ONLY`: no pipeline source changes. `max_builds=0` and `selected_for_build=[]`.
- `DISCOVER_AND_BUILD`: `max_builds` from 1 to 3. Only specifically selected `BUILD_READY` candidates may be handed to the orchestrator. A candidate cannot be selected just because it has a high score.
- Candidate `BUILD_READY`: verified research prerequisites for **blueprinting**, not an executed pipeline.
- Candidate `RESEARCH_GAP`: insufficient evidence, data access, tool compatibility, budget or design clarity.
- Candidate `DEFER`: intentionally not selected due to relative priority, duplicate scope, risk or product fit.

## Required `research_manifest.json` fields

Use `assets/research_manifest.template.json` for an empty specimen. For each dossier record:

| Object | Required details |
|---|---|
| `goal` | `id`, `domain`, `audience`, `mode`, `as_of` (YYYY-MM-DD), `max_candidates` (1–8), `max_builds`, `selected_for_build` |
| `registry` | `inspected` boolean and a verifiable `snapshot` pointer to the existing Tool Registry/inventory |
| `sources[]` | Unique `id`, `kind` (`METHOD`, `BENCHMARK`, `INDEPENDENT_COMPARISON`, `DATASET`, `OFFICIAL_DOCS`, `REVIEW`), `title`, direct `https://` / `http://` URL, `accessed_on`, `verification` (`DIRECT`, `ABSTRACT_ONLY`, `UNVERIFIED`), and nonempty note of inspected evidence. `DIRECT` means actually inspected; URLs are not independently fetched by the validator. |
| `candidates[]` | Unique machine-safe `id`, `title`, biological `question`, `modality`, `status`, `method_maturity` (`ESTABLISHED`, `EMERGING`, `EXPERIMENTAL`), source IDs, alternative methods, registry reuse and gaps, validation dataset/design, resource budget, results-only storage plan and scorecard |
| `candidate.method_source_ids` | At least one directly inspected `METHOD`/`REVIEW` source before `BUILD_READY` |
| `candidate.independent_evidence_ids` | Directly inspected independent `BENCHMARK`/`INDEPENDENT_COMPARISON`/`REVIEW` source, distinct from method source; assessor must check genuine authorship/benchmark independence |
| `candidate.alternatives[]` | A named alternative method or clearly documented reason alternatives were not available, with source IDs |
| `candidate.dataset` | Verified permitted real scientific data (`accession`, `landing_url`, `rights`, `source_ids`, `sample_design`, `independent_checks`) |
| `candidate.science` | `assumptions`, `limitations`, `acceptance` (nonempty prose lists) |
| `candidate.resources` | Positive `estimated_peak_scratch_gb`, `scratch_budget_gb`, positive `estimated_runtime_hours` |
| `candidate.lifecycle` | `archive_policy="RESULTS_ONLY"`, nonempty `retained_artifacts`, named `disposable_candidates`; never user originals |
| `candidate.scores` | Integer 0–5: `user_value`, `registry_reuse`, `evidence`, `validation_readiness`, `delivery_feasibility`, `storage_efficiency`; `score_rationale` must explain judgments and supporting evidence |

`BUILD_READY` also requires: `goal.registry.inspected=true`; mature `ESTABLISHED` method (emerging research needs explicit separate authorization); direct method and independent evidence sources, legal real-data verification, realistic scratch quota, explicit validation acceptance and results-only storage contract. Scoring can never override a missing prerequisite. Build selections must not exceed the goal's finite cap.

## Scoring (prioritization aid, not truth)

Weighted score out of 70:

`3*user_value + 2*registry_reuse + 3*evidence + 3*validation_readiness + 2*delivery_feasibility + storage_efficiency`.

Keep rationale tied to scientific use cases and source IDs. Scores are engineering judgments, not objectively measured market popularity; identify unsupported demand assertions as hypotheses. Re-rank only after material new evidence. Prefer a candidate that expands a reusable capability family over three demos with duplicate dependencies.

## Research evidence tiers

1. **DIRECT**: Agent actually opened and inspected the cited primary publication/manual/benchmark/dataset record, and can specify the content supporting the claim.
2. **ABSTRACT_ONLY**: Agent only saw an abstract or search snippet; may inform discovery, not definitive method suitability.
3. **UNVERIFIED**: Memory, secondhand mention or inaccessible source; cannot justify `BUILD_READY`.

A publication date is not an access date. Record versions, `as_of`, dataset release dates where available. Do not claim a preprint is peer-reviewed or a tool has an official stable release without confirming it. Source abstracts cannot substitute for complete tool I/O/installation specifications.

## Research-to-build gates

1. Scope and source evidence are frozen in the dossier before coding.
2. Blueprint resolves every practical user task, sample/replicate assumption and method boundary.
3. Scientific tool registry identifies reusable vs missing capabilities and their versions.
4. Independent permitted real-data verification plan and reference-truth isolation exist.
5. Scratch-budget preflight and results-only test artifact cleanup are within approved managed paths.
6. Manual-first UI and output provenance are included.
7. Scientific and release QA independently verify reality; only then label the implemented pipeline `VALIDATED_REUSABLE`, `INTEGRATED_LIMITED_SCOPE`, or `NOT_READY`.

Never accept an implementation solely because it matches a tutorial's expected screenshot, produces a plot, or passes a synthetic unit test.

## Example owner goals

- `DISCOVERY_ONLY`: "Survey the missing plant expression analysis workflows in our tool registry, compare established tools, and recommend the next three with sources and real public data. Do not code."
- `DISCOVER_AND_BUILD`: "Research up to five human bulk RNA-seq/proteomics workflows and autonomously build at most one evidence-ready, reusable pipeline in this repo, with scoped scientific acceptance and results-only archiving."

The owner sets the domain and run authorization. The agent selects candidates within these explicit boundaries; this is not a perpetual background task.

## Dual-track expansion addendum (v0.4.0, backward compatible)

New research dossiers should add `goal.strategy_version="DUAL_TRACK_V1"` and the `candidate.expansion` object. Legacy v0.3 dossiers without `strategy_version` remain accepted without migration. For a DUAL_TRACK_V1 dossier, **every candidate** must include:

```json
{
  "pipeline": {"coverage_status":"MISSING", "priority":5, "rationale":"Evidence-backed Manual-mode workflow gap"},
  "capability": {"coverage_status":"PARTIAL", "priority":3, "rationale":"Reusable missing operation", "missing_capability_ids":["example.capability"]},
  "delivery_route":"INTEGRATE_CAPABILITIES"
}
```

This object belongs under `candidate.expansion`, **not** at the manifest root. Statuses: pipeline `SUPPORTED|LIMITED_SCOPE|MISSING`; capability `COVERED|PARTIAL|MISSING`. Each priority is an integer 0–5 and requires its own source-based rationale. Delivery route: `REUSE_REFERENCE`, `ADAPT_REFERENCE`, `COMPOSE_EXISTING`, `INTEGRATE_CAPABILITIES`, or `NEW_REFERENCE`. No missing capability IDs for a purported pure reuse/compose route.

The validator returns two separate rank lists (`ranked_pipeline_coverage` and `ranked_capability_coverage`). Do **not** collapse those goals into a single composite score or preferentially select only candidates that add tools. A high-value missing Manual workflow may reuse all existing tools; a missing reusable capability family may be worth integrating independently. Use `scientific-workflow-composition` to decide whether existing validated reference recipes are already applicable. Scoring remains a research aid; scientific readiness and authorization gates still apply.

The source fixture uses placeholder URLs and cannot be treated as verified research. The validator checks the presence and shape of claims, not their truth.
