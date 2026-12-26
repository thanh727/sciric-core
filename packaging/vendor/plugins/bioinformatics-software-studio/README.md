# Bioinformatics Software Studio — Plugin v0.6.2 Open Beta

A **portable, skills-first Plugin** for long-term scientific software development across repositories. The plugin works with user-selected repositories. Scientific software and datasets are separate inputs.

## Open Beta installation

The plugin ships 13 skills and local validation scripts. Use native Codex
with local marketplace support and Python 3.11 or later on macOS. Windows
native and Linux have not been verified. Each scientific tool and dataset is
installed and licensed separately by its user. The packaged examples use
synthetic metadata.

Verify the release ZIP checksum and extract it into a permanent directory.
From that directory, run `codex plugin marketplace add .` and
`codex plugin add bioinformatics-software-studio@bss-open-beta`.
Restart Codex and inspect the available skills. For update or rollback, stop
any active worker, retain the original release directory and data, and
replace the marketplace registration with the selected version. Uninstall
through `codex plugin remove bioinformatics-software-studio@bss-open-beta`.
The source also retains explicit personal/repository marketplace scripts.

Use `python3 -B -m unittest discover -s tests -v` for the offline suite.
Report defects with a synthetic fixture and the plugin/Codex versions.
The first-party package uses the [MIT License](LICENSE).

## Thirteen bundled skills

| Skill | Responsibility |
|---|---|
| `scientific-studio-orchestrator` | From one owner goal to one verifiable handoff; task routing and durable checkpoints |
| `scientific-campaign-orchestrator` | Opt-in persistent local Codex CLI worker: research once, sequential build + QA, STOP/resume, pause every 20 new verified pipelines or continue until STOP |
| `bioinformatics-pipeline-research` | Research established methods, rank Manual reference workflow gaps and reusable capability gaps independently, and select a finite evidence-ready batch |
| `scientific-workflow-composition` | Validated-reference-first reuse, applicability checks, typed graph composition and zero-new-code proof requirements |
| `scientific-product-blueprint` | Scientific requirements, datasets, acceptance contract and study design |
| `bioinformatics-tool-integration` | Reusable tool contracts, adapters, shared harness, workflow integration |
| `scientific-workbench-ux` | Manual-first, transparent scientific blocks, researcher usability |
| `scientific-validation` | Methodological QA, independent benchmarks, provenance and interpretation |
| `novice-usability-lab` | Simulated non-coding student usability panel against real GUI |
| `scientific-release-qa` | Non-destructive regression, evidence integrity and owner-ready release |
| `bioinformatics-maintenance` | Tool/database updates, migrations, security, compatibility and repair |
| `studio-plugin-maintenance` | Plugin versioning, skill improvements, regression and package publishing |
| `scientific-data-lifecycle` | Archive validated studies as results-only; plan safe pruning of managed raw/scratch while preserving metadata, viewers, exports and provenance |

## Continuous scientific pipeline campaigns (v0.5.0)

**Opt-in, not installed-and-running.** `scientific-campaign-orchestrator` adds a real local supervisor for multiple bounded science Goals with durable research backlog and checkpoint state, one pipeline per build, independent QA and periodic full regression. It does not turn ChatGPT into a background task. The local Codex CLI must be installed and authenticated, the Mac must remain running, and the Owner must explicitly start the worker.

Choose one of two modes when initializing an **existing** science application repository:

```bash
# From the installed Plugin root (or checked-out source)
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project init --mode batch20
# Alternative for no fixed milestone pause: init --mode continuous

# Start the continuous local Codex subprocess worker.
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project run --detach

# In another terminal, issue STOP without entering a new AI chat.
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project stop
# For urgent interruption: stop --immediate

# Inspect, then after a 20-pipeline review or safety pause:
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project status
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project resume
python3 skills/scientific-campaign-orchestrator/scripts/campaign.py \
  --project /path/to/science-project run --detach
```

`batch20` (default) pauses after **20 newly built, independently QA-accepted** pipelines per cycle; failed/deferred/reused pipelines do not count. `continuous` emits 20-pipeline milestones but continues **until STOP or a safety pause**. Existing `bioinformatics-pipeline-research` dossier and individual build limits remain intact because the campaign chains multiple **separately bounded** Goals. The persistent backlog prevents repeating the entire literature search on every pipeline; targeted evidence refreshes still occur as needed. The initial shortlist is *not* accepted as science-ready merely because it is on the list.

The supervisor defaults to a 30 GiB free disk floor plus a 12 GiB planned scratch reserve, 80 Codex calls per UTC day, one active pipeline and a 240-minute timeout per child call. These are adjustable at `init`. They **do not enforce a monetary/token ceiling**; significant model usage is possible. Low disk, missing source permissions, unacceptable science evidence, exhausted call budgets and missing candidates cause a safe pause rather than repeated wasted work. Scientific validation/GUI receipts must be inspected; a unit test or existing JSON is insufficient proof.

No automatic plugin installation, remote deployment, main merge, deletion of Owner data, or unlimited external spend is authorized. State lives at `.development/bioinformatics-studio/continuous-campaign/` inside the chosen project. For detailed control and interrupted-run recovery see `skills/scientific-campaign-orchestrator/references/CAMPAIGN_CONTRACT.md`.

## Dual-track pipeline engineering (v0.4.0)

**Two first-class goals:** (1) a comprehensive, fully usable and scientifically validated **Manual Pipeline Library**, and (2) a rich **Scientific Tool Registry** with independently reusable, typed and scientifically scoped capabilities. These objectives are independently reported and verified; a reference pipeline is a versioned recipe executed by the **same shared harness** as a new user-defined graph.

The new `scientific-workflow-composition` Skill applies `REUSE_REFERENCE` -> `ADAPT_REFERENCE` -> `COMPOSE_EXISTING` -> `RESEARCH_MISSING`. Selection uses Scientific Applicability Profiles, not name similarity; adapted/composed workflows reset validation. The packaged offline validator rejects inconsistent references, incompatible typed ports, unbound inputs, graph cycles, unsupported contexts and unsafe validation inheritance. It does **not** prove biological validity, live tool access, or a zero-source-change claim:

```bash
python3 skills/scientific-workflow-composition/scripts/validate_composition.py \
  skills/scientific-workflow-composition/assets/composition_plan.example.json
```

To validate an independent scoped coverage report, run `python3 skills/scientific-workflow-composition/scripts/validate_coverage.py /path/to/coverage_ledger.json`. The example is **synthetic**, not a real validated pipeline. See `references/COMPOSITION_CONTRACT.md` inside the Skill. Real acceptance additionally requires GUI execution with optional AI off, real permitted data, independent science, source-diff evidence for zero-new-code claims, regression and a results-only archive.

Research dossiers can now use `goal.strategy_version=DUAL_TRACK_V1` and per-candidate `expansion` fields; older v0.3 dossiers remain valid. See `skills/bioinformatics-pipeline-research/references/RESEARCH_CONTRACT.md`.

## Research-driven pipeline expansion (v0.3.0)

Use `bioinformatics-pipeline-research` when the owner wants Codex to **discover, compare, prioritize and optionally build** missing bioinformatics pipelines. It inventories existing Scientific Harness capabilities, investigates directly inspected publications/tool manuals, checks real public benchmark datasets and licenses, compares alternative methods and ranks candidate workflows by researcher value, reusable capability potential, evidence readiness, feasibility and storage cost.

Run in either `DISCOVERY_ONLY` (research and shortlist only) or `DISCOVER_AND_BUILD` (hand off **at most 1–3 explicitly scoped `BUILD_READY` candidates** to the orchestrator for real engineering, scientific validation, UI and results-only archiving). A research dossier does not establish scientific correctness; real execution and independent validation still apply. Research must have source access; offline/uncertain evidence is marked as such.

Research dossier guard (read-only):

```bash
python3 skills/bioinformatics-pipeline-research/scripts/validate_research.py /path/to/research_manifest.json
```

The validator checks traceability and finite selection, not whether citations or claims are true. See `skills/bioinformatics-pipeline-research/references/RESEARCH_CONTRACT.md`. No campaign is started automatically by the research Skill; explicit local campaigns can chain bounded Goals while the worker runs.

## Results-only scientific study archiving (v0.2.0)

Use `scientific-data-lifecycle` after successful analysis and scientific/GUI acceptance. Keep small final results, metadata and interactive-viewer dependencies; safely prune app-owned, unreferenced example/test raw copies and intermediates **only after independent reopen/export verification**. User-owned inputs require explicit archive consent. Read `skills/scientific-data-lifecycle/references/ARCHIVE_CONTRACT.md` and run the optional read-only guard:

```bash
python3 skills/scientific-data-lifecycle/scripts/validate_archive.py /path/to/archive-manifest.json
```

The guard produces a deletion *plan*, never deletes files, and does not prove scientific correctness. Each research application must implement guarded deletion plus post-cleanup revalidation. Preserving results does not guarantee rerun reproducibility after raw files are removed.

## Capability-driven reference acceptance (v0.5.3)

The supervisor requires an executed shared-engine workflow, retained configuration and trace, registered capability descriptors for the tools actually used, and independent science and preservation checks. It binds that review to the Results-Only archive and waits for the existing guarded storage receipt before advancing. [Reference acceptance contract](skills/scientific-campaign-orchestrator/references/REFERENCE_ACCEPTANCE.md)

## Reference build storage acceptance (v0.5.2)

The campaign supervisor creates a private build slot for each new candidate. Record disposable artifacts with the slot allocator, then seal them after writing. A separate Results-Only archive must retain the report, viewer, scientific outputs, export and input/workflow provenance. Independent QA must reopen it with the build inputs unavailable and confirm there are no active runs or remaining references. Only then can the supervisor remove the recorded files and count the candidate.

`STORAGE_ACCEPTANCE_PENDING` keeps the current candidate and its evidence available for review. The cleanup journal supports restart after interruption. Existing project data and historical campaign checkpoints remain in place. Unrecorded legacy data cannot be admitted through the ledger allocator.

[Reference storage contract](skills/scientific-data-lifecycle/references/REFERENCE_STORAGE_CONTRACT.md)

## Scope

The Plugin teaches agents **how to execute workflows using tools the environment already makes available**. It does not contain bioinformatics binaries, sequencing databases, an MCP server, remote compute, or credentials. Optional Codex multi-agent templates are under `templates/codex-agents/`; actual agent availability depends on local Codex support and separate user-approved installation.

## Local installation and testing

Use the explicit non-destructive installer (dry-run by default):

```bash
python3 scripts/install_local_plugin.py --scope personal
python3 scripts/install_local_plugin.py --scope personal --apply
```

For a repository marketplace:

```bash
python3 scripts/install_local_plugin.py --scope repo --repo /path/to/research-repo
python3 scripts/install_local_plugin.py --scope repo --repo /path/to/research-repo --apply
```

It refuses to overwrite an existing installed plugin and only appends a marketplace entry when safe. It does **not** install Codex agent templates unless requested separately:

```bash
python3 scripts/install_codex_agents.py --scope repo --repo /path/to/research-repo
python3 scripts/install_codex_agents.py --scope repo --repo /path/to/research-repo --apply
```

Restart the client and confirm the Plugin is discoverable. For later upgrades, first bump the package version and verify changelog/tests. Then, **with Codex sessions stopped**, use the explicit backup-first upgrade flow:

```bash
python3 scripts/upgrade_local_plugin.py --scope personal
python3 scripts/upgrade_local_plugin.py --scope personal --apply
```

It refuses same-version or downgrade operations, keeps the previous plugin directory as a timestamped backup, and does not touch agent profiles or research repositories. Never run the initial installer over an existing installation.

For the v0.6.1 upgrade, use the verified `v0.6.1` tag or its checksummed package. Finish or stop any worker using the installed plugin before applying the upgrade. Review the dry-run destination and backup, then start a fresh Codex client to load the updated Skills. Updating the Git checkout alone does not update the installed plugin.

To test artifact structure:

```bash
python3 scripts/validate_plugin.py .
python3 -m unittest discover -s tests -v
python3 scripts/package_plugin.py . --output-dir ./dist
```

## Example requests

- `Use scientific-campaign-orchestrator to start a locally authorized campaign, develop one pipeline at a time, and pause every 20 new QA-accepted pipelines or on STOP.`
- `Use scientific-workflow-composition to find an applicable validated reference first; otherwise compose a novel workflow from registered capabilities without a new adapter, then verify scientific validity through the shared harness.`
- `Use bioinformatics-pipeline-research to survey up to five established human omics pipelines, then select and develop at most one research-ready pipeline with real public data, independent validation and results-only storage.`
- `Use scientific-studio-orchestrator to implement a bacterial genome annotation tool in this repository, with no intermediate micro-approvals and one final report.`
- `Use novice-usability-lab to evaluate this scientific application with five simulated biology undergraduates. Review only; do not edit code.`
- `Use bioinformatics-maintenance to upgrade the pinned aligner and its reference database with rollback, scientific regression and project data preservation.`
- `Use studio-plugin-maintenance to propose, test and package an update to this Plugin without dropping existing skills.`
- `Use scientific-data-lifecycle to archive validated example studies as results-only without losing scientific reports or Owner research inputs.`

## Limitations and ownership

- Canonical source is version-controlled in GitHub. Installing or upgrading on a Mac remains a separate explicit, user-controlled action; repository checkout alone does not activate the Plugin.
- Automated simulated student sessions are not real human beta testing.
- Structural release tests do not prove scientific correctness; independent domain-level evidence is still required.
- No implicit background continuation from a closed ChatGPT conversation. An explicitly launched **local Codex CLI supervisor** can continue while that process/host runs, and checkpoints support safe resume after interruptions.
- Initial `developerName` is provisional for private local development; replace with the verified publisher identity before public submission.

See `MAINTENANCE.md`, `SECURITY.md`, and `CHANGELOG.md`.
