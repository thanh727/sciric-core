---
name: scientific-workflow-composition
description: "Design and evaluate scientific workflows from validated reference pipelines and reusable tool capabilities. Use for Manual-mode pipeline selection, adapting established recipes, composing new workflows without new code, and preparing future Agentic AI planners. Check biological applicability, typed I/O, evidence and independent scientific validation before execution; use the shared Scientific Harness rather than a pipeline-specific engine."
---

# Scientific Workflow Composition

**Validated pipeline first; reusable capability composition second.** This Skill governs the scientific workflow planner and the Manual-first composition system. It is a software engineering/test skill, **not** a deployed Agentic AI runtime or a guarantee that generated workflows are scientifically valid.

## Four-level decision policy

1. **`REUSE_REFERENCE`** — Find an already validated, complete reference pipeline matching the scientific question, assay, organism, input modality, biological replication, study design and required outputs. Use the existing workflow graph and permissible parameter ranges. Do not rebuild a working pipeline. A merely similar title is insufficient.
2. **`ADAPT_REFERENCE`** — If the nearest validated recipe does not fully meet the question, modify only through existing capabilities with explicit scientific reasons. The adapted workflow is a **new, unvalidated composition** until separately tested; do not inherit the source recipe's validation badge.
3. **`COMPOSE_EXISTING`** — When no appropriate template exists, assemble a new graph using registered compatible independent capabilities; ensure inputs, outputs, biological assumptions, versions, resources and provenance. Demonstrate **Zero-New-Code Composition**: no new adapter, engine, tool hardcoding or hidden workflow-specific executable.
4. **`RESEARCH_MISSING`** — When a needed capability is not present or safe/validated, use `bioinformatics-pipeline-research` and `bioinformatics-tool-integration` to plan acquisition. This is a research handoff, **not** an executable pipeline.

Choose in this order. If an applicable, validated reference is intentionally bypassed, record a concrete scientific mismatch and independent evidence. Never let an AI-only relevance score override a deterministic scientific gate. For uncertain requirements, stop to request the missing experimental-design details or surface an explicit blocked decision.

## Implementation workflow

1. **Inspect actual registry and recipes.** Snapshot all registered capability contracts and pipeline profiles; do not assume installed tool names or available binaries. Distinguish `VALIDATED_REUSABLE`, `INTEGRATED_LIMITED_SCOPE`, `NOT_READY` and reference recipe validation states. Validate existing workflow presets are real graphs that execute in the same harness as custom workflows.
2. **Declare request context.** Record scientific question, assay, biological system, input types, replicate count, study design, outputs, permitted data, user-controlled parameters and compute/scratch quota. An input file extension alone does not determine scientific suitability.
3. **Build/search applicability profiles.** Record for each reference pipeline purpose, supported assays/organisms, input types, replicates and study designs, validated parameter bounds, output claims, method/tool/db versions, evidence references and known unsupported cases. See `references/COMPOSITION_CONTRACT.md` and `assets/reference_pipeline_profile.template.json`. Keep evidence-specific scopes; never imply universal validity from one benchmark.
4. **Evaluate reference reuse first.** Explicitly log the candidates inspected, match/mismatch/unknown decisions and reasons. Treat missing biological metadata as `UNKNOWN`, never as a silent match. Reuse or adapt only if scientific applicability and required outputs are supported.
5. **Construct capability graph only when necessary.** Pin the applicable reference revision, tool registry descriptor and version. Record reuse as demonstrated after the registered capability completes in the shared engine with the approved configuration and independently checked outputs. Capture prior examples with similar labels as research leads. Select typed inputs/outputs, check directed acyclicity, data and identifier compatibility, required settings, resource budgets, reference versions and cross-tool scientific semantics. Names or matching file extensions are insufficient; the scientist or independent QA must verify method validity.
6. **Perform zero-new-code proof.** For an already covered capability set, assemble at least two existing adapters via the shared composition interface; use the ordinary Manual GUI; run an independent permitted real-data end-to-end benchmark; freeze and compare source before/after to show **no adapter or execution-engine code was added**. The bundled static validator cannot prove this.
7. **Independently validate.** Hand novel/adapted workflows to `scientific-validation` and `scientific-release-qa`. Report typed-graph checks separately from actual scientific acceptance. A workflow with a formally valid graph remains unvalidated until its outputs and assumptions pass real-data checks.
8. **Publish to the Manual Pipeline Library when justified.** If broadly useful, turn the validated composition into a versioned reference pipeline with an applicability profile and evidence, accessible without AI. Specialized valid compositions may remain user-defined projects; do not force every composition into the Library.
9. **Archive study results.** Invoke `scientific-data-lifecycle` to retain compact results, visualization data, methods and provenance, and safely manage disposable test scratch. Do not delete user originals without explicit consent.

## Required deliverables for a product Goal

- `coverage_ledger.json`: three separately scoped axes (Manual reference pipeline, capability and composition coverage) with missing/covered families and execution evidence. Validate using `python3 skills/scientific-workflow-composition/scripts/validate_coverage.py coverage_ledger.json` (read-only; no receipt authentication).
- `reference_pipeline_profiles/`: one evidence-linked profile per registered reference recipe; versioned and testable.
- `composition_plan.json`: selected route, inspected alternatives, typed graph or research handoff, scientific assumptions and resource budget.
- `composition_validation.json`: read-only static check report from `python3 skills/scientific-workflow-composition/scripts/validate_composition.py composition_plan.json`.
- For executable goals: actual Manual GUI path, real-data execution receipts, independent science report, cross-pipeline regression, source-diff evidence for zero-new-code claims and one Owner handoff.

Keep discovery/design modes read-only. `assets/coverage_ledger.template.json` provides a blank ledger; see `references/COMPOSITION_CONTRACT.md`. The checker validates *declared structure*, not real tool availability, benchmark truth, licensing, scientific correctness or measured reuse. Never report `VALIDATED_REFERENCE` or `ZERO_NEW_CODE_PROVEN` on checker output alone.

**Operating principle:** Reference recipes provide immediate value to Manual Mode and a lower-risk starting point for future Agentic AI; the shared Tool Registry makes the platform extensible beyond those recipes. Both are first-class product goals.
