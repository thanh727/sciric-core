# DECORATE an existing presentation

Use this workflow when the user asks for visual refinement of an existing PowerPoint. The PPTX is the only required input. Run it on a local copy in the authorized workspace. Use the presentation-personalization and powerpoint-production skills to infer the author's design and review the original and revised visuals.

    python tools/aps.py decorate --deck talk.pptx

The output defaults to talk-decorated.pptx. Specify --out for a different new path. Use --profile for an approved APS style profile, and --venue for screen assumptions in the Director brief format. Use --ocr-lang eng, vie+eng or another installed Tesseract language selection to compare figure lettering at the selected display resolution. Configure Tesseract and the desired language locally. Without venue information the report labels its 1920 × 1080 seminar assumption and leaves viewing-distance estimates uncomputed.

The formatter applies a dominant or approved typeface where the existing geometry allows it. It harmonizes supported heading, body, caption and slide-number typography, compatible neutral backgrounds, local title alignment, existing annotation text, native table appearance, and native chart text and grid lines. Editable shapes, chart types, series colors, values, chart workbooks, table cells, notes, links, accessibility order, layout and master assets, slide numbers, media and animations stay in the original package structure. Logos stay in place. Scientific bitmaps remain identical. Use existing personal or institutional colors as evidence of intent.

Advanced theme inheritance, rich grouped shapes, SmartArt, chart extensions, specialized animation formatting and dense or mixed-size text may limit automated harmonization. Report these by inventory and check them in PowerPoint when material. Use a native edit on a copy for a justified change that is outside the automated operations, then compare text, linked files, images and animation at the point of edit. Avoid recoding dense slide layouts simply to apply a default visual style.

## Verification

The tool compares ZIP members and replays only recorded formatting changes. It creates original and revised previews and compares per-page extracted characters and numeric token counts. These checks detect some omissions and layout-induced rendering changes. They do not test semantic reading order, text wrapping quality, hyperlinks at their destinations, or animations during playback. The host reviews every before/after slide and records decisions. Use Microsoft PowerPoint for slides with animation, native charts, unusual fonts or significant native controls as available. The --skip-render switch produces a draft awaiting this review.

Do not use the research or audience-review workflow by default. Keep a copy of the input and return the decorated PowerPoint with a concise verification and limitations report.
