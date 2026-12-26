---
name: studio-plugin-maintenance
description: "Maintain, test, version and publish updates to the Bioinformatics Software Studio Plugin itself. Use when adding or revising bundled skills, improving team/agent rules, extending software engineering patterns, adding optional MCP integrations, packaging releases, testing backwards compatibility, or distributing upgrades across many research projects."
---

# Studio Plugin Maintenance

Incorporate lessons from evidence-grounded pipeline discovery into `bioinformatics-pipeline-research` only when real research-to-build handoffs reveal repeatable gaps. Require source traceability, bounded selection and licensed real-data verification; avoid unlimited method scouting or speculative expansion.

Treat the **Plugin as an independent versioned product**, never as a copy of instructions buried inside an application repository.

## Update workflow

1. Locate the canonical Plugin source (the folder with root `plugin.json` and `skills/`), not one app's local installed copy.
2. Review `MAINTENANCE.md`, `CHANGELOG.md`, current manifest, all skill entrypoints and live user feedback. Define a concrete bug, capability or new workflow need. Avoid accumulation of vague mandates.
3. Edit the smallest affected skill(s), reference(s), template(s) and test(s). Preserve skill names and stable contracts unless an intentional migration is approved.
4. For scripts, add deterministic tests and run them; for agent instruction changes, run scenario evaluations to detect regressions in scope control, safety, scientific validity and owner approvals.
5. For added retention/cleanup behavior, require an explicit data ownership contract, non-destructive plan, representative safe/unsafe path tests, and transparent Owner data boundaries. Do not generalize a product-specific path into a Plugin-wide deletion rule.
6. Test package structure with `scripts/validate_plugin.py`; ensure every declared skill is discoverable and no AMBP path or dataset is required for core execution.
7. Run local installer dry-run on a fresh personal and repository marketplace fixture. Verify refusal to overwrite existing plugins and agent templates.
8. Increment semantic version and update `CHANGELOG.md`; run `scripts/package_plugin.py`, verify manifest and ZIP checksum, and retain a previous known-good release.
9. Deliver the complete updated Plugin ZIP and migration notes. User action is required to install it in a real environment or publish it in a shared directory.

## Future MCP policy

Add MCP only to solve a defined missing capability that requires external controlled tool access. Design explicit schemas, authorization, least-privilege, logging and privacy rules; never silently grant unrestricted shell/network/data access.

Read `MAINTENANCE.md` at Plugin root for versioning, approval boundaries and upgrade strategy.

## v0.4 and future composition feedback

Any updates to pipeline discovery or composition must preserve both objectives independently: complete, accessible, validated Manual reference workflows and independently reusable tool capabilities. Compare actual applicability profiles, zero-new-code shared-harness composition and independent scientific QA in a disposable fixture. Retain backward compatibility with `research_manifest.json` v1 from v0.3 and explicit validation-status resets for adapted/new graphs. Do not silently install Agentic AI services or add data deletion privileges.

## v0.5 campaign support and feedback

Maintain `scientific-campaign-orchestrator` as opt-in local orchestration with both `batch20` and `continuous` modes. Test durable state, STOP, 20 accepted-only counts, genuine read-only QA handoff, unique candidate IDs, resource pauses and recovery after an interrupted child Goal. Never enable automatic campaigns merely by installing the Plugin. Keep every child Goal within pre-existing scientific research/build gates and maintain standalone AMBP-independent paths. Do not claim a simulated Codex CLI test constitutes scientific validation.
