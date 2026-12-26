---
name: presentation-personalization
description: "Inspect existing PowerPoint presentations, infer candidate typography, color and layout preferences, and create user-approved academic presentation profiles."
---

# Presentation Personalization

Read `../../standards/APS-v0.md` and `../../standards/workflow.md`. Run `python ../../tools/aps.py inspect --deck <pptx> --out <report.json>` and `profile --deck <pptx> ...` using absolute paths resolved from this skill directory.

Review the rendered sequence as well as the explicit formatting inventory. Read authorized reference decks for how they use hierarchy, pacing, restraint and emphasis. Translate those choices into the new deck’s design system without copying layouts. Do not assume theme-inherited values have been resolved or that a single deck represents personal style. Distinguish organization/conference constraints, speaker preference and design defects. The extractor produces a candidate, not an approved profile.

Use [institutional template inspection](../../standards/context-and-institution.md) for approved PPTX or POTX materials. Separate required institutional rules from editable details and personal preference. Use the original approved layouts and pin their asset fingerprints. Verify event applicability on reuse.

Derive font family, role-specific sizes, semantic colors, figure conventions, spacing, and narrative preferences. Preserve explicit preferences. For routine choices within a delegated assignment, use a suitable built-in or validated job-local profile and record the design decision. Consult the Owner when a material requirement or authorization is unresolved. When the Owner supplies an approved before/after pair, record which changes improved an audience task and why. Separate a scientific correction, an event-specific constraint, a project design choice and a durable preference. Apply project choices only to the current profile. Store a durable preference only when the Owner explicitly approves learning it. Confirm fonts exist locally or report substitution and select an approved alternative.

Save the chosen profile as JSON in the authorized workspace. Use it for both figure/table generation and PowerPoint. Keep the deck identity and [scientific role colors](../../standards/focus-and-visual-identity.md) explicit. Compare how the same figures, labels and summary read under the selected identity.

For a standalone deck, use [DECORATE](../../standards/decorate.md). Treat the deck-derived palette as a working profile for that copy. Preserve branding and any documented style preference.
