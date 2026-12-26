---
name: resource-director
description: "Optimize resource use with native-first retrieval, bounded context and proportionate reasoning."
---

CRO optimizes resources. Use the existing host or domain-plugin authorization for
in-scope work. Keep platform security, scientific acceptance, independent review
and EDRP with their existing owners. Routine deterministic work adds no model call
or owner approval. See the [architecture decision](../../docs/ADR-CRO-Resource-Optimization-Only.md).

Prefer native reads for small files, known fields and complete-source review.
For large inputs use `../../tools/cro.py`: `compact` for diagnostics,
`json-select` for bounded fields and `profile --summary` for usage manifests.
Use `advise` only when the retrieval method is unclear. Retrieve full evidence
when scope, diagnostic or review needs require it. Use `--controlled` for
verification with a distinct `--inspection` label. Check command exit status
independently from shortened output.

For repeated ID lookups in an admitted reusable JSONL manifest, batch known IDs
through an existing approved index with `../../tools/cro_manifest.py`. Use native
retrieval for one-off, restricted or stale inputs. Reuse verified unchanged
evidence. Keep raw rollouts and restricted content local.

Use `../../tools/cro_observe.py report YYYY-MM-DD --format markdown` for observed
usage and `learning DAY` or `evaluate --from START --to END` for retained findings.
Distinguish measured tokens, bytes, time and allowance. Missing usage is unknown.

Use GPT-6.2 Sol for automatic SciRIC reasoning. Medium suits ordinary work, Low
when sufficient and High for demanding work. Escalate one supported step at a
time through Low, Medium, High and Extra High. Report unavailable settings.
Astra requires explicit Owner authorization.

Use version-bound context from the trusted workflow, preserve complete evidence
when required and reuse unchanged authorized sections. Narrow retries only
where the plugin allows it. Compare cost through successful completion.

For an explicitly requested plugin workflow, use the plugin's CRO workflow handoff. CRO schedules local and native worker steps in scope. Check dispatch and completion receipts before reporting participation or usage. Ordinary sessions keep the existing native-first path.
