# Workflow Composition and Scientific Applicability Contract (v1)

The bundled validator is offline, read-only and **structural**. It cannot establish scientific correctness, real tool execution or the absence of source changes. A `STRUCTURALLY_ACCEPTABLE` result is a **plan-level prerequisite**, never a scientific validation result.

## Source of truth

`registry_snapshot.id` must identify the versioned actual product registry inspected, not a hypothetical catalogue. A pipeline profile must point to an existing recipe in the shared harness. Capability objects must correspond to independently invocable adapters registered in the product. Examples are synthetic teaching fixtures, not supported biological methods.

## `composition_plan.json` — required fields

| Field | Contract |
|---|---|
| `schema_version` | Integer `1` |
| `request` | Nonempty `goal`, `assay`, `organism`, `study_design`, `required_outputs`; `input_types` array, positive integer `biological_replicates` |
| `registry_snapshot` | Nonempty `id`, `capabilities[]`, `reference_pipelines[]` of actual registered objects; IDs must be unique |
| `capabilities[]` | `id`, `status` (`VALIDATED_REUSABLE`, `INTEGRATED_LIMITED_SCOPE`, `NOT_READY`); `assays[]`, `organisms[]`, typed `inputs[]` and `outputs[]`, named `port`/`type` |
| `reference_pipelines[]` | `id`, `status` (`VALIDATED_REFERENCE`, `LIMITED_SCOPE`, `NOT_READY`), `validation_evidence_ids[]`, `supported_outputs[]`, `applicability` (assays, organisms, input_types, study_designs, min_biological_replicates), and optional `parameter_bounds` |
| `decision` | `route`, `rationale`, `considered_pipelines[]` with `id`, `assessment` (`MATCH`, `MISMATCH`, `UNKNOWN`) and evidence-backed `reason`; `selected_pipeline_id` for reuse/adapt; optional `why_not_reuse`, `deviation_evidence_ids`, `parameter_overrides` |
| `execution` | `engine="shared_harness"`, `manual_accessible=true`, `new_adapter_written=false` for reuse/composition routes; these are **declarations** to be corroborated independently |
| `resources` | Positive `estimated_peak_scratch_gb`, `scratch_budget_gb`, with peak no more than budget |
| `graph` | Required for `ADAPT_REFERENCE` / `COMPOSE_EXISTING`: `nodes[]` with `id` and `capability_id`; `edges[]` with source/dest nodes and named ports; `external_inputs[]` mapping request inputs to node ports. Every required input port must be fed **exactly once**; no cycles; matching declared data types |
| `decision.missing_capabilities` | Nonempty for `RESEARCH_MISSING`; cannot be described as runnable |

## Route gates

1. `REUSE_REFERENCE`: selected recipe must be `VALIDATED_REFERENCE`, explicitly `MATCH`, possess verification evidence, support required outputs, biological replication, assay/organism, study design and inputs. Only declared in-range parameter overrides are permitted. No graph change.
2. `ADAPT_REFERENCE`: selected recipe must exist and be reviewed; constructed graph must pass structural I/O checks; adaptation reason is mandatory; **validation is reset** (`proposed_validation_status="UNVALIDATED_COMPOSITION"`). Existing capability adapters only.
3. `COMPOSE_EXISTING`: no selected reference; at least two distinct capabilities and a connected edge; every capability must be `VALIDATED_REUSABLE` and match declared assay and organism, no new adapter. **Validation is reset**. If a validated reference is `MATCH`, explicit independent `why_not_reuse` evidence is required.
4. `RESEARCH_MISSING`: list missing capability IDs; cannot claim runnable, existing validated execution or clean code-free composition; hand off to research and integration; no execution graph.

## Scientific compatibility beyond types

The typed guard does not verify aligner read-length suitability, abundance normalization, statistical replicate independence, reference database provenance, paired-sample matching, strandedness, batch effects, coordinate conventions or algorithmic assumptions. Enforce them in product-specific contracts and independent scientific validation. Passing an I/O check never authorizes execution with unknown biological compatibility.

## Zero-New-Code Composition evidence

Freeze registry version and source commit; show existing capabilities were used without adding/modifying adapters or creating a new executor; verify file diff, no silent command substitution, and run a permitted real-data GUI workflow. Then independently compare outputs against appropriate scientific expectations. No amount of static manifest validation alone proves zero new code or biological validity.

## Dual-coverage acceptance

- **Pipeline coverage:** Define a scoped, evidence-supported denominator of common workflows, not all imaginable pipelines; report `SUPPORTED`, `LIMITED_SCOPE`, `MISSING` plus actual Manual end-to-end verification.
- **Capability coverage:** Define a scoped taxonomy of scientific operations independent of tool brands, report available verified capabilities and missing high-value categories, with direct invocation and multi-pipeline reuse evidence.
- **Composition coverage:** Record independent combinations of registered tools exercised through the shared harness; no claims from mocked contracts alone.

A release may be strong on one axis and weak on another. Never collapse all three to a single misleading readiness percentage.

## Scoped coverage ledger

Use `assets/coverage_ledger.template.json` and `scripts/validate_coverage.py` to report three independent axes. Include a stable `scope.domain`, defensible `selection_criteria` (the denominator is not every conceivable workflow/tool), and `inventory_snapshot` commit/version. Required records:

- `reference_pipelines[]`: `id`, `status` (`SUPPORTED|LIMITED_SCOPE|MISSING`), and for `SUPPORTED` the profile path, nonempty `manual_execution_receipts` and `science_review_receipts`.
- `capabilities[]`: `id`, `status` (`VALIDATED_REUSABLE|INTEGRATED_LIMITED_SCOPE|MISSING`); for full validation require `independent_invocation_receipts` and `cross_pipeline_reuse_receipts`.
- `compositions[]`: `id`, `status` (`REAL_DATA_VALIDATED|STRUCTURAL_ONLY|NOT_TESTED`), `capability_ids`, and when validated, at least two distinct capabilities plus actual `manual_execution_receipts`, `science_review_receipts` and `source_diff_receipts`.

Do not claim all three axes are covered when the selected scope is incomplete. Missing and limited-scope cases remain in the denominator. The guard checks structure and receipt IDs, **not** the existence/authenticity of those receipts; independent release QA must inspect and compare them. A zero denominator yields `null`, never a misleading 100%.
