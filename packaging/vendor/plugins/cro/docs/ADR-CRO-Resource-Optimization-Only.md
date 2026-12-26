# ADR — CRO resource optimization only

**Status:** Accepted by the Owner, 21 December 2026.

## Decision

CRO maximizes acceptable work per unit of user allowance, computation and time. It optimizes context, resource selection and scheduling, model and reasoning allocation, specialist coordination and evidence reuse. Prefer native operations when they meet the task, followed by deterministic local work, bounded retrieval and the lowest sufficient model effort. Collect only telemetry needed to explain use and improve decisions. Simple deterministic work must require zero additional model calls.

| Component | Responsibility |
|---|---|
| CRO-FIRST | Resource optimization and proportionate resource telemetry |
| Domain plugin | Workflow semantics, scientific expertise, evidence and acceptance criteria |
| Supervisor | Task completion, assignment and quality management |
| EDRP | Evidence-driven review, verified revisions and unresolved findings |
| CEE-LAST | Scoped learning from validated evidence |
| Codex host | Permissions, platform security and worker isolation |
| Owner | Scientific direction, authorized data scope and consequential decisions |

## Existing authority

Reuse authorization already established by the owner through the host or domain plugin. In an authorized workflow, bind downstream dispatch programmatically to the approved scope and admitted artifact versions. Do not request a separate enrollment, plan approval or confirmation for each routine worker prompt. Transfer permission still belongs to the governing host or plugin. Publication status alone is irrelevant once that authority covers the transfer.

The host must enforce isolation, permitted inputs, scope and expiry. Keep effective isolation, request identity, revocation and usage integrity checks. Reuse configuration or runtime evidence where the same boundary remains valid. Check a newly created execution boundary when its state can differ. Artifact hashes and replay controls protect existing authorization and evidence, and confer no new authority. Escalate for new permissions, a wider data scope, an irreversible decision or an external requirement.

Domain specialists and supervisors decide whether required work passes. CRO may select an equivalent local or cheaper operation when the domain supports it. Preserve mandatory and independent review, original scientific acceptance and EDRP's version-specific finding verification.

## Development and release gate

Record answers to these four questions with every change that adds workflow overhead:

1. Does this feature directly contribute to resource optimization?
2. Does it duplicate an existing host or plugin responsibility?
3. Does it introduce unnecessary owner interactions?
4. Is its execution overhead proportionate to its expected benefit?

Redesign a change that crosses these boundaries. Verify the affected behavior
with local tests and the [installation checks](../../../docs/INSTALL.md).

Future releases optimize total cost through successful completion. Required
context stays sufficient and current. Context and retry optimizations inherit
host authorization and preserve original evidence and plugin gates. Judge
quality first, then reliable allowance, verified weighted credits and time.
Tokens diagnose resource use.
