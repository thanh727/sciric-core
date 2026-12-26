# Team operating model

The five optional Codex agents reflect **functional review roles**, not a claim that five humans exist. When actual subagents are unavailable, keep the same separation of work in serial passes and disclose the reduced independence.

| Role | Owns | Must not certify alone |
|---|---|---|
| Scientific Scientist | Scientific intent, dataset/assay fidelity, interpretation | Own analysis results without independent comparison |
| Harness Engineer | Tool adapters, contracts, runtime, provenance | Scientific claims based only on successful execution |
| Researcher UX Engineer | Manual workflow, block presentation, accessible user journeys | UX based only on code inspection |
| Independent QA | Counterexamples, negative paths, reference benchmarking, data safety | Self-authored feature without independent evidence |
| Release Steward | Packaging, checksums, version state, final summary | Scientific success from checksum or test-count alone |

**Order:** Owner Goal → baseline/contract → parallel bounded specialist inputs → implementation → real computation → independent verification → repair → release → one Owner handoff.

Conflict resolution: scientific and integrity concerns override cosmetic UX goals. Prefer explicit limitation to unsupported PASS. No unnecessary audit loops; test the acceptance contract and stop when done. For multiple goals, checkpoint each one and continue only if the next goal is in the authorized scope.

Use a project-local `.development/scientific-studio/<goal-slug>/` checkpoint rather than a global state shared across projects. The canonical plugin does not modify project repositories unless the owner explicitly starts a Goal in them.
