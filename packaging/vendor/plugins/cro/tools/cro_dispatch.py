"""Foreground entry point for an independently authorized worker attempt."""

from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from cro_app_transport import AppTransport, WorkerCancelled
from cro_app_worker import run as app_worker
from cro_execution import run_cli
from cro_execution_authority import authorized, intent_digest
from cro_execution_state import execute_once
from cro_model_policy import disallowed_explicit
from cro_release_profile import installed_restricted


def worker(intent, *, workspace, executable, prompt, ledger, governing_lookup,
           available, budget, review, cancelled, clock=lambda: datetime.now(timezone.utc)):
    """Execute a bound worker request and record metadata without retaining output.

    The host supplies trusted runtime availability and the authorization lookup.
    No model, resource, or runtime setting is promoted from task text alone.
    """
    if installed_restricted():
        return {"status": "BLOCKED", "reason": "observe_advisory_release"}
    intent_digest(intent)
    if disallowed_explicit(intent["settings"]):
        return {"status": "BLOCKED", "reason": "owner_model_policy"}
    if intent["adapter"] not in ("codex_cli", "codex_app_server"):
        raise ValueError("unsupported worker adapter")
    if intent["sensitivity"] != "public":
        return {"status": "BLOCKED", "reason": "worker_confinement_unverified",
                "eligible_alternatives": ["local_verify_artifacts", "in_place"]}
    binary = Path(executable)
    if not binary.is_absolute():
        raise ValueError("worker runtime path must be absolute")
    settings = intent["settings"]
    plan = {"execution_mode": "DELEGATE", "recommended_settings": settings}
    execution = intent["execution"]

    def approved(*_):
        return authorized(intent, workspace=workspace, governing_lookup=governing_lookup,
                          available=lambda adapter, resource, settings: available(adapter, resource, settings, binary),
                          now=clock(), prompt=prompt)

    def dispatch():
        if cancelled():
            return {"status": "CANCELLED"}
        if not approved():
            return {"status": "BLOCKED"}
        timeout = intent["budget_seconds"]
        common = {"workspace": workspace, "prompt": prompt, "model": settings["model"],
                  "reasoning": settings["reasoning"], "authorize": approved, "cancelled": cancelled}
        if intent["adapter"] == "codex_cli":
            return run_cli(executable, **common, timeout=timeout)
        deadline = monotonic() + timeout
        try:
            with AppTransport(executable, workspace, deadline=deadline,
                              activated_worker=True, cancelled=cancelled) as transport:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return {"status": "TIMEOUT"}
                result = app_worker(transport, **common, timeout=remaining)
                return result | {"duration_ms": round((monotonic() - (deadline - timeout)) * 1000, 3)}
        except WorkerCancelled:
            return {"status": "CANCELLED"}
        except TimeoutError:
            return {"status": "TIMEOUT"}
        except OSError:
            return {"status": "UNAVAILABLE"}

    return execute_once(ledger, execution, plan=plan, authorize=approved,
                        budget=lambda _: budget(intent), dispatch=dispatch, verify=review)


def foreground(intent, document, *, workspace, ledger, governing_lookup, available,
               reviewed, cancelled, receipt=None, clock=lambda: datetime.now(timezone.utc)):
    """Authorize an exact local or native foreground handoff and its return."""
    from cro_foreground import (accept_native_receipt, execute_local, handoff, handoff_digest,
                                native_handoff)

    intent_digest(intent)
    if disallowed_explicit(intent["settings"]):
        return {"status": "BLOCKED", "reason": "owner_model_policy"}
    task = handoff(document, workspace)
    if (intent["handoff_sha256"] != handoff_digest(task)
            or intent["task"] != task["task"] or intent["adapter"] != task["adapter"]
            or intent["input"] != task["artifacts"] or intent["settings"] != task["requested_worker"]
            or intent["budget_seconds"] != task["budget_seconds"]):
        return {"status": "BLOCKED"}

    def approved(*_):
        return authorized(intent, workspace=workspace, governing_lookup=governing_lookup,
                          available=available, now=clock())

    if cancelled():
        return {"status": "CANCELLED"}
    if not approved():
        return {"status": "BLOCKED"}
    if task["adapter"] == "local_verify_artifacts":
        if intent["execution"] != task["task"]:
            raise ValueError("local execution identity must bind the task")
        return execute_local(task, workspace, ledger, authorize=approved, verify=reviewed, cancelled=cancelled)
    if receipt is None:
        return native_handoff(task, workspace, selected_resource=intent["resource"])
    return accept_native_receipt(task, workspace, selected_resource=intent["resource"], receipt=receipt,
                                 authorize=approved, review=reviewed)
