# APS Scientific Speech Engine

APS-SSE prepares approved scientific narration and synthesizes speech on the machine. The Presenter Script, speaker notes and caption wording stay authoritative. `Synthesis-Script.json` records source spans, language, term decisions, normalized numbers and units, approved spelling conventions and prosody intent. The engine retains local recordings and the previous providers for explicit use.

## First use

Use the already installed APS runtime to inspect availability. No separate application, service, user account, API key or manual model selection is required for the ordinary narrated workflow. When APS cannot find a verified local voice, tell the user the proposed model, download size, disk and memory allowance, and licensing terms. After explicit approval, APS provisions the pinned dependencies and model in its own cache. Declining leaves the cache untouched. Existing verified installations need no download or approval.

    python "$APS" speech-models
    python "$APS" speech-model-setup --backend korva --approve-download

Korva requires about 398 MB of model files and the shared runtime transfer is estimated at up to 80 MB. Kokoro requires about 326 MB of model files and can reuse the same runtime. Allow at least 1.6 GB of free disk for provisioning. The tested inference path uses Apple Silicon CPU and should have 4 GB of available memory. Upstream model and voice licenses are identified in the versioned manifest. Setup retrieves only public program and model artifacts. Presenter Scripts, speech and research material remain on the machine.

The opt-in setup can be passed as `narrate --approve-speech-download` for the selected backend. For managed machines an advanced `--source /absolute/path/to/verified/model` imports an offline bundle. Provisioning validates every asset against the manifest. APS derives the pinned Kokoro voice array from its verified raw tensor storage without executing pickle. After setup the inference process downloads nothing.

## Run a selected voice

An execution spec continues to pin the final deck and Presenter Script SHA-256. Use the following voice object for a Vietnamese Korva candidate. Choose the recorded locale in the approved script.

```json
{
  "provider": "aps-sse",
  "backend": "korva",
  "name": "khanh_vy",
  "language": "vi-VN",
  "track_language": "vie",
  "speed": 0.93,
  "steps": 24
}
```

Korva supports Vietnamese and English, with mixed Vietnamese–English in the local model. Kokoro uses `backend: "kokoro"` and `name: "diem_trinh"` for Vietnamese. Kokoro receives a Vietnamese phoneme override for the homograph *do* when context is Vietnamese. English terms in a Vietnamese sentence are preserved or expanded according to the lexicon. The selected model's native accent, intonation and code-switching remain subject to review. Korva uses its trained text routing for code-switching. Kokoro uses its verified grapheme-to-phoneme engine for ordinary text and explicit phonemes for approved overrides. Available controls include speaking rate, punctuation and existing Presenter Script delivery cues. Arbitrary pitch and word emphasis are unavailable in these backends.

    python "$APS" speech-plan --presenter delivery/presenter.json --spec execution.json --out plan.json
    python "$APS" narrate --delivery delivery --spec execution.json --out video --render-dir render
    python "$APS" verify-narration --delivery video

The existing `rehearse` workflow accepts the same provider. For an explicit local-network-off validation on macOS, wrap the approved invocation with `/usr/bin/sandbox-exec -p '(version 1)(allow default)(deny network*)'` where the host permits it. Runtime also denies Python socket operations and spawning in the worker. The backend model is loaded from verified local files with download disabled.

## Pronunciation and numerical review

The bundled JSON lexicon carries scope, language, source, verification status and version. For import or export, copy the same JSON format. Attach personal and project files via `personal_lexicon` and `project_lexicon` under the voice specification, each as `{"path":"relative.json","sha256":"…"}`. Project entries take precedence over approved personal entries and the bundled entries. An unapproved entry has no effect. Matches respect whole terms and sentence context. The bundled *do* override includes source phoneme evidence. Human assessment of its audio remains separate.

For an ambiguous quantity, provide a hash-bound `numeric_conventions` JSON file that maps the exact approved expression to its canonical value. For example, `{"1,725":"1725"}` is appropriate only when the source confirms a count of 1,725. A convention must be one of the written value's valid readings. The engine never changes a sign, unit or denominator through a pronunciation profile. A numerical evidence receipt already present in a presenter delivery must bind to the same final deck and script.

## Timing, quality and regeneration

Measured time covers the synthesized speech unit. Captions may divide a long unit with estimated cue boundaries. Caption words come from the approved text. An optional `phrase_overlays` entry maps a logical presenter segment to an array of `{"phrase":"exact unit opening","duration_seconds":0.8,"overlays":[…]}`. The phrase must match a single measured unit opening. Arbitrary word alignment inside a sentence remains unresolved and is rejected by this trigger. Existing timed overlays keep their prior behavior.

`Speech-QA.json` records synthesis coverage, PCM fingerprints, peaks, silence, and listening review status. Automated checks do not certify pronunciation, prosody or the absence of small spoken omissions. A local ASR check can identify passages for listening without serving as pronunciation ground truth. To correct an audio segment, approve a new pronunciation entry or add `"regenerate":{"3.1.2":"owner-revision-2"}` to the voice specification. Generate into a new output folder in the same workspace. The existing cache preserves units whose source text, local linguistic context, applied lexical entries, model, voice and synthesis parameters match. The media engine recomputes all downstream times and verifies the final streams.

Use `examples/speech_benchmark.py` for the 40-sentence synthetic benchmark and long reading. Compare matched blinded passages with an actual listener before selecting a default voice.

## Review of rendered speech

Apply the [multilingual planning and evidence gates](speech-review.md) to every narration. The offline reviewer measures the audio and independently decodes speech after synthesis and any retake. Deliver the original scientific script, Synthesis Script and speech review receipt together.
