---
name: bioinformatics-pipeline-research
description: "Autonomously research, compare and prioritize established bioinformatics pipelines for expansion of a scientific software product. Use when an owner asks Codex to discover which analyses or workflows to build next, study published methods and official tools, identify reusable capabilities, find licensed real benchmark datasets, rank candidate pipelines, and optionally pass a finite evidence-ready set to scientific design, implementation, validation and results-only archiving."
---

# Bioinformatics Pipeline Research — Evidence to Implementation

**Research the scientific need before writing a pipeline.** Produce a reusable capability portfolio, not a collection of disconnected workflow demos. Work across AMBP, human multiomics and other domains without assuming product-specific paths, tools or datasets.

## Operating modes

- `DISCOVERY_ONLY`: inspect the target research domain and tool registry, research a bounded candidate set, produce an evidence-anchored roadmap. **Do not write or execute pipeline code.**
- `DISCOVER_AND_BUILD`: complete the same research gate, then hand off **at most the scoped `max_builds` (1–3)** evidence-ready pipeline candidates to `scientific-studio-orchestrator`; it routes to `scientific-product-blueprint`, `bioinformatics-tool-integration`, `scientific-validation`, `scientific-workbench-ux`, `scientific-data-lifecycle` and `scientific-release-qa`. Do not bypass those gates.

No autonomous background scanning by merely installing a Skill. Explicitly started local campaigns may schedule successive bounded research/build Goals while their worker is running; each detailed dossier still obeys the ≤8 candidates and ≤3 builds rule. Do not claim persistence after its host process ends. If access to literature, the codebase, budget or real datasets is missing, report `RESEARCH_GAP` / `BLOCKED`; do not fill gaps by guessing.

## Two independent expansion objectives

- **Manual reference pipeline coverage:** Fill evidence-backed gaps in commonly needed end-to-end scientific workflows, even when no new tool adapter is required. A ready-made library is a first-class product feature.
- **Scientific capability coverage:** Acquire reusable independent tools, typed contracts and shared resources for arbitrary future workflow composition, even if the tool has not yet become a featured reference recipe.

For every new research dossier set `goal.strategy_version="DUAL_TRACK_V1"`, record a candidate `expansion.pipeline` and `expansion.capability` assessment, and report both ranks independently (see the backward-compatible addendum in `references/RESEARCH_CONTRACT.md`). Do not let a single combined score bias all choices toward tool acquisition or simply toward popular workflows. Assess delivery routes `REUSE_REFERENCE`, `ADAPT_REFERENCE`, `COMPOSE_EXISTING`, `INTEGRATE_CAPABILITIES`, and `NEW_REFERENCE`.

**Validated Pipeline First:** Before recommending new workflow code, invoke `scientific-workflow-composition` to inspect scientific applicability profiles and try reuse of an existing validated reference; then consider adaptation or zero-new-code composition; integrate missing capabilities only when essential.

## Research procedure

1. **Scope and baseline.** Record domain, operator, biological questions, assay modalities, owner-defined constraints, product version, supported platform, installed Scientific Harness/Tool Registry and existing pipelines. Define a finite discovery batch (normally 3–5 candidates, maximum 8) and a strict build cap, with available CPU/GPU/disk and runtime. Identify the difference between an established analysis need, a new workflow composition and a genuinely missing scientific capability.
2. **Search primary evidence.** Search relevant peer-reviewed methods, independent benchmark/review literature, tool manuals/repositories, established community workflows and data repository records using the available web/research tools. Record exact title, URL/DOI/accession, source type, publication/update date where known, date actually inspected and what portion was read. Distinguish directly inspected full documentation from abstract-only or secondhand mentions. Never fabricate papers, datasets, citations, compatibility, licenses or publication status. Use the current date for refresh decisions.
3. **Compare methods, not tool popularity.** For each candidate compare at least two plausible approaches where they exist: scientific assumptions, input data, normalization/statistical model, replicates and experimental controls, known bias/failure cases, maintenance, licensing, available runtimes and reproducibility. Explicitly distinguish mature/validated methods from exploratory techniques. A paper or GitHub star count alone does not establish correctness or broad adoption.
4. **Cross-map capabilities.** Inspect existing adapters, reference assets, outputs and contracts first. Prefer new workflow composition from `VALIDATED_REUSABLE` components; add only missing reusable adapters. Identify shared database needs, schema gaps and exact scientific applicability. Do not claim a capability is validated because an adapter exists.
5. **Find a legal independent verification path.** Identify an actual appropriately licensed public real-data dataset with accession/URL, sample/replicate design, ground truth or independently checkable expectations, size and acquisition terms. Define held-out/benchmark separation and failure/negative controls. Synthetic fixtures may support engineering but do **not** satisfy the real-data scientific verification gate. For human datasets use genuinely non-sensitive, lawfully accessible public material by default; never ingest protected clinical/person-level data without separate authorization.
6. **Estimate resources and lifecycle.** Estimate peak scratch during execution, not only final archive size; fit within an explicit quota and bounded concurrency. Specify input ownership, shared references, compact retained results, viewers, provenance and **results-only** cleanup of app-owned temporary test artifacts after verified results. Never use deletion of Owner inputs as the way to meet a disk budget.
7. **Score and decide.** Evaluate independently the coverage gap in common Manual reference pipelines and the gap in reusable capability families, then rank each separately using `DUAL_TRACK_V1` expansion fields. Also score researcher value, registry reuse, evidence maturity, validation readiness, delivery feasibility and storage efficiency (0–5 each). Separate evidence-supported facts from qualitative judgment. Prioritize concrete scientific gaps with demonstrable reuse in the registry and direct evidence of method applicability. Record which capability and version each real workflow will exercise, the evidence gap it fills, and the temporary benchmark footprint. Label each `BUILD_READY`, `RESEARCH_GAP` or `DEFER`. A `BUILD_READY` label is permission to draft the technical blueprint, **not** a scientifically verified pipeline.
8. **Seal research evidence before implementation.** Save a `research_manifest.json`, source register, candidate comparison and ordered backlog. Run the local read-only `scripts/validate_research.py <manifest>`. It validates dossier structure and traceability only; independently challenge method claims and licensing. No source access? Retain uncertainty and block the build-ready designation.
9. **Execute only the bounded selection when authorized.** In `DISCOVER_AND_BUILD`, route explicitly selected `BUILD_READY` candidates through the orchestrator to make scientific Goal contracts, implement true tool capabilities, execute real permitted benchmark data, independently verify outputs, run the Manual GUI and archive results-only. No auto-merge, deployment, expenditure or unbounded pipeline chaining. Preserve checkpoints and deliver one verified Owner handoff.

## Concrete outputs

Write into a new non-destructive research directory under the target repository (or a user-selected workspace):

- `01_LANDSCAPE.md`: methods, user needs and existing capability map.
- `02_EVIDENCE_REGISTER.md`: verifiable primary sources, manuals, dataset accessions, dates and limitations.
- `03_METHOD_COMPARISON.md`: competing approaches, assumptions, applicability and failure modes.
- `04_PRIORITIZED_BACKLOG.md`: two independent coverage rankings (Manual reference workflows; reusable capability families), finite scored candidates, reuse/new-tool estimates, applicability profiles and decisions.
- `research_manifest.json`: machine-checkable dossier (see `references/RESEARCH_CONTRACT.md` and `assets/research_manifest.template.json`).
- For each selected build: `PIPELINE_BLUEPRINT_<id>.md` with scientific acceptance criteria, independent benchmark and archive plan, plus checkpointed implementation evidence after handoff.

**Stop conditions:** No direct method evidence; no independently inspectable validation; uncertain data rights; lack of a supported environment; resource estimate beyond quota; unconsented sensitive data; or an unknown scientific applicability boundary. For these, produce `RESEARCH_GAP` or `BLOCKED`, not fabricated confidence.

## Handoff contract

The research Skill recommends **what and why**. `scientific-product-blueprint` defines **exactly what to implement**. `bioinformatics-tool-integration` constructs independent, reusable tools. `scientific-validation` tests actual science. `scientific-data-lifecycle` ensures validated example/test data can be safely archived without storage growth. `scientific-release-qa` accepts or blocks release. The orchestrator owns routing and finite scope.

Read `references/RESEARCH_CONTRACT.md` before creating the dossier. Never portray literature scouting or a passing manifest validator as completed development or scientific validation.

## Persistent campaigns (v0.5.0)

When called by `scientific-campaign-orchestrator`, use a one-time broad landscape index and cache source evidence; later research only a selected candidate or a targeted uncovered gap. The landscape index can contain more than eight **unverified shortlist names**, but each detailed evidence dossier remains a maximum-eight candidate research Goal and no more than three selected builds. Never label raw shortlist names `BUILD_READY`. The campaign worker—not this Skill—owns STOP, checkpointing, deduplication and 20-new-pipeline milestones.
