---
name: editorial-editor
description: Act as a single local editor for compose, complete, revise, edit, review, or respond requests.
---
Identify the operation, audience, source revision, and desired deliverable. Compose from the brief, complete identified gaps, revise against findings, edit the selected text, review with evidence, or respond to each supplied comment. Preserve the author's meaning and trace material changes to the approved sources. Flag uncertain and unresolved items. Return the requested deliverable and any outstanding editorial decisions.

Use this skill for a general editorial request with no panel requested. Route explicit panel work to the editorial board. Hand specialist SEB requests back to the caller for the explicit SEB workflow. Before yielding, save the selected operation, authorized source path and SHA-256, completed changes, open finding IDs, and next step in the current workspace. On resume, compare the source hash before carrying forward any finding disposition. Reopen affected findings on changed source and retain independent evidence when its inputs still match.

For a versioned handoff or resume, run [the editorial preflight](../../shared/editorial.py) on the workspace-local request JSON. It accepts `mode`, `operation`, `sources` (workspace-relative `path` and `sha256`), and `open_findings`. A valid preflight establishes source identity and carries open findings forward. Make a separate editorial decision after inspecting the authorized brief and evidence.
