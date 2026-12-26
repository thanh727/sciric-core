---
name: powerpoint-production
description: "Create, refine, selectively update, render and validate editable academic PowerPoint decks, preserving original presentations and scientific asset references."
---

# PowerPoint Production

For a standalone PowerPoint visual refresh, follow [DECORATE](../../standards/decorate.md). Use the existing PPTX package as the editing boundary. Read `../../standards/APS-v0.md` and `../../standards/workflow.md`. For CREATE, use `aps.py build` with a slide specification and validated assets. For REFINE use [native refinement](../../standards/refine.md) to inspect the existing deck, patch approved text or notes, reorder slides and write a verified copy. Render the result and review fit and unsupported objects before delivery. For UPDATE use `aps.py replace` for a simple uncropped raster picture with the same aspect ratio and compatible physical dimensions; it must use a registered verified replacement. Never overwrite the original.

For [institutional production](../../standards/context-and-institution.md), use the confirmed profile and exact native layout. Verify protected package parts and actual rendered geometry after production. Retain approved existing branding in DECORATE and selective UPDATE. Use native PowerPoint when required template behavior is unsupported.

Run `aps.py validate` and `aps.py render`; inspect every rendered slide and correct severe problems. Check readability, consistency, visual balance, source fidelity and narrative. Validation is a technical gate, not a substitute for visual review. Record unverified assets, fonts, unsupported elements and environment differences. Do not mark visual QA passed without seeing the rendered slides. Deliver the deck and concise handoff with local manifest paths; do not transmit research data without permission.

When no renderer or required dependency is installed, report the gap and provide setup instructions instead of claiming QA or Codex installation succeeded.

Read `../../standards/academic-review.md`. Run the strict review with evidence from the exact render. Resolve blocking findings, visually inspect every slide, and record any open PowerPoint accessibility or projection checks.

For accessibility, check the native title on every slide and inspect reading order in Microsoft PowerPoint after export. Use raster-audit with the document languages and intended display height to flag small labels inside pictures; then inspect those labels visually. If an approved image must remain intact, carry its essential interpretation in native slide text and supply a descriptive alternative.

For CREATE or substantive REFINE, use the [Presenter Script workflow](../../standards/presenter.md). Bind the script to the final deck and its delivery states, embed the script while retaining source notes, and deliver the readable script and estimated timing plan. In DECORATE retain notes unless the user requests speech.

For scientific animation, apply the [Visual Delivery Plan](../../standards/visual-delivery.md) to a copy of the exact approved deck. Check the native click sequence and document support for each effect separately from the narrated video.

For a Director-led deck, preserve the request-bound order, grouping, physical slide count and institutional rules in the actual PPTX, including native refinements. Carry the bound requirements into the Presenter Script and review.
