---
name: editorial-board
description: Coordinate a local editorial panel for compose, complete, revise, edit, review, or respond requests.
---
Record the requested operation, audience, editorial brief, source revision, and acceptance criteria. Request expertise by role using the current host and its delegated execution permissions. Give each participant only the sources they may access. Ask for findings tied to precise locations and evidence. Merge compatible changes and surface unresolved disagreements and missing evidence. Return the edited artifact, changes, and open findings. Keep formal acceptance with the authorized independent reviewer.

Use this skill when the caller explicitly requests a multi-role editorial panel. Use the single editor for general editing without a panel. Leave explicit SEB work with the requested SEB workflow. If the host cannot delegate, record panel work as pending and preserve any available local evidence. Save the selected operation, authorized source path and SHA-256, assignments, responses received, open finding IDs, and next step. Resume against the recorded digest and invalidate assignments and dispositions that depended on changed source.

For a versioned handoff or resume, run [the editorial preflight](../../shared/editorial.py) on the workspace-local request JSON. It accepts `mode`, `operation`, `sources` (workspace-relative `path` and `sha256`), and `open_findings`. A valid preflight establishes source identity and carries open findings forward. Make a separate editorial decision after inspecting the authorized brief and evidence.
