"""App Server worker protocol on a separately initialized foreground transport."""

import json
from pathlib import Path
from time import monotonic

from cro_app_transport import WorkerCancelled
from cro_execution import validate_settings, INPUT_LIMIT, OUTPUT_LIMIT
from cro_observe_store import atomic_write

def _diagnostic_label(value):
    if isinstance(value, str) and len(value) <= 64 and all(c.isalnum() or c in "._-" for c in value):
        return value
    if isinstance(value, dict) and len(value) == 1:
        return _diagnostic_label(next(iter(value)))
    return None


def run(connection, *, workspace, prompt, model, reasoning, timeout, authorize, cancelled,
        now=monotonic, text_only=False, checkpoint=None):
    """Start one ephemeral read-only worker on a dedicated activated connection."""
    validate_settings(model, reasoning)
    cwd = Path(workspace).resolve(strict=True)
    if (not cwd.is_dir() or not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= getattr(connection, "turn_input_bytes", INPUT_LIMIT)
            or type(timeout) not in (int, float) or not 0 < timeout <= 3600):
        raise ValueError("invalid App Server worker inputs")
    requested = {"model": model, "reasoning": reasoning}
    result = {"adapter": "codex_app_server", "requested": requested, "effective": None,
              "answer": None, "usage": None, "quality": None, "native_usage_updates": 0}
    if not connection.activated_worker or authorize(cwd, requested, prompt.encode()) is not True:
        return result | {"status": "BLOCKED"}
    if cancelled():
        return result | {"status": "CANCELLED"}

    deadline = now() + timeout
    thread_id = turn_id = None
    outcome = "RECOVERY_REQUIRED"

    def save(status):
        if checkpoint is not None:
            atomic_write(checkpoint, json.dumps(result | {"status": status}, ensure_ascii=False).encode())

    try:
        started = connection.request("thread/start", {
            "cwd": str(cwd), "ephemeral": True, "sandbox": "read-only",
            "approvalPolicy": "never", "model": model, "config": {"model_reasoning_effort": reasoning},
        }, deadline)
        thread_id = started["thread"]["id"]
        configured = {"model": started.get("model"), "reasoning": started.get("reasoningEffort")}
        result["configured"] = configured
        if started.get("isolatedDynamicTools") is True and getattr(connection, "isolated_thread", False):
            result["native_isolation_confirmed"] = True
        if not isinstance(thread_id, str) or not thread_id:
            return result | {"status": outcome}
        if configured != requested:
            return result | {"status": "SETTINGS_MISMATCH"}
        if cancelled():
            return result | {"status": "CANCELLED"}
        turn = connection.request("turn/start", {
            "threadId": thread_id, "input": [{"type": "text", "text": prompt, "text_elements": []}],
            "model": model, "effort": reasoning,
        }, deadline)
        turn_id = turn["turn"]["id"]
        if not isinstance(turn_id, str) or not turn_id:
            return result | {"status": outcome}
        result.update(turn_accepted=True, thread_id=thread_id, turn_id=turn_id)
        save("RUNNING")
        event_count = 0
        while True:
            if cancelled():
                outcome = "CANCELLED"
                break
            if now() >= deadline:
                outcome = "TIMEOUT"
                break
            event = connection.receive(deadline)
            event_count += 1
            result["native_event_count"] = event_count
            if not isinstance(event, dict):
                result["failure_kind"] = "event_stream_closed"
                break
            params = event.get("params")
            if not isinstance(params, dict) or params.get("threadId") != thread_id:
                continue
            if event.get("method") == "error" and params.get("turnId") == turn_id:
                error_payload = params.get("error")
                if isinstance(error_payload, dict):
                    result["runtime_error_code"] = _diagnostic_label(error_payload.get("codexErrorInfo"))
                result["will_retry"] = params.get("willRetry") is True
                save("RUNNING")
            if event.get("method") == "model/rerouted" and params.get("turnId") == turn_id:
                result["rerouted"] = True
                outcome = "SETTINGS_MISMATCH"
                break
            if (text_only and event.get("method") in ("item/started", "item/completed")
                    and params.get("turnId") == turn_id
                    and (params.get("item") or {}).get("type") not in ("agentMessage", "userMessage", "reasoning")):
                result["failure_kind"] = "unexpected_text_only_item"
                result["unexpected_item_type"] = _diagnostic_label((params.get("item") or {}).get("type"))
                outcome = "RECOVERY_REQUIRED"
                break
            if event.get("method") == "item/completed" and params.get("turnId") == turn_id:
                item = params.get("item")
                if isinstance(item, dict) and item.get("type") == "agentMessage":
                    answer = item.get("text")
                    if not isinstance(answer, str) or len(answer.encode()) > OUTPUT_LIMIT:
                        result["failure_kind"] = "unusable_answer"
                        break
                    result["answer"] = answer
                    save("RUNNING")
            if event.get("method") == "thread/tokenUsage/updated" and params.get("turnId") == turn_id:
                usage = params.get("tokenUsage")
                total = usage.get("total") if isinstance(usage, dict) else None
                if isinstance(total, dict):
                    observed_usage = {
                        key: total[key] for key in ("inputTokens", "cachedInputTokens", "outputTokens",
                                                    "reasoningOutputTokens", "totalTokens")
                        if type(total.get(key)) is int and total[key] >= 0
                    } or None
                    if observed_usage is not None and observed_usage != result["usage"]:
                        result["native_usage_updates"] += 1
                    result["usage"] = observed_usage
            if event.get("method") == "turn/completed":
                observed = params.get("turn")
                if isinstance(observed, dict) and observed.get("id") == turn_id:
                    result["terminal_status"] = _diagnostic_label(observed.get("status"))
                    error = observed.get("error")
                    if isinstance(error, dict):
                        result["runtime_error_code"] = _diagnostic_label(error.get("codexErrorInfo"))
                    outcome = {"completed": "COMPLETED", "interrupted": "CANCELLED"}.get(
                        observed.get("status"), "RECOVERY_REQUIRED",
                    )
                    break
    except WorkerCancelled:
        outcome = "CANCELLED"
    except TimeoutError:
        outcome = "TIMEOUT"
    except (OSError, ValueError, TypeError, KeyError) as error:
        result["failure_kind"] = type(error).__name__
    finally:
        if outcome != "COMPLETED" and thread_id and turn_id:
            try:
                connection.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, now() + 1)
            except (OSError, ValueError, WorkerCancelled):
                pass
        save(outcome)
        connection.close()
    return result | {"status": outcome}
