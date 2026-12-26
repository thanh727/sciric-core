# Academic review standard

Agree on the audience, duration, scientific question and source documents. Give each slide one purpose. Use a result title that states an observation or defensible interpretation, a single primary evidence display, and legible conditions needed to read that evidence. Report appropriate units, denominators, exclusions and uncertainty. Put secondary rows, technical definitions and methods detail in speaker notes or appendix when the audience can interpret the main slide without them.

Use title-sized native text for statistics via the statistic role so they remain distinct from the slide title. A starting point for projected title and body sizes is 24 and 18 points respectively. Check labels, contrast and the final font size on the target screen, with attention to the smallest characters in an imported figure. Color should have a redundant cue. Use descriptive alt text for evidence graphics, a proofing language for slide text, unique titles and a logical reading order. Set the proofing language in the deck spec, such as vi-VN. APS generates a genuine PowerPoint title placeholder for the first title block. The default reading order puts that title first, followed by the remaining blocks in their declaration order. If interpretation depends on a different sequence, provide slide-level reading_order as a list of one-based block positions, beginning with the title and covering every block exactly once. Verify it in the PowerPoint Reading Order Pane. Avoid putting a statistic or a chart between a number and its explanation. Use italics on supplied literal phrases when scientific formatting calls for it.

## Declare the slide review

In the slide spec, set language at deck level. Each slide defines review.section (main or appendix), review.kind (opening, objectives, methods, result, context or conclusion), and review.sources. For example:

    {
      "section": "main",
      "kind": "result",
      "sources": [{"source": "Synthetic report", "locator": "Table 1"}],
      "evidence": [
        {"label": "Complete pairs", "display": "9/12", "numerator": 9, "denominator": 12, "percent": "75,0"}
      ],
      "limits": ["These values describe agreement."]
    }

Include the source and specific locator in the slide speaker notes. Each result slide declares a key result and the literal native text used to communicate it. Include both the fraction and percentage on the slide when declaring a ratio. The percent field describes its displayed precision and separator. The tool checks the ratio arithmetic and whether declared literal phrases are present. It does not infer which claims are true, which limitations matter, or which denominator is correct. Check those against the results.

Register previously approved originals with import-image and keep a source locator. This preserves original PNG bytes and records the final display size. The Python interval renderer takes a precomputed CSV and a spec with kind interval, x (category), y (estimate), lower, upper and display (label) column names, explicit axis limits and the standard physical dimensions and DPI. Use percent_axis for percentage-point inputs on a 0–100 scale. Bounds are supplied by the source and never estimated by the renderer.

## Review the render

Require both [scientific integrity and creative review](scientific-art-direction.md) for new and substantive work. Read the contact sheet and inspect individual slides. Describe concrete issues, revise affected slides once, and re-review the changed evidence and presentation rhythm.

    python "$APS" validate --deck talk.pptx --profile profile.json
    python "$APS" render --deck talk.pptx --out render --evidence
    python "$APS" review --workspace WORK --deck talk.pptx --spec deck.json \
      --profile profile.json --render-dir render --out review.json --strict

A failed strict review exits nonzero. Advisory findings indicate points to inspect. A successful run checks the declared metadata, image fingerprints, native text and rendering evidence. It does not certify text or symbols inside raster images, mathematical interpretation, document reading order or actual projector fidelity.

Before delivery, inspect all main and appendix slides at presentation size. Compare tables, axes, labels, printed values and image descriptions with cited sources. Read the printed slide at a distance, test contrast and color-independent cues, and rehearse. In PowerPoint run Accessibility Checker, confirm title/reading order and notes, and test fonts and media on the actual presentation computer. Record which of these checks were completed.

## Check label size inside pictures

    python "$APS" raster-audit --deck talk.pptx --lang vie+eng --display-height 1080 \
      --min-ink 18 --out raster-audit.json

Install Tesseract and the applicable language packs separately. This optional local command reports pictures by slide number. It samples high-confidence words of two or more alphanumeric characters and projects their measured ink height to the stated display size. The cutoff is a review threshold, not a font point size or a guarantee of legibility. Inspect rotated letters, short labels, scientific symbols, low-confidence text and complex geometry manually. When an approved figure must remain verbatim, provide legible native text for the main result and an informative picture description. Provide a full-resolution copy for questions that require its fine detail.

## Reference guidance

- [Naegle, Ten simple rules for effective presentation slides](https://doi.org/10.1371/journal.pcbi.1009554)
- [Penn State, assertion–evidence approach](https://writing.engr.psu.edu/assertion_evidence_EA.html)
- [Microsoft PowerPoint accessibility](https://support.microsoft.com/en-us/accessibility/powerpoint/make-your-powerpoint-presentations-accessible-to-people-with-disabilities)
- [Government of Canada, PowerPoint accessibility guidance](https://a11y.canada.ca/en/tip-sheet-for-microsoft-powerpoint-presentation/)
