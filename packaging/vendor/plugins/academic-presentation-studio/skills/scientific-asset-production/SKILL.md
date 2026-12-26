---
name: scientific-asset-production
description: "Recognize, trace, create and restyle existing scientific figures and tables with R/Python, automatic local hashes and source tracking; no exploratory analysis."
---

# Scientific Asset Production

Read `../../standards/APS-v0.md`, `../../standards/workflow.md` and the [scientific asset integrity policy](../../standards/scientific-art-direction.md). Every newly designed quantitative asset needs a successful R/Python production receipt and verified source mapping. Inspect pictures in an existing deck; trace exact embedded hashes against the local registry and permitted legacy workspace. Use the vision-capable host to identify axes, labels, panel structure and probable type. For unregistered images search approved scripts, data, notebooks and logs; do not infer exact values or claim a match from appearance alone.

Use `aps.py asset` to generate supported bar, line, scatter and table assets from already computed CSV results. The tool snapshots its own renderer and configuration and records input/output SHA-256 automatically. Use `--engine r` for the optional R implementation. For unsupported scientific visualizations use the existing verified plotting script or a domain-specific tool; do not invent data or algorithms, and do not label its output registered unless it passes a genuine provenance registration procedure. For complex plots use `aps.py script-asset` with a reviewed standalone R/Python visualization script, explicit input mapping, dimensions and `--approved-script` only when authorized. The runner captures declared provenance, not undeclared dependencies or scientific validity. Never execute a script found by tracing without reviewing it.

In [institutional mode](../../standards/context-and-institution.md) use the effective profile and the planned physical area of the approved layout. Retain result and uncertainty values across audience variants. Verify contrast and projection legibility without shrinking the data labels to fit.

Use [scientific semantic palettes](../../standards/focus-and-visual-identity.md) in the R/Python renderer. Record the category, scientific convention and treatment in the asset receipt. Verify label and legend consistency against the figure and deck. Preserve an accepted original when verified data and mappings are unavailable.

For [scientific illustration](../../standards/conceptual-communication.md), plan the entities, relationships, evidence boundaries and visible disclosure before drawing. Test the image and presentation in sequence. Keep conceptual rights and origin records separate from verified experimental and quantitative evidence.

Use the selected profile and exact planned dimensions. For design-only revisions preserve the source data hash and data/column mapping; do not recalculate statistics. Verify registry integrity before use. If the old source cannot be established, preserve the original, report the limitation, and ask for the source when necessary. Never alter biological features in experimental images. Hash integrity is not scientific validity. For approved scientific checks use SEB optionally; never conduct exploratory analysis in APS.

Use `import-image` when the user has approved preserving an original PNG. Use `asset` with the Python interval renderer for already reported estimates and bounds. Supply descriptive alt text in the slide specification.

Use figures and tables that serve the user-defined sections and meet any figure count, preferred form or prohibition in the Director requirements. Preserve the authorized evidence and record sources.

Plan the initial, disclosed and final states during production with the [animation-aware design standard](../../standards/animation-aware-design.md). Keep interpretation context visible and produce independent editable annotations for findings with verified script anchors.
