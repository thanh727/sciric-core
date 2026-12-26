# Adaptive briefing and institutional templates

## Resolve the brief before committing to slides

Read the request and relevant authorized documents, existing decks, event guidance, templates and design profiles. Extract observations with their provenance. For an office document, use its page, field, section or slide as the locator. For a named event, use only supplied or authorized verified guidance. Ask about unresolved requirements that would materially change content or layout. Group the few focused questions that matter. Do not repeat supplied answers.

Use free design for an original presentation when the available material establishes no branding obligation. Preserve existing branding for a limited update or DECORATE. Ask about a deadline, duration, logo or template when an applicable requirement or an essential constraint remains unresolved. A named event or a logo in a reference deck provides context. Protected artwork or a supplied institutional profile requires authorization for its use. Record applicable missing constraints in the briefing input's `required_fields`. For an unscheduled talk, the default duration is eight minutes unless the brief supplies a better estimate.

Run the briefing resolver with the extracted observations:

    python "$APS" brief --workspace . --context briefing-input.json --out briefing.json

Each observation has field, value, source and confidence. Use source request, event_guidance, research, existing_deck, template, or approved_profile. For observations from files include a workspace-local path and nonempty locator. Use confidence explicit for authorized confirmed requirements and inferred for reasonable assumptions. Event-specific criteria require a confirmed local guidance source. Ordinary design may default to delegated. Keep an inferred branding observation as context and use the scoped design default when the observation has no authority. Keep confirmed requirements, inferred values, defaults and unresolved constraints distinct. Keep venue details and evidence scope tied to their sources. Pass the event's display resolution, projected height and viewing distance to projection QA when supplied.

Fields include purpose, audience, prior_knowledge, expertise, event, outcome, duration_minutes, slide_language, spoken_language, venue, branding, preferences, message and source_scope. Optional objective_type describes teaching, scientific exchange, individual contribution, evidence defense, decision support or public engagement. Use the specific intent and expertise together. Host-authored strategy overrides may clarify the rule for one presentation. Record limits without implying a restriction absent from the materials.

## Turn the brief into actual content

Point the Director context at the resolved briefing JSON. Assign each available claim an evidence_selection entry with claim ID, placement and reason. Placements are essential, supporting, background, appendix, limitation and omit. Describe how the evidence supports the outcome for this audience. Keep material limitations visible where they affect interpretation. More detailed figures and statistics belong with an audience that needs them; teaching uses a worked example and a check; public communication emphasizes what the observation means and where it stops. Avoid reinterpreting an exploratory or descriptive result as inference.

Supply ordered slide IDs in the Director plan and plan_slide on each authored slide. Record sections on plan, slide review metadata and Presenter Script. Plan physical dimensions before generating scientific assets. During Presenter Script authoring, use the approved spoken language separately from the slide proofing language. The Director plan supplies the context, budget and initial rate and figure pause, with approved override available. Use the blind audience packet's allow-listed context and criteria. Unshared material remains in the Director record.

    python "$APS" direct --workspace . --context director-input.json --out director-plan.json
    python "$APS" build --workspace . --spec slides.json --profile style.json --director-plan director-plan.json --out deck.pptx
    python "$APS" presenter --workspace . --director-plan director-plan.json --deck deck.pptx --script script.json --out delivery
    python "$APS" audience-packet --workspace . --director-plan director-plan.json \
      --render-dir rendered --script audience.json --presenter delivery/presenter.json --out blind

Complete CREATE and substantive REFINE use rehearsal as before. Substantive UPDATE keeps the institutional profile and reconsiders the evidence if a changed result affects interpretation. When only visual style changes in DECORATE, preserve the existing branding and original content. No rehearsal or audience review is started for DECORATE. The explicit stand-alone narration rule is unchanged.

## Institutional workflow

    python "$APS" template-inspect --template institution.potx --out inspection.json
    python "$APS" institution-profile --workspace . --rules approved-rules.json --out institution.json
    python "$APS" institution-style --workspace . --institution-profile institution.json --event "Specific event" \
      --profile personal.json --out style.json
    python "$APS" institution-verify --workspace . --institution-profile institution.json --event "Specific event" --deck delivery/presentation.pptx

Free design uses an approved preference when available, or a validated job-local profile expressed as an APS-delegated decision. Logo-only design requires an authorized PNG or JPEG with an exact physical box, minimum clear space and alternative text. APS verifies the image bytes, proportions and placement. Flexible and mandatory designs use a confirmed PPTX or POTX and its original native masters, themes, layout IDs and title placeholders. In flexible mode choose among authorized original layouts and adapt the new slide content within the approved region. In strict mode use only the approved layout and space. The composer adds editable content without rewriting institutional masters or styling a logo.

An approved rules file contains policy (logo_required, flexible_template or mandatory_template), approval confirmed, event, confirmed_by, optional typography overrides, and optional required_attribution strings. For template policies provide template and layouts. Layout keys are inspected native part paths. Each layout has content_area in inches and optional protected_regions entries with box and reason. Explicitly list decorative background shapes only when placement over them is approved. Use inspection to confirm title geometry, fixed artwork and candidate logo hashes, then supply logos with workspace path and alt text. Visible layout or master artwork counts toward logo preservation. For logo-only supply logos with box and clear_space. Add the profile path as institution in the briefing request. A confirmed institution overrides conflicting personal typography and color. Verify the profile is applicable to the named event before reuse. Scientific asset generation uses the resulting style profile so hashes remain consistent.

Available area uses the union of reserved boxes and the largest clear rectangular area. This estimates geometry, not readable text or raster labels. Audit both against the actual rendition and venue. If the layout is too small, split the material, put detail in notes or choose another allowed layout. Do not shrink critical labels merely to fit.

The native composer preserves the original package parts except the Open XML declarations and presentation lists extended for added slides. Confirm retention of existing example slides explicitly, or obtain a layout-only institution template. Existing native charts, tables, notes, links, animations and themes in retained seed slides remain original. New APS content may use editable text, registered figures and annotations, and progressive delivery states. Donor-native charts, embedded media, slide animations or internal links require a separately verified PowerPoint workflow. Use native PowerPoint if a title or protected object cannot be measured reliably, the file is signed or macro-enabled, or automatic footer fields, custom shows or specialized native functionality are material to delivery. Report the limitation instead of recreating a mandatory template.

On DECORATE or selective UPDATE of a known branded deck, pass the verified institution profile and event, or the bound Director plan where supported. Template seed slides and inherited artwork remain protected. When switching from a legacy deck to a different mandatory template, inspect source content and rebuild only against the newly authorized native shell. A selective update is not a template conversion.
