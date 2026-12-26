# Capability-driven reference acceptance

Every new reference build must prove a scientifically applicable workflow that actually runs in the product's shared execution engine. Preserve the workflow definition, its resolved executable configuration, the exact tool versions and typed registry contracts, and a compact Results-Only archive. Keep benchmark acquisition temporary.

Store `reference-build.json` beside the schema v2 archive manifest and retain it with role `provenance`. Its JSON format is as follows.

| Field | Content |
| --- | --- |
| `schema_version` | `1` |
| `study_id`, `run_id` | Exact IDs from the Results-Only manifest |
| `files` | Exactly `execution`, `configuration`, `workflow`, `trace`, `result`, `registry`, and `science`. Names are archive-relative. The published result has role `result` and the other six have role `provenance`. |
| `capabilities` | Executed scientific capabilities with `id`, `version`, `mode` (`new` or `reused`) and a retained `descriptor` path. Each descriptor includes `id`, `version`, typed `inputs` and `outputs` maps with `type` or `format` per port. At least one output is required. |

The execution JSON records matching `study_id` and `run_id`, `status: "succeeded"`, `shared_engine: true`, engine `id` and `version`, unique `tools` with `id` and `version`, and a `sha256` map for the exact `configuration`, `workflow`, `trace` and `result` files. Capture the approved configuration as JSON with resolved bindings, parameters and pins. Include a reproduction recipe with input accessions and original hashes in the archive provenance.

The registry JSON has a `capabilities` array. Each record supplies `id`, `version` and the `sha256` of the registered descriptor. A full registry can include capabilities outside the executed workflow. The science JSON records `status: "PASS"`, `run_id`, `result_sha256` and nonempty `checks` describing the independent comparisons that were performed.

A separate read-only reviewer tests the actual annotated outputs, compares execution with the engine behind the normal product entry point, verifies registration and typed reuse, independently inspects the release baseline and confirms that every disposable benchmark copy is recorded or already released under a verified lifecycle. The QA schema uses the reviewed study and run IDs and the fingerprint of `reference-build.json`. The local validator checks linkage and fingerprints. The reviewer supplies empirical evidence.

The supervisor holds the active candidate before count or advancement when either reference or storage evidence is incomplete. A repairable rejection can retry the same candidate within the existing build limit. Accepted checkpoints stay historical. A v0.5.2 checkpoint awaiting cleanup with no cleanup journal can resume at QA with the new archive evidence. Preserve an already-started v0.5.2 cleanup journal and reconcile it using the corresponding version before advancing the candidate. New completions receive a durable `reference-acceptance.json` tied to the storage receipt and only then enter the validated list.
