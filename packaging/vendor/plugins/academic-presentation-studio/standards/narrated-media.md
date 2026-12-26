# Narrated presentation execution

Use standalone narrated video or audio on explicit request. Presentation Director can run a local [internal rehearsal](rehearsal.md) during complete presentation development. The Presenter Script workflow supplies the final words and states. Media production keeps both input files intact. If a standalone deck has no script, use [Presenter Script and rehearsal](presenter.md) to prepare and approve one against the existing deck and export to a new folder.

## Local execution

Use FFmpeg with libx264 and AAC support, FFprobe and APS Python dependencies. An installed macOS voice is available through the local `say` provider. Authorized cloud-provider or human recordings can be supplied as local clips. APS does not send them or the script to an external provider. The media implementation adapts the PCM measurement, captions, pointer and FFmpeg/FFprobe approach used by the local `omics-slide-video` skill. APS is self-contained and does not require that skill at runtime.

The execution file binds the exact `presenter.json` and selected PowerPoint by SHA-256. If the bundle contains `progressive-presentation.pptx`, use that file for playback and its ordered render. Otherwise use `presentation.pptx`.

    python "$APS" verify-presenter --delivery approved
    python "$APS" render --deck approved/progressive-presentation.pptx --out rendered --evidence
    python "$APS" narrate --delivery approved --render-dir rendered --spec execution.json --out narrated
    python "$APS" verify-narration --delivery narrated

For audio, pass `--audio-only` with an execution file containing voice and digest fields. Leave out the visual settings and render folder. Include reserve slides only with `"include_appendix": true`. Compare measured runtime with the talk budget after exporting. Adjust the authorized speaking rate or hold duration through the agreed workflow if the actual runtime is too long.

## Execution file

    {
      "presenter_sha256": "<presenter.json SHA-256>",
      "deck_sha256": "<exact playback PowerPoint SHA-256>",
      "voice": {
        "provider": "macos-say",
        "name": "Linh (Vietnamese (Vietnam))",
        "rate": 170,
        "language": "vi-VN",
        "track_language": "vie"
      },
      "speech_overlays": {
        "2.1": [
          {"kind": "pointer", "rect": [0.10, 0.65, 0.04, 0.04],
           "start_seconds": 0.4, "duration_seconds": 1.6}
        ]
      }
    }

The narration language must match the approved script. Verify the voice name and locale with `say -v '?'`. Use optional `voice.pronunciation` to map approved literal terms to phonetic spellings only in synthesized audio. For `voice.provider: recorded`, supply `voice.clips` keyed by logical slide, segment and spoken chunk, for example `2.1.1`. Each clip has `path`, `sha256`, and `text_sha256` of its exact caption text in UTF-8. `narration.chunks()` splits the approved segment at readable boundaries while retaining its words and punctuation. Use only approved speech audio. Check recorded clips against the transcript as well as their hashes.

Keys in `speech_overlays` are one-based logical slide and segment. Overlay times are relative to the start of measured speech in that segment, across caption chunks. A `pointer` marks the center of its box. A `highlight` draws an outline. An `annotation` composites a PNG with an `image` record containing its local path and SHA-256. Use existing authorized annotations without adding evidence or values. Coordinates refer to the full slide before letterboxing. The shape attached to an approved highlight cue is used automatically during that cue's hold. A `cue_overlays` entry can specify the exact visual for a highlight or gesture using the key slide.segment.cue, where cue indexes include the Presenter Script's automatic advance and pause cues. Keep pointer and annotation timings off unrelated marks or labels.

## Native motion and progressive rendering

Preserve real motion by supplying verified local captures from PowerPoint when available. The `native` block declares `engine` and `verified_by`. Capture files are relative to the execution file and pinned by SHA-256.

- `initial` maps physical slide numbers to captured initial PNGs. A slide with on-click effects needs its true initial state.
- `clicks` maps physical slide and one-based click numbers, such as `3.1`, to `after` (a verified post-click PNG) and optional `clip` (a silent-action video segment with no relevant narration). The clip uses the approved hold with its original motion speed. The verified post-click state becomes the still for the next spoken part. When supplying only the still, the effect appears as a cut.
- `transitions` maps the incoming physical slide number to a verified transition clip. The ending frame must match the incoming delivery state.

Verify the captures against the exact PowerPoint and disclose the source, filename fingerprints and how they were checked. APS does not operate the PowerPoint recording UI from its CLI. If native capture is unavailable, use approved progressive states plus timed overlays. A still is a cut. Complex triggers or automatic advances require an approved progressive version or an explicitly reviewed capture workflow. APS stops when a required click or transition cannot be represented. Presentations with embedded media require a reviewed delivery version that represents that playback.

## Playback and delivery

The output folder contains `Narrated-Presentation.mp4`, `Narration.m4a`, `Captions.srt` and `Narration-Timing.json` for video. Audio-only omits the MP4. Audio is measured after decoding to PCM. The timeline quantizes actions and speech to 25 fps, uses 48 kHz audio, and validates exact captions and stream durations. The video includes selectable captions with the same text as the SRT.

Play the exported file with sound. Check pronunciation against the approved speech, the start and end of every meaningful reveal, annotations and pauses, and confirm that captured motion behaves as intended. Review every scientific figure at playback size. The automated report records decoded streams and visual samples, while the playback review records the observations from the actual viewing session.

## Natural-sounding voice through Test2Speak

Use approved local recordings for an actual speaker's voice. Test2Speak's Kokoro and Microsoft Neural voices are synthetic. For an existing approved script, use the installed Test2Speak checkout and Python environment. Vietnamese Kokoro, for example `diem_trinh`, generates clips on the machine. English `edge_en_us_jenny` and Vietnamese `edge_hoai_my` send spoken text to Microsoft. Use `--allow-network` only after the user has authorized that provider and the exact material. Slide images and the full deck stay local. The bridge does not fall back to a system voice.

    python "$APS" prepare-voice --delivery delivery --test2speak "$TEST2SPEAK" \
        --voice diem_trinh --track-language vie --out voice
    python "$APS" narrate --delivery delivery --spec voice/execution.json --out video --render-dir render

For authorized English Microsoft Neural, use an approved English Presenter Script, `--voice edge_en_us_jenny --track-language eng --allow-network`. Supply `--pronunciation` with a JSON map of approved substitutions to alter speech only. The original wording stays in the captions. Prepare a new clip folder after changing the script or its pronunciation map. The execution spec records the origin and the audio and caption fingerprints. Listen to a sample before producing a long deck, paying attention to names, figures, technical terms and transitions across clips.

For native offline neural synthesis use [APS Scientific Speech Engine](scientific-speech.md). APS-SSE runs from verified model assets and a separate local runtime. It retains the original captions and emits a distinct Synthesis Script and speech QA receipt.
