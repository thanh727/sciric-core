"""Durable handoff between SciRIC and an active Codex session."""

from pathlib import Path
from secrets import token_hex

from .contracts import SCHEMA, digest, json_digest, task_result
from .registry import load_json
from .state import locked, put_json


def check_artifacts(artifacts, workspace, *, outputs=False):
    seen = set()
    for artifact in artifacts:
        name = artifact["id"]
        if name in seen:
            raise ValueError(f"duplicate artifact ID: {name}")
        seen.add(name)
        path = (workspace / artifact["path"]).resolve()
        if outputs and not path.is_relative_to(workspace):
            raise ValueError(f"output is outside the workspace: {name}")
        if not path.is_file() or digest(path) != artifact["sha256"]:
            raise ValueError(f"artifact has changed or is missing: {name}")


def pending(request, ticket, findings=()):
    return task_result(dict(
        schema=SCHEMA, id=request["id"], status="pending", outputs=[], evidence=[],
        open_findings=list(findings), usage={"tokens": None}, resume=ticket,
    ))


def new_checkpoint(request, identity, route, workspace, repair=None):
    ticket = token_hex(24)
    findings = repair["findings"] if repair else ()
    return dict(
        schema=SCHEMA, request=identity, workspace=str(workspace), route=route,
        brief=json_digest({key: request[key] for key in ("goal", "acceptance")}),
        handoff_id=ticket, repair=repair, receipt=None,
        result=pending(request, ticket, findings),
    )


def view(record, request, action):
    result = record["result"]
    value = {"result": result, **record["route"]["display"]}
    if result["status"] != "completed":
        repair = record["repair"]
        value["handoff"] = dict(
            action=action, handoff_id=record["handoff_id"],
            workspace=record["workspace"], request=request,
            repair_finding=repair["finding"] if repair else None,
            repair_evidence=repair["evidence"] if repair else [],
        )
    return value


def record_result(record, request, delivery, workspace):
    if type(delivery) is not dict or set(delivery) != {"handoff_id", "result"}:
        raise ValueError("host delivery requires handoff_id and result")
    result = task_result(delivery["result"])
    if result["id"] != request["id"] or result["status"] == "routed":
        raise ValueError("host result must match this task and record an execution status")
    if result["status"] == "completed" and result["resume"] is not None:
        raise ValueError("a completed result cannot have a resume checkpoint")
    if not result["evidence"]:
        raise ValueError("host result requires evidence of the outcome or checkpoint")
    if len(set(result["open_findings"])) != len(result["open_findings"]):
        raise ValueError("host result contains duplicate finding IDs")
    identity = json_digest(delivery)
    if record["receipt"] == identity:
        check_artifacts(record["result"]["outputs"], workspace, outputs=True)
        return False
    if record["result"]["status"] == "completed" or delivery["handoff_id"] != record["handoff_id"]:
        raise ValueError("host evidence is stale or does not match the current handoff")
    repair = record["repair"]
    before = set(record["result"]["open_findings"])
    after = set(result["open_findings"])
    closed = before - after
    if closed and (repair is None or closed != {repair["finding"]}):
        raise ValueError("close findings through an explicit finding repair")
    if repair and repair["finding"] not in after:
        if evidence_ids(result["evidence"]) <= set(record.get("evidence_history", [])) | evidence_ids(repair["evidence"]):
            raise ValueError("closing a finding requires fresh verification evidence")
    if result["status"] == "completed" and after:
        raise ValueError("open findings require resolution before task completion")
    if repair:
        output_paths = {item["id"]: item["path"] for item in result["outputs"]}
        if any(output_paths.get(item["id"]) != item["path"] for item in repair.get("outputs", [])):
            raise ValueError("repair must preserve the previous output IDs and paths")
    check_artifacts(result["outputs"], workspace, outputs=True)
    # The core owns the next checkpoint. A host may point to its own native checkpoint in evidence.
    ticket = token_hex(24)
    record.update(handoff_id=ticket, receipt=identity,
                  evidence_history=sorted(set(record.get("evidence_history", [])) | evidence_ids(result["evidence"])),
                  result=result | {"resume": None if result["status"] == "completed" else ticket})
    return True


def run(root, request, route, *, workspace, resume=False, repair=None, delivery=None):
    """Record one action without launching a second native host."""
    work = root / "runs"
    location = work / f"{request['id']}.json"
    identity = json_digest(request)
    with locked(work):
        if callable(route):
            route = route()
        check_artifacts(request["inputs"], workspace)
        record = load_json(location) if location.exists() else None
        if record is None:
            if resume or repair or delivery is not None:
                raise ValueError("no existing handoff for this task")
            record = new_checkpoint(request, identity, route, workspace)
            put_json(location, record)
            return view(record, request, "execute")
        if record["workspace"] != str(workspace):
            raise ValueError("workspace changed for this task")
        if record["route"]["authorization"] != route["authorization"]:
            raise ValueError("the task's module, capability, permissions or limits changed")
        if record["route"] != route:
            raise ValueError("pinned route changed for this task")
        if repair is not None:
            active = record["repair"]
            if active and active["finding"] == repair and record["request"] == identity:
                check_artifacts(record["result"]["outputs"], workspace, outputs=True)
                return view(record, request, "inspect")
            prior = record["result"]
            if repair not in prior["open_findings"]:
                raise ValueError("repair requires an open finding on the current task")
            brief = json_digest({key: request[key] for key in ("goal", "acceptance")})
            if record.get("brief", brief) != brief:
                raise ValueError("task goal and acceptance criteria must stay the same during repair")
            history = set(record.get("evidence_history", [])) | evidence_ids(prior["evidence"])
            record = new_checkpoint(request, identity, route, workspace, repair=dict(
                finding=repair, findings=prior["open_findings"], evidence=prior["evidence"], outputs=prior["outputs"],
            ))
            record["evidence_history"] = sorted(history)
            put_json(location, record)
            return view(record, request, "repair")
        if record["request"] != identity:
            raise ValueError("task request changed; start a new task or repair an open finding")
        if delivery is not None:
            if record_result(record, request, delivery, workspace):
                put_json(location, record)
            return view(record, request, "inspect")
        check_artifacts(record["result"]["outputs"], workspace, outputs=True)
        if resume and record["result"]["status"] in {"blocked", "failed"}:
            ticket = token_hex(24)
            record.update(handoff_id=ticket, receipt=None)
            record["result"].update(status="pending", resume=ticket)
            put_json(location, record)
            return view(record, request, "resume")
        return view(record, request, "inspect")


def request_authorization(request):
    return {key: request[key] for key in ("module", "capability", "permissions", "limits")}


def evidence_ids(evidence):
    return {json_digest(item) for item in evidence}
