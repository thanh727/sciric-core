# Virtual rehearsal and audience review

## Route Internal Rehearsal through Presentation Director

Set `workflow` in the Director input. Complete CREATE is the default. Explicitly select substantive REFINE or UPDATE when reasoning, results or delivery changes justify rehearsal. DECORATE and minor edits skip it. Set `rehearsal: false` to honor an opt-out. Local execution uses an installed voice or authorized local recordings. Sending unpublished material to an external voice provider or reviewer needs separate authorization.

    {"workflow":{"mode":"refine","scope":"substantive","rehearsal":true}}

After evidence, slide and Presenter Script QA, run the existing narration engine through the planned Director step. Use an execution spec that binds the exact presenter manifest and playback deck. Store every revision as a new bundle. Treat the current Presenter Script as authoritative and leave source files intact.

    python "$APS" rehearse --workspace . --director-plan director.json \
      --delivery draft-delivery --spec draft-execution.json --render-dir draft-render --out draft-rehearsal

If local voice or media capability fails, record what failed and use a static audience packet with the approved script. For a standalone user-facing audio or video use the explicit [narrated media workflow](narrated-media.md).

## Choose what the reviewer can actually experience

Probe the reviewer context with a synthetic clip, audio file and visibly distinct ordered images. Verify the observations against the fixture. Record the reviewer context and the actual probe output path and SHA-256. Playback in a local player or the mere presence of media is insufficient evidence that the reviewer consumed it.

A capabilities JSON file declares `context` and `probes` keyed by `video`, `audio` and `frames`. Give every tested modality a `status` (`verified` or `unavailable`), `observed`, and, for a verified result, `evidence` (an adjacent probe transcript or log file) and `sha256`. Use the same reviewer harness and capabilities for the actual review. In descending order, APS selects direct audiovisual review, timed frames with audible narration, timed frames with an independent transcript, or static fallback. The packet records the corresponding modality and limitations.

For a local ASR result, supply a JSON file with `source: independent_audio_transcription`, `method`, `audio_sha256` of the exact rehearsal M4A and ordered `cues` with `start_seconds`, `end_seconds` and `text`. Identify recognition uncertainty. Approved words and caption timing stay separate from actually transcribed speech. Assessment of prosody and pronunciation requires actual audio access.

    python "$APS" audience-packet --workspace . --render-dir draft-render --script audience-brief.json \
      --presenter draft-delivery/presenter.json --rehearsal draft-rehearsal \
      --capabilities probe/capabilities.json --transcript draft-transcript.json --out draft-audience

Provide only the packet to the reviewer. It omits the intended reconstruction, prior adjudication and unrelated research material. Ask the reviewer to reconstruct the research question, why it matters, findings, evidence and take-home message before recording any issues. Ask for evidence on scientific interpretation, spoken transitions, readability, cue synchronization, pauses and cognitive load. Use a separate authorized context where possible and report whether the review used it, used role simulation, or involved a human.

## Bind decisions and target the changes

For each rehearsal issue, include the existing issue ID, observation, severity, impact, evidence and recommendation, plus `component`, logical `slide`, `state` or `segment`, and playback `start_seconds` and `end_seconds`. Use the logical slide and timestamp found in the delivery events. Components include slide_content, slide_design, presenter_script, highlight, animation, pointer, speaking_pace, pause, structure and transition.

For feedback and targeted re-review each, record `reviewed_rehearsal: {packet_sha256, rehearsal_sha256, modality, reviewer_context, consumed}`. List actually examined packet filenames in `consumed`. A transcript-mode reviewer needs the observed speech, timestamped events and observed frames. An audio-mode reviewer must have heard the audio. A direct reviewer must have watched and heard the video. Record separate capability, artifact and reviewer execution evidence.

Use the standard revision record with a `presenter` pair and `rehearsal: {draft: {packet, rehearsal}, revised: {packet, rehearsal}}`. Point to the packet's audience.json and each Rehearsal.json. Preserve rejected or deferred recommendations with reasons. Fix evidence before style when a recommendation would distort findings.

For targeted review, add `--target-slides` to audience-packet. APS retains the revised talk's cumulative timing and gives the reviewer only those states, events and media ranges. Leave diagnosis of improvement to the reviewer. Time shifts can affect adjacent passages and their cue timing. Include those slides when necessary.

PCM is cached locally by spoken wording and voice or by exact approved recording and text. Video segments are cached by pixels or native clip, active overlays, frame count and media engine fingerprint. A changed slide, word, overlay or hold affects the relevant keys. All captions, cumulative times and muxed media are regenerated. The cache is local to the current workspace. If local voice assets change within the same OS build, change the execution voice's optional cache_revision or start with a fresh cache.

When only notes changed, `reuse-rehearsal-render` can rebind images and evidence to the revised deck. It requires byte-identical non-notes package members. Render again if visible package members changed. The media engine can still reuse unchanged picture-derived video clips.

Use one complete review, one integrated revision and one targeted re-review. An additional round is warranted only by material unresolved findings. Retain local rehearsals with verification records and deliver the editable presentation and script. A production video is a separate requested output bound to the final artifacts.

When present, use the [adaptive briefing and audience strategy](context-and-institution.md) to choose the role and review criteria. Bind context-aware playback to the same Director plan as the Presenter Script.

For a verified local neural candidate, use the [APS Scientific Speech Engine](scientific-speech.md) provider. It keeps speaker notes, delivery states and media manifests bound to the approved script and records speech-plan and quality receipts. Sentence and approved clause onsets can drive visual cues. Speech inside a unit has no verified word-level timing.
