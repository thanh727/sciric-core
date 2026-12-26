# Minimum effective animation and scientific color

In a high-value slide's Director `visual_intent`, explain what the audience should see and understand. Record `content_color_logic` and `animation_discipline` where they affect that task. Information such as titles, citations, axes and comparison context stays in view. Introduce a progressive value after establishing its context. Use one checked target per speaking unit and prefer a short fade, reveal or outline. In live PowerPoint, use the cue sheet to clear transient effects on the indicated click. In rendered rehearsal, the active state clears automatically. Review the slide before, during and after the effect.

## One deck identity, scientific colors by role

Use the deck profile for backgrounds, typography, section headers, title accents and neutral styling. Use a separate semantic palette where color carries scientific meaning. Built-in examples are `susceptibility`, `risk`, `outcome`, `concern` and `signal`. Map existing categories to explicit roles. For example, [EUCAST](https://www.eucast.org/bacteria/clinical-breakpoints-and-interpretation/definition-of-s-i-and-r/) defines I as susceptible with increased exposure. Assign the role `increased_exposure` when that convention applies. Classifications supplied by different standards can differ.

```json
{
  "semantics": {
    "palette": "susceptibility",
    "column": "category",
    "roles": {"S": "susceptible", "I": "increased_exposure", "R": "resistant"},
    "convention": "EUCAST S/I/R definitions for the approved category labels"
  }
}
```

Configure the role on an editable result label, annotation or emphasis intention with `"semantic": {"palette": "susceptibility", "role": "resistant"}`. A neutral callout uses the design palette. Keep each category name or code visible in the chart, table and legend. Check readability in low-quality projection and grayscale. The [use of color guidance](https://www.w3.org/WAI/WCAG22/Understanding/use-of-color) explains why meaning needs a second cue. A deck profile may include `scientific_palettes` with named `colors` by role and a scientific `reason`. Use that option for a documented convention or an applicable constraint. The renderer checks contrast against the working background. Review distinctions between roles in the actual display.

Pass the same effective profile to `visual-plan --profile PROFILE.json` when you use custom scientific colors in cues. In a local rehearsal execution spec, bind it as `visual_profile: {path, sha256}`.

## Choose a treatment for each asset

- Generate scientific results in R/Python from verified structured sources. The bundled bar, interval and table renderers support relevant `semantics` mappings. Use a reviewed `script-asset` renderer for specialist figures, such as a heatmap or multiseries figure with a legend. Set `semantics.input` to the declared category CSV. The prepared spec supplies `semantic_style` for that renderer to use in its marks and legend. Inspect the resulting pixels and confirm the scientific mapping.
- To apply a new visual identity with the same data, set `restyle_from` to the verified previous asset version. Supply `--evidence` and regenerate. APS checks the exact result bytes, scientific parameters and, for a scripted asset, the renderer hash. The asset manifest and execution receipt record the role colors and the treatment. Check that restyling preserves marks, labels, values and category meanings.
- Keep an accepted figure intact if its source cannot be verified or if its original appearance has evidentiary value. Use a nonempty `preserve` rationale on the deck asset block if the profile changes. Explain the figure with surrounding editable elements. A recolored quantitative image requires approved input and code-based regeneration.

The build receipt records both the deck design palette and per-slide treatment. Use the existing `evidence-integrity --strict` gate on new or substantially revised slides. Inspect the final slide sequence and actual cue states alongside the receipts. Render comparisons verify visible separation and clearance in sampled states. Live playback still depends on the presenter advancing at the cues.
