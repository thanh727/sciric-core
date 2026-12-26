"""Project the metadata of explicit Codex app-server lifecycle deliveries."""

from .registry import validate

TURN_EVENTS = {
    "completed": ("task", "pending"),
    "failed": ("task", "pending"),
    "interrupted": ("interrupted", "pending"),
}


def project(method, params, *, workspace, runtime_version, source_digest, basis="unverified"):
    """Project an enrolled thread's delivery without using its items or errors.

    The caller attributes the delivery to an enrolled workspace. Thread lifecycle
    metadata has no skill-use proof, so it is recorded in a runtime-only scope.
    """
    if not isinstance(params, dict):
        raise ValueError("Expected notification parameters")
    if method == "turn/completed":
        turn = params.get("turn")
        if not isinstance(turn, dict) or not isinstance(turn.get("status"), str):
            raise ValueError("Expected a supported Turn object")
        if turn["status"] not in TURN_EVENTS:
            raise ValueError("Expected a terminal turn status")
        task = turn.get("id")
        event, outcome = TURN_EVENTS[turn["status"]]
    elif method == "thread/closed":
        task = "thread"
        event, outcome = "closure", "pending"
    else:
        raise ValueError("Unsupported lifecycle method")

    receipt = {
        "schema": "cee.receipt.v1",
        "workspace": workspace,
        "package": "codex-runtime",
        "skill": "lifecycle",
        "version": runtime_version,
        "source_digest": source_digest,
        "session": params.get("threadId"),
        "task": task,
        "event": event,
        "usage": "uncertain",
        "outcome": outcome,
        "basis": basis,
    }
    validate(receipt)
    return receipt


def reconcile(turns, thread_id, *, workspace, runtime_version, source_digest, basis="unverified"):
    """Yield terminal turns from an already scoped snapshot.

    Active turns and snapshots without a terminal event imply no closure.
    Reconciliation reuses the live receipt shape for registry deduplication.
    """
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        status = turn.get("status")
        if not isinstance(status, str) or status not in TURN_EVENTS:
            continue
        yield project(
            "turn/completed",
            {"threadId": thread_id, "turn": turn},
            workspace=workspace,
            runtime_version=runtime_version,
            source_digest=source_digest, basis=basis,
        )
