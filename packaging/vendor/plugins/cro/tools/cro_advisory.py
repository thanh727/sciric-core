"""Validation and recommendations only. This module cannot execute compaction."""

from pathlib import Path
from cro_context import nonnegative
from cro_retrieval import SHA, source_digest

CHECKPOINT_FIELDS = ("objective", "owner_constraints", "decisions", "completed", "outstanding",
                     "artifacts", "required_evidence", "validation", "unresolved_errors",
                     "acceptance_criteria", "next_actions")


def checkpoint(record, workspace):
    """Validate a local checkpoint or an adapter's projection of an existing one."""
    if not isinstance(record, dict) or record.get("schema") != 1 or type(record["schema"]) is not int:
        raise ValueError("unsupported checkpoint schema")
    if not isinstance(record.get("objective"), str) or not record["objective"].strip():
        raise ValueError("objective is required")
    for field in CHECKPOINT_FIELDS[1:]:
        value = record.get(field)
        if not isinstance(value, list) or len(value) > 64:
            raise ValueError(f"checkpoint field requires a bounded list: {field}")
        if field not in ("artifacts", "required_evidence") and any(
                not isinstance(part, str) or not part.strip() or len(part) > 1024 for part in value):
            raise ValueError(f"invalid checkpoint entries: {field}")
    if not record["acceptance_criteria"] or (record["outstanding"] and not record["next_actions"]):
        raise ValueError("checkpoint requires acceptance criteria and next actions for outstanding work")
    workspace = workspace.resolve(strict=True)
    checked = []
    for entries in (record["artifacts"], record["required_evidence"]):
        for ref in entries:
            if not isinstance(ref, dict) or set(ref) != {"path", "sha256"}:
                raise ValueError("reference fields are path and sha256")
            path, digest = ref["path"], ref["sha256"]
            if not isinstance(path, str) or not path or len(path) > 1024 or not isinstance(digest, str) or not SHA.fullmatch(digest):
                raise ValueError("invalid local reference")
            rel = Path(path)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("reference must remain within the designated workspace")
            try:
                located = (workspace / rel).resolve(strict=True)
                if not located.is_relative_to(workspace) or (workspace / rel).is_symlink():
                    state = "inaccessible"
                else:
                    _, actual = source_digest(located)
                    state = "verified" if digest == actual else "changed"
            except (OSError, ValueError, RuntimeError):
                state = "inaccessible"
            checked.append(state)
    return {"schema": 1, "recoverable": all(x == "verified" for x in checked), "reference_checks": checked,
            "quality_gate_count": len(record["acceptance_criteria"]), "outstanding_count": len(record["outstanding"])}


def context_advice(record):
    if not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 1:
        raise ValueError("unsupported context advice schema")
    if record.get("checkpoint_recoverable") is True and record.get("existing_checkpoint") is True and record.get("reuse_requested") is True:
        decision, reason = "reuse_authorized_checkpoint", "verified_recoverable_reference"
    elif record.get("bounded_evidence_sufficient") is True:
        decision, reason = "prefer_selective_retrieval", "required_evidence_covered"
    elif record.get("work_remaining") is False:
        decision, reason = "continue_current_context", "no_remaining_work_benefit"
    elif record.get("safe_phase_boundary") is False or record.get("quality_at_risk") is True:
        decision, reason = "continue_current_context", "current_phase_or_evidence_needs_continuity"
    elif record.get("safe_phase_boundary") is True and record.get("checkpoint_recoverable") is False:
        decision, reason = "prepare_checkpoint", "required_evidence_references_need_validation"
    else:
        values = {k: nonnegative(record.get(k)) for k in ("active_context", "effective_limit", "recent_context_growth",
                    "prior_compactions", "conservative_uncached_input_avoided", "compaction_token_cost",
                    "reread_and_rework_tokens", "cache_loss_tokens")}
        ready = (None not in values.values() and 0 < values["active_context"] <= values["effective_limit"]
                 and record.get("measurement_basis") == "active_context_runtime"
                 and record.get("quality_at_risk") is False and record.get("work_remaining") is True
                 and record.get("safe_phase_boundary") is True and record.get("checkpoint_recoverable") is True
                 and record.get("evidence_preserved") is True)
        if not ready:
            decision, reason = "insufficient_evidence", "need_comparable_runtime_cost_and_checkpoint_evidence"
        else:
            cost = values["compaction_token_cost"] + values["reread_and_rework_tokens"] + values["cache_loss_tokens"]
            decision, reason = (("consider_native_compaction", "positive_conservative_tradeoff_at_safe_boundary")
                                 if values["conservative_uncached_input_avoided"] > cost
                                 else ("continue_current_context", "compaction_cost_outweighs_projected_benefit"))
    return {"schema": 1, "decision": decision, "reason": reason, "mode": "advisory",
            "automatic_compaction": False, "requires_owner_authorization_to_execute": True}


def lifecycle_advice(record):
    """Schema 2 guidance. Context counters must retain an explicit measurement basis."""
    if not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 2:
        raise ValueError("expected lifecycle advice schema 2")
    readiness = {"verified": True, "invalid": False, "unknown": None}
    checkpoint_state = record.get("checkpoint_status","unknown")
    if checkpoint_state not in readiness:
        raise ValueError("invalid checkpoint status")
    explicit = record.get("context_metrics") or {}
    if not isinstance(explicit,dict):
        raise ValueError("invalid context measurements")
    if record.get("work_remaining") is False or record.get("quality_at_risk") is True or record.get("safe_phase_boundary") is False:
        action, reason = "CONTINUE", "retain_quality_or_current_phase_continuity"
    elif record.get("transition_observed") is True and checkpoint_state == "verified":
        action, reason = "RESTORE_CHECKPOINT", "verified_local_state_available_after_transition"
    elif record.get("capture_incomplete") is True or record.get("bounded_evidence_sufficient") is True:
        action, reason = "RETRIEVE_TARGETED_CONTEXT", "recover_or_select_required_evidence"
    else:
        legacy = record | explicit | {"schema":1,"checkpoint_recoverable":readiness[checkpoint_state]}
        result = context_advice(legacy)
        action = {"continue_current_context":"CONTINUE","prefer_selective_retrieval":"RETRIEVE_TARGETED_CONTEXT",
                  "prepare_checkpoint":"PREPARE_CHECKPOINT","consider_native_compaction":"CONSIDER_NATIVE_COMPACTION",
                  "insufficient_evidence":"INSUFFICIENT_EVIDENCE","reuse_authorized_checkpoint":"RESTORE_CHECKPOINT"}[result["decision"]]
        reason = result["reason"]
    traced = explicit.get("measurement_basis") == "active_context_runtime"
    return dict(schema=2,recommendation=action,reason=reason,automatic_compaction=False,
                active_context=nonnegative(explicit.get("active_context")) if traced else None,
                compaction_trigger=record.get("compaction_trigger") if record.get("trigger_verified") is True
                    and record.get("compaction_trigger") in ("manual","automatic") else None,
                compaction_attributed_usage=None,mode="advisory")
