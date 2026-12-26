# Presentation Director workflow

Use the Presentation Director as the entrypoint. The host owns the narrative, scholarly search, review and revisions. The CLI validates records and handles reproducible operations. All evidence paths below are relative to an authorized workspace.

Use the [Presentation goal and handoff](goal-pursuit.md) to bind the brief, continue between stages and hand off the exact verified package.

## Brief, evidence and projection

For CREATE and substantive REFINE or UPDATE, prepare the [Scientific Depth Plan](scientific-depth.md) before finalizing slide allocation. Bind its output to the Director context and use the existing evidence ledger and measured rehearsal for review.

The direct context contains brief (purpose, audience, design_preference, central_message, duration_minutes, mode and optional venue), claims, slides, references and audience_roles. Give claims, slides and references distinct IDs within their respective lists. A slide lists the claim IDs it will present. Store the direct output as the brief, evidence ledger, slide plan and task-routing record.

For each literature claim, point its reference at a publication record with title, HTTPS URL, DOI or PMID if available, specific locator, exact supported claim and verification set to publication_and_support_checked following your source review. That flag records the host's verification; the local CLI checks the record's consistency. See [Naegle, Ten simple rules for effective presentation slides](https://journals.plos.org/ploscompbiol/article?id=10.1371%2Fjournal.pcbi.1009554) for the published discussion of a central idea per slide and progressive disclosure.

Use compute with an explicit claim_id and method of count, sum or mean. Choose column for sum/mean, and optional group_by. It creates a new JSON result with exact input and result hashes and method information. Use a local, reviewed statistical tool for anything more involved. For an expert claim, retain the actual authorized response and source locator. Record expert_verification with source_sha256, authorization and verification_note after checking the response. This records the host's attestation. Discovery of an expert skill alone establishes neither permission nor completed review.

The optional venue fields are resolution_px as [width,height], screen_height_m, farthest_viewer_m and lighting. Use conference, seminar or online as mode. projection-audit uses the effective height after fitting the aspect ratio. Its reported ink and viewing angle are estimates; use the measured OCR report for figure labels at that same height. APS review covers contrast, rendered text, title and reading load. Check dense tables and room conditions directly.

## Native annotations and delivery

On a slide, annotations are objects with id, kind, asset, version, label and normalized region [x, y, width, height]. Kinds are outline, ellipse, arrow, callout and inset. Use an outline for a row or panel and a short callout or an inset in free space. Specify a callout or inset box in slide inches with x, y, w, h. The inset uses the existing source image with native cropping and a matching aspect ratio. Keep the figure and its label legible without the overlay. Review the rendered position and the selected content. A direct asset replacement on an annotated slide requires rebuilding after checking the region against the new asset.

delivery_steps is an ordered list of states with one-based block indices in show, optional annotation IDs in annotations, and narration. Include the title in every state. Reveal additional blocks or annotations over successive states and finish with the complete slide. Compile with delivery-spec and build the new file separately. The presenter advances duplicated progressive slides by click; the static PowerPoint and PDF contain the complete slides.

## Audience and revision

Render with --evidence. For CREATE and substantive REFINE use the [Presenter Script workflow](presenter.md) and hand the bound speech to audience-packet. If there is already an externally approved narration, the earlier narration format uses role, background, venue, duration_minutes and slides in render order. Each entry has slide, narration, and optional delivery_state. Use audience-packet to copy only those rendered images and narration. Review from the selected audience's perspective and reconstruct question, importance, findings, evidence and take_home before reading the intended answers.

Feedback includes role, mode, reviewed_deck_sha256, reconstruction and issues. Issue fields are id, slide, issue, severity, evidence, impact and recommendation. Set mode to separate_model_context, single_model_role_simulation or human. For revision-record, provide draft, draft_sha256, revised, feedback, cycle, comparison, and decisions containing id, decision and reason. Use accepted, rejected or open. Record targeted_rereview with revised_sha256, resolved issue IDs and evidence. Keep unresolved critical problems visible. Use a new file for each result.

Examples and operational validation live in the repository's synthetic demonstration and validation documentation.

Use the [virtual rehearsal standard](rehearsal.md) for automatic rehearsal routing, modality evidence, blind review and targeted revision.

Start with the [adaptive briefing](context-and-institution.md) and bind the resolved briefing before selecting evidence. Verify institutional constraints and context-specific reviewer criteria before generating media.

Apply the [natural-language requirement protocol](request-intent.md) before choosing structure and during the independent final review of the exact deck.
