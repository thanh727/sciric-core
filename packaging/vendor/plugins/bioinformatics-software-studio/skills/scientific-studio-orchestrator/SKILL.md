---
name: scientific-studio-orchestrator
description: "Lead an autonomous, evidence-driven scientific software development programme across any research repository. Use when the owner wants a bioinformatics application, pipeline, capability, bug fix, update or release taken from one high-level goal through specialist design, implementation, validation, regression, and one final handoff, without routine micro-approvals."
---

# Scientific Studio Orchestrator

Convert **one scientific/product goal** into **one verified, researcher-usable deliverable**. This skill is the control plane for the Plugin's specialist workflows; do not load every skill unless needed.

## Principles

- Sophisticated backend; simple, friendly, attractive researcher frontend.
- Hide computational engineering; expose scientific reasoning and uncertainty.
- Empower scientists, never replace their judgment.
- Manual-first. Core actions must work without LLM support.
- Develop **two equal product objectives**: a comprehensive, validated Manual reference Pipeline Library and a rich Registry of independently reusable scientific capabilities. Neither substitutes for the other.
- Maintain one shared execution harness within each product, not one-off executors for every template.
- New, example, demo and imported projects always append. Never overwrite prior projects, runs or original data.
- Real computation, provenance and honest scoped validation are prerequisites for claiming completion.
- Archive validated examples/test runs as **results-only** when safe; preserve compact scientific results, interactive viewers, metadata and original input provenance without retaining unnecessary managed raw/scratch data. User-owned originals require explicit consent before pruning.

## Execute one goal

1. **Inspect baseline:** Determine actual repository, architecture, access, dataset permissions, git state, user/project data boundary, existing releases and limitations. Never assume a prior conversation's paths or counts still exist.
2. **Define a finite goal contract:** Scientific use case, user, dataset modality, inputs/outputs, tool reuse, GUI path, validation level, risks, excluded scope and evidence-driven acceptance. Run `scripts/bootstrap_goal.py` to initialize a non-destructive checkpoint when shell access is available.
3. **Research and route before expanding:** Use `scientific-workflow-composition` to first reuse an applicable validated reference pipeline, next adapt it, next compose existing registered capabilities, and only then research missing capabilities. For portfolio expansion, measure Manual pipeline coverage and reusable capability coverage independently. Avoid new code for already covered compositions. **Research before expanding:** When the goal asks what pipelines to build next or authorizes autonomous portfolio expansion, invoke `bioinformatics-pipeline-research` first. Require a bounded, source-verified candidate dossier, finite selection and resource budget. Do not select a pipeline by name or popularity alone. For explicitly specified, already-scoped scientific pipelines, begin with the existing blueprint and record why discovery was unnecessary.
4. **Allocate independent specialists:** Delegate scientific design to `scientific-product-blueprint`; tool contracts to `bioinformatics-tool-integration`; researcher UX to `scientific-workbench-ux`; independent method/results QA to `scientific-validation`; regressions/release to `scientific-release-qa`. For version upgrades use `bioinformatics-maintenance`; for novice observation use `novice-usability-lab`. Use real Codex subagents only when installed and supported; otherwise perform clearly separated passes.
5. **Define lifecycle with `scientific-data-lifecycle`:** Classify application-owned test inputs, shared references, raw data and retained final results; specify which viewers need which artifacts, and forbid implicit user-original deletion.
6. **Implement a thin vertical slice** using the existing product architecture. Prefer independent tool adapters and composition over hardcoded pipeline demos. Persist source commits and evidence at meaningful milestones.
7. **Run actual execution:** Use verified permitted datasets, exercise the visible Manual GUI, inspect real outputs, scientific limitations, file integrity and recovery after restart. Preserve reference-truth separation.
8. **Independently challenge results:** Have scientific QA and UX challenge assumptions and actual behavior. Repair blockers and regressions; log nonblocking scientific caveats accurately.
9. **Archive before packaging:** On application-owned validated example/test studies, confirm compact result viewers/export work with raw inputs unavailable; produce the deletion preview, guarded cleanup and postflight verification. Do not claim space reclaimed without measuring it. For protected/ambiguous data, only report a plan.
10. **Package once:** Invoke `scientific-release-qa`, then run `scripts/validate_handoff.py` against evidence bookkeeping. Provide one concise final Owner report with an app entry point, working outputs, provenance, tests and remaining limitations.

## Coordination policy

One integration owner, one code writer per overlapping source area, independent read-only reviews. Each individual research/build Goal remains finite (normally 3–5 candidates, never more than 8; at most three builds). **Exception for explicitly authorized multi-Goal campaigns:** `scientific-campaign-orchestrator` may invoke successive independent, bounded Goals via its real local Codex CLI worker, checkpointing and enforcing STOP/pause gates. A child Goal must never spawn another campaign or bypass scientific QA. Parallelize only genuinely independent work. The user's approval is required for destructive changes, data access beyond authorization, public deployment, cost or policy-sensitive work. Do not ask for permission for routine approved engineering decisions. Do not claim a ChatGPT session runs unattended after it ends; a separate, explicitly launched local Codex CLI worker may continue only while its host/process is active. Persist `RESUME.md` and the campaign state for recovery.

## Handoff status

Use `COMPLETE` only when all required gates have execution evidence. Otherwise state `PARTIAL`, `BLOCKED`, or `VALIDATED_LIMITED_SCOPE` and specify precisely what remains. Structural evidence checks are not scientific verification.

Read `references/TEAM_OPERATING_MODEL.md` for delegation details, especially before large multi-agent work. See the remaining specialist skills as needed.

## Two-axis release gate

For a new reference pipeline, demonstrate actual Manual end-to-end use and an evidence-backed Scientific Applicability Profile. For any new tool adapter, demonstrate independent invocation and at least one justified reuse case beyond the originating recipe. For a composition-only goal, run Zero-New-Code Composition against the shared harness; check source diffs and empirical science separately from the static plan validator. Include a scoped `coverage_ledger.json` with separately supported reference-pipeline, capability and composition axes; mark unknown denominators as unknown rather than inventing percentages. Agentic AI is an optional planner, never a requirement for executing the same graph in Manual Mode.
