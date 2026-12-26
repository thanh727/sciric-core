# Refine an existing presentation

For a substantive textual or structural revision, use a copy of the original deck as the editing boundary. Inspect the authorized deck and retained notes, confirm the intended audience and plan the changes before editing. Use the original deck SHA-256 and the stable native slide and shape IDs from `inspect`.

    python "$APS" refine --deck original.pptx --spec changes.json --out revised.pptx --report changes-report.json

```json
{
  "deck_sha256": "<SHA-256 from inspect>",
  "order": [256, 258, 257],
  "edits": [
    {"slide_id": 258, "target": "text", "shape_id": 2, "paragraph": 1,
     "before": "Draft heading", "after": "Approved heading"},
    {"slide_id": 258, "target": "notes", "paragraph": 1,
     "before": "Draft note.", "after": "Approved source note."}
  ]
}
```

Slide IDs belong to the original deck and remain stable after reordering. The optional order must list all IDs. Use one literal replacement inside one unlinked run per paragraph. Paragraphs are 1-based, including blank ones. Use native PowerPoint for edits spanning differently formatted runs, field text, grouped objects, new text boxes, edited chart or table data, and reordering across sections. The command keeps untouched PPTX members byte-identical, including chart data and embedded workbooks, picture media, hyperlinks, masters and animation XML. Regenerate the APS script block with `presenter`. Render the original and the revised decks and visually review the updated slides, especially text fit. Verify any existing animation or special links in native PowerPoint.

## Verify declared results in the final delivery

Use the approved results table rather than an intermediate analysis file. Create the numeric claim list beside the existing evidence ledger. Each claim points at a unique CSV row or a numbered table and row in a DOCX. Carry the same claim ID in the Director ledger. Capture a fresh source SHA-256 after reconciling the values with the project's approved result. Include a text or table-cell anchor and a spoken segment for each declared claim occurrence.

```json
{
  "claims": [{
    "id": "paired-samples",
    "source": {
      "path": "approved-results.csv",
      "sha256": "<source SHA-256>",
      "key_column": "result",
      "key_value": "paired",
      "columns": {"numerator": "n", "denominator": "total", "unit": "unit"}
    },
    "percent_places": 1,
    "targets": [{
      "slide_id": 258,
      "shape_id": 4,
      "paragraph": 1,
      "segment": 2,
      "slide_phrase": "{numerator}/{denominator} {unit} ({percent}%)",
      "speech_phrase": "Of {denominator} {unit}, {numerator} {unit} matched"
    }]
  }]
}
```

For a DOCX source, replace `key_column` and `key_value` with 1-based `table` and `row`, and use physical 1-based column positions in `columns`. Mixed or merged rows require a reviewed plain result table. A PowerPoint table target adds 1-based `row` and `column`. A scalar uses `value` and `unit` instead of numerator and denominator. The source can supply a `scope` field when a denominator needs a distinguishing group label. An optional `qualifier` carries a short source-approved caveat. Each paired phrase must show every required and declared field. A ratio can include `percent`, rounded from the source counts to the specified precision. Numeric cells take plain numbers with an optional decimal comma or period. English and Vietnamese speech accept digits or standard number wording, with common Vietnamese variants for *linh* and *nghìn*. Choose natural phrases around the same occurrence and include a unique context when two results share a number.

    python "$APS" presenter --deck revised.pptx --script script.json --workspace . \
        --evidence results-ledger.json --out delivery
    python "$APS" check-evidence --workspace . --delivery delivery --evidence results-ledger.json

The first command refuses a delivery with a mismatched declared claim and writes `Evidence-Check.json` alongside a successful delivery. The second rechecks current authorized source files and verifies the exact PowerPoint, readable script and embedded Presenter Script notes. Check interpretation, unsupported numeric claims and figure-internal labels during the visual and scientific review. Use native text alongside a raster figure for any key number that needs this automated check.
