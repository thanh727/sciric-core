"""App-server compaction lifecycle for an exclusively managed thread."""

import re

from cro_checkpoint import restore
from cro_compaction import decide
from cro_release_profile import installed_restricted

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)
MAX_MESSAGES = 256


def run(connection, *, thread_id, request_id, snapshot, workspace, policy_sha256,
        as_of, authorize, now, timeout=30, progress=lambda *_: None,
        event_matches=lambda *_: True):
    """Use a trusted bounded transport on a thread owned by this foreground run.

    The transport supplies deadline-aware receive(), an exclusive thread lease,
    and the verified activation state. The caller supplies independent authority.
    A successful RPC response acknowledges submission only.
    """
    if installed_restricted():
        return {"status": "SAFE_DEFERRED", "reason": "observe_advisory_release", "native_compaction": "unchanged"}
    if (not isinstance(thread_id, str) or not IDENTIFIER.fullmatch(thread_id)
            or type(request_id) is not int or request_id < 1
            or type(timeout) not in (int, float) or not 0 < timeout <= 300):
        raise ValueError("invalid compaction request identity or deadline")
    if not connection.owns_active_control(thread_id):
        return {"status": "BLOCKED", "reason": "no activated exclusive thread control"}
    decision = decide(snapshot, workspace=workspace, policy_sha256=policy_sha256, as_of=as_of)
    if decision["decision"] != "COMPACT_RECOMMENDED":
        return {"status": "DEFERRED", "decision": decision["decision"]}
    if authorize(thread_id, request_id, snapshot["checkpoint"]["state_sha256"]) is not True:
        return {"status": "BLOCKED", "reason": "authorization missing"}
    progress("COMPACTION_RECOMMENDED")
    progress("COMPACTION_AUTHORIZED")
    deadline = now() + timeout
    acknowledged = False
    event_ids = set()
    try:
        progress("COMPACTION_REQUESTED")
        connection.send({"id": request_id, "method": "thread/compact/start",
                         "params": {"threadId": thread_id}}, deadline)
        for _ in range(MAX_MESSAGES):
            if now() >= deadline:
                break
            message = connection.receive(deadline)
            if not isinstance(message, dict):
                break
            if "method" not in message and type(message.get("id")) is int and message["id"] == request_id:
                if "error" in message or not isinstance(message.get("result"), dict):
                    return {"status": "RECOVERY_REQUIRED", "reason": "request failed"}
                if not acknowledged:
                    progress("COMPACTION_ACKNOWLEDGED")
                acknowledged = True
            params = message.get("params")
            if (message.get("method") == "item/completed" and isinstance(params, dict)
                    and params.get("threadId") == thread_id):
                item = params.get("item")
                if (isinstance(item, dict) and item.get("type") == "contextCompaction"
                        and isinstance(item.get("id"), str) and isinstance(params.get("turnId"), str)
                        and event_matches(request_id, params) is True):
                    event_ids.add((params["turnId"], item["id"]))
            if acknowledged and len(event_ids) == 1:
                progress("COMPACTION_OBSERVED")
                recovery = restore(snapshot["checkpoint"], workspace, policy_sha256=policy_sha256,
                                   as_of=connection.recovery_timestamp())
                if not recovery["recoverable"]:
                    return {"status": "RECOVERY_REQUIRED", "reasons": recovery["reasons"]}
                turn_id, item_id = next(iter(event_ids))
                progress("CHECKPOINT_REVALIDATED", turn_id, item_id)
                return {"status": "CHECKPOINT_REVALIDATED", "turn_id": turn_id, "item_id": item_id,
                        "correlation": "exclusive_thread", "restored_state": recovery["restored_state"]}
            if len(event_ids) > 1:
                break
    except (OSError, ValueError):
        pass
    return {"status": "RECOVERY_REQUIRED", "reason": "compaction completion unconfirmed"}


def verify_restoration(result, *, restore_context, attest, pause, progress=lambda *_: None):
    """Verify a foreground recovery handoff using an independently supplied witness."""
    if not isinstance(result, dict) or result.get("status") != "CHECKPOINT_REVALIDATED":
        return {"status": "RECOVERY_REQUIRED"}
    checkpoint = result["restored_state"]
    expected = {"checkpoint_sha256": checkpoint["state_sha256"], "turn_id": result["turn_id"],
                "goal_preserved": True, "approvals_preserved": True, "references_preserved": True}
    try:
        restored = restore_context(checkpoint, result["turn_id"])
        if restored is True:
            progress("CONTEXT_RESTORED")
        if restored is True and attest(expected.copy()) == expected:
            progress("RECOVERY_VERIFIED")
            return {"status": "RECOVERY_VERIFIED", "checkpoint_sha256": expected["checkpoint_sha256"]}
    except (OSError, ValueError):
        pass
    pause(expected["checkpoint_sha256"])
    return {"status": "RECOVERY_REQUIRED", "checkpoint_sha256": expected["checkpoint_sha256"]}
