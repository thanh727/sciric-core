"""Foreground task handoff with a deterministic artifact-verification adapter."""

from hashlib import sha256
import json
from pathlib import Path
from time import monotonic

from cro_checkpoint import _inside_digest
from cro_execution import MODEL
from cro_execution_state import execute_once
from cro_retrieval import SHA

FIELDS = {"schema", "task", "workspace", "adapter", "capabilities", "budget_seconds",
          "artifacts", "deliverable", "quality_gates", "independent_review", "requested_worker"}
ADAPTERS = ("local_verify_artifacts", "in_place", "codex_cli", "codex_app_server", "native_agent", "native_imagegen")


def _identifier(value):
    return isinstance(value, str) and MODEL.fullmatch(value) is not None


def handoff(document, workspace):
    if (not isinstance(document, dict) or document.keys() != FIELDS
            or document["schema"] != "cro.foreground.v1"):
        raise ValueError("invalid foreground handoff")
    if document["workspace"] != str(workspace.resolve(strict=True)):
        raise ValueError("foreground handoff workspace mismatch")
    if (not _identifier(document["task"]) or document["adapter"] not in ADAPTERS
            or not _identifier(document["deliverable"])
            or type(document["budget_seconds"]) is not int
            or not 1 <= document["budget_seconds"] <= 3600
            or type(document["independent_review"]) is not bool):
        raise ValueError("invalid foreground identity, adapter or budget")
    for key in ("capabilities", "quality_gates"):
        values = document[key]
        if not isinstance(values, list) or not 1 <= len(values) <= 32 or not all(map(_identifier, values)):
            raise ValueError("invalid foreground requirements")
    references = document["artifacts"]
    if not isinstance(references, list) or not 1 <= len(references) <= 16:
        raise ValueError("expected bounded evidence references")
    for reference in references:
        if (not isinstance(reference, dict) or set(reference) != {"path", "sha256"}
                or not isinstance(reference["path"], str) or len(reference["path"]) > 1024
                or not isinstance(reference["sha256"], str) or not SHA.fullmatch(reference["sha256"])):
            raise ValueError("invalid foreground evidence reference")
    if document["adapter"] == "local_verify_artifacts" and (
            document["requested_worker"] is not None or document["capabilities"] != ["artifact-verification"]
            or document["deliverable"] != "artifact-verification-receipt"):
        raise ValueError("local adapter cannot meet this contract")
    return document


def execute_local(document, workspace, ledger, *, authorize, verify, cancelled):
    plan = handoff(document, workspace)
    if plan["adapter"] != "local_verify_artifacts":
        raise ValueError("this entry point executes only deterministic artifact verification")

    def dispatch():
        if cancelled():
            return {"adapter": plan["adapter"], "status": "CANCELLED"}
        deadline = monotonic() + plan["budget_seconds"]
        checks = []
        for reference in plan["artifacts"]:
            if cancelled():
                return {"adapter": plan["adapter"], "status": "CANCELLED"}
            checks.append(_inside_digest(workspace, reference["path"]) == reference["sha256"])
            if monotonic() >= deadline:
                return {"adapter": plan["adapter"], "status": "TIMEOUT"}
        return {"adapter": plan["adapter"], "status": "COMPLETED", "checks": checks}

    return execute_once(
        ledger, plan["task"], plan=plan | {"execution_mode": "LOCAL"},
        authorize=authorize, budget=lambda _: True, dispatch=dispatch,
        verify=lambda receipt: all(receipt["checks"]) and verify(plan, receipt) is True,
    )


def handoff_digest(document):
    return sha256(json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def native_handoff(document, workspace, *, selected_resource):
    """Prepare a reviewable foreground request without invoking any native tool."""
    from cro_execution import validate_settings

    task = handoff(document, workspace)
    if task["adapter"] not in ("in_place", "native_agent", "native_imagegen") or not _identifier(selected_resource):
        raise ValueError("expected a native handoff and resource identifier")
    requested = task["requested_worker"]
    if task["adapter"] in ("in_place", "native_agent") and requested is not None:
        if not isinstance(requested, dict) or set(requested) != {"model", "reasoning"}:
            raise ValueError("invalid requested worker settings")
        validate_settings(requested["model"], requested["reasoning"])
    if task["adapter"] == "native_imagegen" and requested is not None:
        raise ValueError("native ImageGen does not accept worker model settings")
    for reference in task["artifacts"]:
        if _inside_digest(workspace, reference["path"]) != reference["sha256"]:
            raise ValueError("native handoff evidence changed")
    body = {"schema": "cro.native.handoff.v1", "task": task, "resource": selected_resource}
    digest = handoff_digest(body)
    return body | {"handoff_id": digest, "status": "FOREGROUND_AUTHORIZATION_REQUIRED", "dispatched": False}


def accept_native_receipt(document, workspace, *, selected_resource, receipt, authorize, review):
    """Verify binding and artifact integrity before independent acceptance."""
    request = native_handoff(document, workspace, selected_resource=selected_resource)
    if (not isinstance(receipt, dict) or set(receipt) != {"handoff_id", "artifact", "effective"}
            or receipt["handoff_id"] != request["handoff_id"]):
        raise ValueError("native receipt does not bind the foreground handoff")
    if authorize(request) is not True:
        return {"status": "BLOCKED", "effective": None}
    artifact = receipt["artifact"]
    if (not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}
            or not isinstance(artifact["path"], str) or not isinstance(artifact["sha256"], str)
            or not SHA.fullmatch(artifact["sha256"])
            or _inside_digest(workspace, artifact["path"]) != artifact["sha256"]):
        raise ValueError("invalid or changed deliverable")
    # The receipt author cannot establish effective settings or independent quality.
    witness = review(request, receipt)
    if not isinstance(witness, dict) or witness.get("quality_accepted") is not True:
        return {"status": "QUALITY_REJECTED", "effective": None}
    effective = witness.get("verified_effective")
    expected = request["task"]["requested_worker"]
    if expected is not None and effective is None:
        return {"status": "SETTINGS_UNVERIFIED", "effective": None}
    if expected is not None and effective != expected:
        return {"status": "SETTINGS_MISMATCH", "effective": effective}
    return {"status": "VERIFIED", "effective": effective, "artifact": artifact}
