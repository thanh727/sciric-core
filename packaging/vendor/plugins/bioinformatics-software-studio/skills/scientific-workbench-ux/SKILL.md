---
name: scientific-workbench-ux
description: "Design, implement and assess intuitive manual-first interfaces for bioinformatics and scientific software. Use when translating computational pipelines into structured scientific blocks, data import and QC flows, visualization, sample-level progress, approachable results explorers, accessibility or usability fixes for non-programming researchers."
---

# Scientific Workbench UX

**Hide engineering complexity; expose scientific reasoning.** A researcher should perform meaningful biological analysis without writing code, configuring ports, choosing file paths for every intermediate, or asking an AI agent to execute basic tasks.

## Design and testing

1. Present a searchable, curated, scientifically scoped **Pipeline Library** as the primary rapid-start path in Manual Mode, while also exposing optional capability-block composition for advanced users. Do not require Agentic AI to choose, inspect or execute any reference workflow. Identify the operator's scientific mental model and task. Prefer a guided sequence of **scientific blocks** over a freeform technical DAG unless the user requests advanced composition.
2. At each block, show: purpose, required biological inputs, quality/readiness, relevant options, actual outputs, limitations, next scientific action. Keep method versions/logs in Advanced.
3. Use a shared structured workflow graph and automatic compatibility checking; do not force visual wiring of file ports. Present aggregated progress for multi-sample operations with expandable per-sample exceptions.
4. Offer meaningful defaults and disclose scientific assumptions. Never hide data exclusions, missingness, controls or method limits.
5. Link real result artifacts to usable tables/plots, rich filtering, provenance and export. A block marked complete must actually have a retrievable output.
6. Test the **full visible GUI** from new project → input → configure → run → interpret → save/reopen → export with any AI/LLM features disabled. Click/keyboard interactions matter more than screenshot resemblance.
7. For archived studies, show `RESULTS_ONLY` visibly, keep completed block results and export useful, disable invalid re-runs, offer restore/import path, and preview eligible storage cleanup without exposing raw filesystem jargon.
8. Capture actual confusion, dead ends, misleading labels, accidental data loss risks, accessibility failures, responsive/layout defects and progressive disclosure problems.

## Acceptance

No fabricated static charts; no one-off demo switch that bypasses the normal project journey. Existing projects, samples, runs and results remain intact after any UX change. Browser observation, not unit tests alone, is required for usability claims.

For novice panels, invoke `novice-usability-lab` in a separate review-only pass; do not edit code while observing uncoached users.

## Manual-first composition acceptance

A user can select a validated pipeline, inspect its applicability and relevant options, or construct a compatible workflow from available blocks without code. Show when a modified or custom workflow is **not yet scientifically validated** and why. Tool Registry complexity belongs behind scientist-oriented affordances; show biological intent/constraints and explicit user confirmation of material changes. Reference and custom workflows use the identical persistence, execution and results viewer infrastructure.
