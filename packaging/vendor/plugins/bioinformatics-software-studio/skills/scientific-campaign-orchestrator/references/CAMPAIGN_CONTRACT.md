# Scientific Campaign Contract v1

## Execution environments and permissions

The supervisor is a **Python standard-library local process** started only at Owner direction, using the separately installed/authenticated `codex` CLI. It invokes `codex --ask-for-approval never exec` with `--sandbox workspace-write` for scoped research/build and `--sandbox read-only` for an independent QA pass, plus schema-constrained `--output-last-message` JSON. The provider may decline requests that need network access, additional filesystem permissions or credentials; treat that as a blocker, do not weaken sandbox/approval settings.

A long-running local worker requires the Mac to remain running and access to the chosen CLI. `--detach` only detaches a local process from the terminal. It is not a ChatGPT background task, scheduler, cron job or automatic boot service. An interrupted/terminated process can resume from `state.json` after investigation.

## Campaign persistence

State lives inside the explicitly chosen project at `.development/bioinformatics-studio/continuous-campaign/state.json`. It includes immutable project path, campaign ID, operating mode, cycle, unique completed candidate IDs, queued/deferred/in-progress candidates, evidence references, budgets, Codex call count and errors. The runner atomically replaces state when advancing. `events.jsonl` is append-only trace; partial interrupted work is kept in per-run directories.

Candidate states: `QUEUED` -> `IN_PROGRESS(BUILD)` -> `IN_PROGRESS(QA)` -> `VALIDATED` or `DEFERRED`. A failed Codex call pauses the campaign, retaining active phase so it can inspect and continue existing work after `resume`. An advisory lease excludes concurrent workers and is held by the Codex child guard until its subprocess exits. If the supervisor dies, the guard terminates its own process group. Resume refuses during that cleanup and can recover the persisted step once the lease is released.

`batch20` stops on **20 newly validated candidate IDs since last resume from milestone**. It counts neither rejected scientific results nor existing reference reuse. `continuous` does not stop at 20 but records milestone events. STOP is a file-backed control independent of the running Codex model. A normal stop is graceful after current Codex work unit (and records its checkpoint); `stop --immediate` interrupts the active subprocess and may leave partial app changes, so inspect before resuming.

## Campaign research strategy

One global landscape selection with cached citations and capability gaps, then small candidate-specific dossier/benchmark verification. Initial shortlist is **not** a preauthorization or `BUILD_READY` proof. Subsequent shortage triggers a targeted gap refresh only; if no credible evidence-ready candidates exist, pause rather than repeatedly research or hallucinate. Each child research Goal remains within 8 candidate dossiers, and child implementation Goal within 1–3 builds (campaign supervisor uses 1 per build call).

## Evidence gates and verification scope

Before a new pipeline is counted, a build must return actual file paths under the project containing nonempty evidence for: `scientific`, `manual_gui`, `regression`, `archive`. A distinct read-only Codex QA call must explicitly review these artifacts and return `ACCEPT` with the same file paths. The script verifies paths and status but **cannot scientifically authenticate file contents**. Scientific acceptance is limited to what the real benchmark and independent reviewer substantively establish. Trace scientific limitations; do not use the count to claim universal validity.

Accepted pipelines must be new, available through Manual Mode, built on the shared Scientific Harness and designed around reusable capabilities where possible. A composition-only candidate does not count as a new reference pipeline unless its workflow is genuinely new, packaged and validated for a distinct use case. Engineering acceptance cannot be substituted for independent real-data science acceptance.

## Safety budgets

Defaults: reserve 30 GiB free disk floor plus 12 GiB for anticipated scratch before invoking each Codex call; 80 Codex calls per UTC day; 240-minute maximum per Codex call; at most two build/QA attempts per candidate. Explicit init-time settings may adjust these. The daily call budget is **not a guaranteed financial or token cap**: actual tokens/prices vary, and model usage must be read from official run receipts when available. Never invent token counts. One active pipeline process is enforced.

STOP, low disk, exhausted daily calls, CLI access failure, uncertain data permissions, scientific blockers and no candidates all cause safe pause; they do not authorize raw-data deletion, provider permission escalation, git `main` merges or paid resource provisioning. Owner project files are never automatically deleted by the supervisor.

## Commands

The script path in an installed local Plugin is `skills/scientific-campaign-orchestrator/scripts/campaign.py` relative to Plugin root.

```
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project init --mode batch20
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project init --mode continuous
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project run --detach
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project status
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project stop
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project stop --immediate
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project resume
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py --project /absolute/project run --detach
```

Initialize once. For `batch20`, `resume` clears the milestone and increments the cycle; for `continuous`, resume continues the same campaign after a STOP or a safe pause. Never `init` again over an existing campaign. Use `status` and inspect `supervisor.log` for an already-started worker; close active Codex/plugin-upgrade sessions before upgrading the Plugin. The controller cannot diagnose App UI on a machine it does not run on.
