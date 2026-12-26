---
name: bioinformatics-tool-integration
description: "Integrate, update, and verify independent bioinformatics tools in a shared scientific execution harness. Use for pipeline-driven acquisition of aligners, assemblers, quantifiers, analysis libraries and databases, creating input/output contracts, workflow adapters, resource limits, provenance, reproducible environments and cross-pipeline reuse."
---

# Bioinformatics Tool Integration

Use common scientific pipelines to acquire useful **reusable capabilities**, while also supporting commonly needed reference recipes as first-class Manual features. Do not create a private engine per pipeline or chase a high tool count. Scientific tool binaries, registered capability adapters, and versioned pipeline recipes are distinct entities.

## Procedure

1. If a candidate emerged from `bioinformatics-pipeline-research`, review its method alternatives, research-source register and tool gap analysis before downloading anything. Confirm official tool versions and licensing using current sources. Inventory existing project Tool Registry and tested capabilities. Identify whether a compatible adapter exists before installing new tools.
2. Define `capability_id`, supported data types, scientific applicability, prerequisites, parameter bounds, resources, output schema and failures using `assets/capability-contract.json` as a reference shape.
3. Select established versioned tools by scientific suitability, licensing, stability and supported runtime. Verify exact versions and Apple Silicon/Linux/container limitations as applicable.
4. Implement a reusable, independently invocable adapter; keep workflow recipe, scientific block and underlying executable distinct. Use Nextflow/Snakemake/other current product harness where already established; do not impose one engine universally.
5. Persist executable/container hashes, command parameters, reference database versions, dataset hashes, logs, error reports and output provenance. Keep large original reads and databases outside source control.
6. Validate on a small permitted fixture; then exercise through an actual project pipeline using real data when feasible. Compare outputs to appropriate expectations without using truth labels in prediction.
7. Regression-test shared-tool consumers. Mark capability `VALIDATED_REUSABLE`, `INTEGRATED_LIMITED_SCOPE` or `NOT_READY` with evidence and limits. One successful sample never implies universal validation.

## Deliverable

Add/modify actual registry entries, typed contracts, adapter tests, scientific example execution, versioned provenance and a capability acquisition ledger. Expose scientist-oriented controls in the UI; CLI and dependency details belong under Advanced.

## Boundaries

No silent algorithm swap, unsafe reference substitution, artificial pass metrics or hardcoding output for one published example. Data and model compatibility checks should fail clearly before expensive execution.

## Reference recipes and zero-new-code reuse

- Before implementing any new adapter, run `scientific-workflow-composition` to search validated reference profiles and the existing registry. Do not recreate a known adapter merely for a new reference workflow.
- A reference pipeline is a **versioned recipe over the same shared scientific execution graph** used for custom pipelines, never a separate private runtime.
- Register stable typed I/O ports, domain-specific applicability and constraints, accepted parameter ranges, validation evidence and externally referenced databases. Preserve immutable versions and interoperability for independent capability invocation.
- Implement at least one *composition-only* cross-pipeline regression whenever an existing capability can be reused. Use code-diff evidence to show no workflow-specific adapter was added; independent scientific QA must still verify results.
- Reject a syntactically compatible but biologically inappropriate connection. Unknown assumptions require an explicit scientific review gate rather than silent auto-casting.
