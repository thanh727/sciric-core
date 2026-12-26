---
name: scientific-campaign-orchestrator
description: "Operate a persistent, resumable Codex bioinformatics pipeline-development campaign over multiple bounded scientific Goals without per-pipeline approval. Use when an Owner wants ongoing autonomous reference-pipeline and reusable-tool growth, one-time landscape research plus progressive builds, explicit STOP/resume controls, or automatic pause after each 20 independently verified new pipelines. Requires an explicitly launched local Codex CLI worker; installing this Skill alone does not run any task."
---

# Scientific Campaign Orchestrator — Continuous Development

**Research once; build progressively; save evidence; advance without routine Owner prompts.** This skill coordinates *successive bounded Goals*, not an infinite single research or execution prompt. Use the other skills for scientific work, and this one only for campaign state, stop/resume, budgeting and orchestration. It is not a hosted background service.

## Two modes

- `batch20` **(default)**: develop sequentially, automatically pause after **20 independently accepted NEW pipelines** in the current cycle. The Owner can review and `resume` for the next 20. Failed, deferred, reused and unvalidated workflows **do not count**.
- `continuous`: continue through candidate selection, development and QA **until an explicit STOP or a safety/resource/scientific blocker**. Emit a milestone receipt every 20 new validated pipelines without auto-pausing.

Both modes forbid asking for routine per-pipeline or per-batch permission within the authorized campaign. An application is never modified merely by installing/upgrading the Plugin. Explicitly **start** the worker in an authorized repository.

## Startup and control

From this Plugin's source or installed Skill directory, invoke its bundled `scripts/campaign.py` using an existing application repository path:

```bash
# Choose exactly one initialization mode; do this once for a new campaign.
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app init --mode batch20
# Or: init --mode continuous

# Runs while the local Codex CLI worker process remains alive.
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app run --detach

# Status and safe control in a separate terminal; requires no new model turn.
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app status
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app stop
# For an emergency, stop --immediate (interrupts current Codex subprocess).

# After a 20-pipeline pause or safety review:
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app resume
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /path/to/science-app run --detach
```

Only run on the user's own computer where `codex` CLI is installed/authenticated; CLI availability and background execution must be confirmed locally. `--detach` starts a **local OS process**, not a ChatGPT scheduled task. It ends if the host shuts down or the process dies; resume safely from persistent state. Avoid upgrading this Plugin while its worker is active. See `references/CAMPAIGN_CONTRACT.md` for safety and state semantics.

## Autonomous campaign protocol

1. **Snapshot baseline:** inspect target project and its actual pipeline/registry baseline, protected Owner data, library counts, results archive and git status. Work on an isolated branch. Run preflight disk and budget checks. Do not claim baseline counts are current without reading them.
2. **One-time landscape:** first Codex research Goal inspects current portfolios, existing scientific dossiers, methods, applicable real public datasets, licensing and priorities, and writes a reusable shortlist. Treat shortlist entries as *research candidates*, **not** already-validated pipelines or `BUILD_READY` dossiers. A detailed research dossier still observes the pipeline-research Skill's maximum eight candidates and up-to-three-builds gate. In later iterations, do only a targeted evidence refresh for a selected candidate or uncovered gap; no full repeated research.
3. **Iterative bounded builds:** select one queued candidate; prefer validated reference reuse and zero-new-code composition; otherwise introduce independently reusable tools. Route one candidate through `scientific-studio-orchestrator`, `scientific-workflow-composition`, `bioinformatics-tool-integration`, `scientific-validation`, `scientific-workbench-ux`, `scientific-data-lifecycle` and release QA. No child Goal may recursively start a campaign.
4. **Independent QA:** the local supervisor calls Codex again with a *read-only* QA pass after a build. It requires science, Manual GUI, regression and Results-Only evidence, plus a retained [reference acceptance receipt](references/REFERENCE_ACCEPTANCE.md) for the independently verified shared-engine run, registered reusable capabilities and executable configuration. **Static receipt presence is not empirical proof**; the QA must read and challenge real execution and scope. Reject or defer gaps. The supervisor does not claim universal science verification.
5. **Atomic checkpoint after each candidate:** the script holds one active pipeline at a time, records candidate ID, retries, status and evidence references, counts each independently accepted new pipeline once, and persists a compact journal. Resume does not re-run accepted candidates.
6. **Avoid waste:** one Codex subprocess per bounded build plus an independent QA pass; avoid overlapping agents, duplicate downloads, repeated landscape analysis, repeated full regression and long textual handoffs. Reuse cached evidence and Tool Registry. Run focused regressions each pipeline and a full regression at periodic milestones.
7. **Storage / resource gate:** default minimum 30 GiB free **plus** a 12 GiB scratch reserve before a new Codex call; one storage-intensive run at a time. Keep app-owned test cleanup guarded by `scientific-data-lifecycle`. Never delete or alter Owner originals, shared reference assets or unrelated repositories.
8. **Pause safely:** explicit STOP, twenty validations in `batch20`, disk budget, daily call budget, no evidence-ready candidates, unrecoverable CLI errors or unsafe scientific uncertainty. NEVER override protection barriers, auto-merge `main`, deploy, buy cloud services or expand data privileges to keep the loop running.

## Behavior and claims

The Plugin provides a **real opt-in local CLI supervisor** but cannot itself keep Codex running on a powered-off Mac or silently persist a ChatGPT session. The local Codex CLI is a separate prerequisite. The supervisor records two kinds of evidence: structural file presence (machine checked) and science/GUI/QA assessments (Codex reviewed); the latter still require actual product-level verification. Do not report a milestone from JSON checks alone.

The default campaign may run many sequential Codex calls and consume substantial tokens. `--daily-call-limit` (80 default), `--timeout-minutes`, `--disk-floor-gb` and `--scratch-budget-gb` are explicit safety budgets; consult `references/CAMPAIGN_CONTRACT.md`. It does not have reliable model token/currency accounting unless the local environment supplies real usage data. A budget pause is not an instruction to silently reset limits.

## Deliverables

The worker persists `.development/bioinformatics-studio/continuous-campaign/` under the authorized project: `state.json` (single source of truth), stop/lock controls, `events.jsonl`, per-iteration output, compact evidence references and `supervisor.log`. Every 20 accepted new pipelines produce a milestone. Keep scientific acceptance levels and limitations traceable; never count an existing reused pipeline as newly developed.

**Important:** Do not use this skill to circumvent the per-child-Goal research limits of `bioinformatics-pipeline-research` or the scientific execution/QA gates of `scientific-studio-orchestrator`. This is a campaign above those Goals, not a replacement.

## Reference Results-Only acceptance

The supervisor records a distinct build slot for each candidate. Follow the [reference storage contract](../scientific-data-lifecycle/references/REFERENCE_STORAGE_CONTRACT.md) during builds and independent QA. An incomplete archive, active run, untracked file or failed reopen holds the current candidate in `STORAGE_ACCEPTANCE_PENDING`. Missing shared-engine, science, registration or reproducibility evidence holds the candidate in `REFERENCE_ACCEPTANCE_PENDING`. Resume the saved candidate after verifying and correcting the issue. Previously accepted campaign checkpoints remain readable.

## Evidence-driven campaign QA

New campaign slots use edrp-journal.json and the saved QA receipt. Assign functional defects to implementation and test owners. Assign analytical or reproducibility disputes to an independent appropriate specialist. Bind real tests and inputs to the archived candidate. An accepted QA flag cannot authorize storage while mandatory findings are open. Preserve existing STOP and owner controls.
