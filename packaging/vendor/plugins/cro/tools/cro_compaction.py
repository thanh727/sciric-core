"""Conservative elective compaction decisions using the existing advisor."""

from cro_advisory import lifecycle_advice
from cro_checkpoint import restore

METRICS = {
    "measurement_basis", "active_context", "effective_limit", "recent_context_growth",
    "prior_compactions", "conservative_uncached_input_avoided", "compaction_token_cost",
    "reread_and_rework_tokens", "cache_loss_tokens",
}

BLOCKERS = ("tool_running", "transaction_open", "approval_pending", "review_active")


def decide(record, *, workspace, policy_sha256, as_of):
    """Evaluate a supplied runtime projection and revalidate its checkpoint."""
    if not isinstance(record, dict) or set(record) != {
        "schema", "context", "checkpoint", "operations", "recent_compaction"
    } or type(record["schema"]) is not int or record["schema"] != 1:
        raise ValueError("expected compaction controller schema 1")
    operations = record["operations"]
    if not isinstance(operations, dict) or set(operations) != set(BLOCKERS):
        raise ValueError("all operation states are required")
    if any(type(value) is not bool for value in (*operations.values(), record["recent_compaction"])):
        raise ValueError("operation and cooldown states must be explicit booleans")
    if not isinstance(record["context"], dict):
        raise ValueError("expected lifecycle context object")
    result = {"schema": 1, "execution_permitted": False, "native_continuity_untouched": True}
    blockers = [key for key in BLOCKERS if operations[key]]
    if blockers or record["recent_compaction"]:
        return result | {"decision": "DEFER", "reasons": blockers or ["cooldown"]}

    metrics = record["context"].get("context_metrics", {})
    if not isinstance(metrics, dict) or metrics.keys() - METRICS:
        raise ValueError("unexpected runtime context metric")
    # Legacy flattened counters are not a measurement source for this controller.
    if record["context"].keys() & METRICS:
        raise ValueError("runtime counters must be in context_metrics")
    recovery = None
    if record["checkpoint"] is not None:
        recovery = restore(record["checkpoint"], workspace, policy_sha256=policy_sha256, as_of=as_of)
    checkpoint_ready = recovery is not None and recovery["recoverable"]
    context = record["context"] | {"checkpoint_status": "verified" if checkpoint_ready else "invalid"}
    if context.get("transition_observed") is True and not checkpoint_ready:
        return result | {"decision": "VERIFY_RECOVERY", "reasons": ["checkpoint_unavailable_or_invalid"]}
    advice = lifecycle_advice(context)
    decision = advice["recommendation"]
    if decision == "CONSIDER_NATIVE_COMPACTION":
        decision = "COMPACT_RECOMMENDED"
    return result | {"decision": decision, "reasons": [advice["reason"]],
                     "checkpoint_revalidated": checkpoint_ready}
