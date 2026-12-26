---
name: novice-usability-lab
description: "Conduct an evidence-backed, five-person AI-simulated undergraduate usability evaluation of a bioinformatics or scientific application. Use before owner acceptance, after GUI changes, or when investigating confusing workflows for noncoding biology students. Run independent browser-only novice journeys, preserve user data, and deliver actionable reviews and an engineering remediation backlog; do not represent simulated participants as real humans."
---

# Novice Usability Lab

**Five distinct AI-simulated noncoding biology undergraduates; five scientific tasks; one independent review each.** Do not invent human feedback, user interactions or scientific results.

## Protocol

1. Identify the current app, GUI URL, workflow library and five appropriately diverse scientific tasks. They may use any scientific domain; never assume AMBP, fixed pipeline IDs, or a fixed localhost port.
2. Verify a separate, disposable **test copy** of the application project storage, including dependencies needed to reopen saved results. If isolation is impossible, do read-only navigation only; block state-changing tests.
3. Freeze the app version, dataset and task cards. Cards contain biological goals, permitted input file locations and intended outputs, **not UI instructions, hidden commands or expected answer keys**.
4. Run five independent reviewer contexts when possible. Each simulated student knows basic domain theory but no programming and must use only visible buttons, menus, inputs, help and results. A browser automation driver may move the cursor but must not call hidden APIs as a shortcut. No terminal/source inspection by the reviewer.
5. Observe discover → create → import → configure → execute → interpret → export → save/reopen. Record actual steps, screenshots, errors, no-help dead ends, time/effort when measurable and scientific uncertainty. Failed actions are evidence; do not take over as an expert.
6. Seal five independent **simulated first-person** reviews before investigating code or backend logs. Distinguish `OBSERVED`, `INFERRED`, `NOT_TESTED`; outcomes `PASS`, `PARTIAL`, `FAIL`, `BLOCKED`, `NOT_TESTED`.
7. Synthesize one prioritized developer backlog with severity `P0` data/scientific integrity, `P1` core task blocker, `P2` major friction, `P3` polish. Include reproduction steps, evidence, proposed fixes and acceptance criteria.
8. Verify active user project storage was unchanged. Run `scripts/validate_panel.py <report-dir>` to check report structure and honesty labels; report its limitations explicitly.

## Output

Write five files `reviews/U01.md` ... `reviews/U05.md`, `01_OWNER_SUMMARY_VI.md`, `02_CONSOLIDATED_FINDINGS_VI.md`, `03_CODEX_REMEDIATION_BACKLOG_EN.md`, `04_INTEGRITY_POSTFLIGHT.md`, `panel_manifest.json`, `findings.csv`, and `evidence/` under a new non-destructive dated report folder.

Do not modify application source while collecting baseline usability evidence. A later remediation task can use `scientific-workbench-ux` and `scientific-release-qa`.

Read `references/PANEL_CONTRACT.md` before testing; use its manifest requirements and independent-review safeguards.
