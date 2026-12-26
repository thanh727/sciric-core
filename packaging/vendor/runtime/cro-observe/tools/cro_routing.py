"""Capability-first routing contract. Pure dispatch planning and synthetic mocks."""

import re

from cro_model_policy import POLICY, advisory_settings

ADAPTERS = ("local", "native_subagent", "codex_cli", "app_server")
EXECUTION_MODES = ("LOCAL", "IN_PLACE", "DELEGATE", "ESCALATE")
CAPABILITIES = frozenset(("deterministic_extraction","rendering","scientific_reasoning","statistical_analysis",
                         "academic_writing","independent_review","visual_understanding","art_direction",
                         "creative_production","software_engineering"))
TASK_LISTS = ("capabilities","input_modalities","output_modalities","tools","quality_gates","environments")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,95}\Z")
EFFORTS = ("none","minimal","low","medium","high","xhigh","max","ultra")
EVIDENCE_STAGES = ("observed","hypothesis","reviewed","confirmed","candidate_policy","validated_policy")


def _identifier(value):
    return isinstance(value,str) and IDENT.fullmatch(value) is not None


def _identifiers(value):
    return isinstance(value,list) and len(value)<=24 and all(_identifier(x) for x in value) and len(set(value))==len(value)


def _schema(record):
    if not isinstance(record,dict) or type(record.get("schema")) is not int or record["schema"]!=1:
        raise ValueError("expected schema 1 descriptor")


def settings_contract(value):
    if value is None:
        return None
    if (not isinstance(value,dict) or set(value)!={"model","reasoning"} or
        (value["model"] is not None and not _identifier(value["model"])) or
        (value["reasoning"] is not None and value["reasoning"] not in EFFORTS)):
        raise ValueError("invalid model and reasoning settings")
    return value


def task_contract(task):
    _schema(task)
    keys = {"schema","package","task","complexity","risk","independent_review","sensitivity",
            "budget","preserve_output_detail","allow_fallback","allow_escalation","initiator","parent",
            "requested_worker",*TASK_LISTS}
    if set(task)-{"performance_conditions"}!=keys or not all(_identifier(task[k]) for k in ("package","task")):
        raise ValueError("invalid capability descriptor fields")
    if not all(_identifiers(task[k]) for k in TASK_LISTS):
        raise ValueError("invalid task capability, gate or environment list")
    if not task["capabilities"] or not task["quality_gates"] or not task["environments"]:
        raise ValueError("required capabilities, quality gates and environments cannot be empty")
    if not all(type(task[k]) is bool for k in ("independent_review","preserve_output_detail","allow_fallback","allow_escalation")):
        raise ValueError("invalid task policy flag")
    if not task["preserve_output_detail"]:
        raise ValueError("the output-detail requirement cannot be waived by routing")
    if task["complexity"] not in ("low","medium","high") or task["risk"] not in ("low","medium","high"):
        raise ValueError("invalid task complexity or risk")
    if task["sensitivity"] not in ("public","internal","restricted"):
        raise ValueError("invalid task sensitivity")
    if task["initiator"] not in ("desktop","cli"):
        raise ValueError("invalid parent surface")
    settings_contract(task["parent"])
    worker=settings_contract(task["requested_worker"])
    if worker is not None and (worker["model"] is None or worker["reasoning"] is None):
        raise ValueError("an explicit worker request specifies both model and reasoning")
    if task.get("performance_conditions") is not None and not _identifier(task["performance_conditions"]):
        raise ValueError("invalid comparison conditions")
    budget=task["budget"]
    if budget is not None and (not isinstance(budget,dict) or set(budget)!={"owner_approved","max_seconds"}
        or budget["owner_approved"] is not True or type(budget["max_seconds"]) is not int or budget["max_seconds"]<=0):
        raise ValueError("budget must be owner-approved with a positive time limit")
    return task


def registry(record, kind):
    _schema(record)
    if set(record)!={"schema","kind","version","entries"} or record["kind"]!=kind or not _identifier(record["version"]):
        raise ValueError("invalid registry or version")
    entries=record["entries"]
    if not isinstance(entries,list) or len(entries)>128 or any(not isinstance(x,dict) for x in entries):
        raise ValueError("invalid registry entries")
    if kind=="capability":
        names=[x.get("id") for x in entries]
        if not all(_identifier(x) for x in names) or len(names)!=len(set(names)):
            raise ValueError("duplicate or invalid capability")
    if kind=="model":
        identifiers=[x.get("id") for x in entries]
        if not all(_identifier(x) for x in identifiers) or len(identifiers)!=len(set(identifiers)):
            raise ValueError("invalid capability candidate ID")
        for row in entries:
            if row.get("execution") not in ADAPTERS or not _identifier(row.get("environment")):
                raise ValueError("invalid execution registry entry")
            for key in ("capabilities","input_modalities","output_modalities","tools","sensitivities","efforts"):
                if row.get(key) is not None and not _identifiers(row[key]):
                    raise ValueError("invalid or unverified capability dimension")
            if row.get("efforts") is not None and not set(row["efforts"])<=set(EFFORTS):
                raise ValueError("unknown reasoning effort")
            if row.get("execution")!="local" and not _identifier(row.get("model")):
                raise ValueError("model execution requires an identified model")
            for key in ("account_access","configured_permission","independent_review"):
                if row.get(key) is not None and type(row[key]) is not bool:
                    raise ValueError("invalid availability field")
            if row.get("evidence") not in ("official","installed_schema","verified_local","unknown"):
                raise ValueError("invalid compatibility evidence")
    if kind=="performance":
        for row in entries:
            if row.get("verification") not in ("unverified","verified","rejected") or not all(
                    _identifier(row.get(k)) for k in ("resource","task","runtime","rubric","conditions","provenance")):
                raise ValueError("invalid performance evidence provenance")
            if type(row.get("accepted")) is not bool or type(row.get("sample_size")) is not int or row["sample_size"]<1:
                raise ValueError("invalid sample or acceptance result")
            for field in ("seconds","retries","rework","input_tokens","cached_input_tokens","output_tokens"):
                if row.get(field) is not None and (type(row[field]) is not int or row[field]<0):
                    raise ValueError("invalid performance measure")
    return entries


def allocate(task, capabilities, models, performance, *, enforce_model_policy=False):
    task_contract(task)
    known={x["id"] for x in registry(capabilities,"capability")}
    options=registry(models,"model")
    measurements=registry(performance,"performance")
    compatible=[]
    required_settings = advisory_settings(task) if enforce_model_policy else None
    for candidate in options:
        if not set(task["capabilities"])<=known or candidate["environment"] not in task["environments"]:
            continue
        if candidate.get("account_access") is not True or candidate.get("configured_permission") is not True:
            continue
        if candidate.get("evidence") not in ("installed_schema","verified_local"):
            continue
        if any(not set(task[k])<=set(candidate.get(k) or ()) for k in ("capabilities","input_modalities","output_modalities","tools")):
            continue
        if task["sensitivity"] not in (candidate.get("sensitivities") or ()):
            continue
        if task["independent_review"] and candidate.get("independent_review") is not True:
            continue
        effort=candidate.get("required_effort")
        if candidate["execution"]!="local" and (effort is None or effort not in (candidate.get("efforts") or ())):
            continue
        if (enforce_model_policy and candidate["execution"] != "local"
                and (required_settings is None
                     or {"model": candidate.get("model"), "reasoning": effort} != required_settings)):
            continue
        request=task["requested_worker"]
        if request is not None and candidate["execution"]!="local" and (
            request["model"]!=candidate.get("model") or request["reasoning"]!=effort):
            continue
        evidence=[x for x in measurements if x["resource"]==candidate["id"] and x["task"]==task["task"]
                  and x["verification"]=="verified" and x["accepted"] and x["runtime"]==candidate.get("runtime")
                  and x["rubric"] in task["quality_gates"]
                  and x["conditions"]==task.get("performance_conditions")]
        seconds=[x["seconds"] for x in evidence if x.get("seconds") is not None]
        budget=task["budget"]
        if budget and (not seconds or max(seconds)>budget["max_seconds"]):
            continue
        compatible.append((candidate["execution"]!="local",not evidence,not seconds,max(seconds) if seconds else 0,
                           candidate["id"],candidate))
    compatible.sort(key=lambda row:row[:5])
    selected=compatible[0][-1] if compatible else {}
    requested = ({"model": selected["model"], "reasoning": selected["required_effort"]}
                 if selected.get("execution") and selected["execution"]!="local" else task["requested_worker"])
    if not compatible:
        route_mode="BLOCKED" if enforce_model_policy else "ESCALATE"
    elif selected["execution"]=="local":
        route_mode="LOCAL"
        requested=None
    elif requested==task["parent"] and task["requested_worker"] is None and not task["independent_review"]:
        route_mode="IN_PLACE"
    else:
        route_mode="DELEGATE"
    return dict(schema=1,policy_version=POLICY if enforce_model_policy else "capability-first-1",mode="advisory",execution_mode=route_mode,executable=False,
        initiator=task["initiator"],parent=task["parent"],parent_settings_change=False,requested_worker=requested,
        verified_effective_worker=None, delegation=dict(extra_input_tokens=None, cached_input_tokens=None,
        uncached_input_tokens=None, context_duplication_bytes=None, aggregation_seconds=None, worker_seconds=None),
        silent_model_fallback=False,
        package=task["package"],task=task["task"],selected_execution=selected.get("execution"),
        proposed_model=selected.get("model"), proposed_reasoning=selected.get("required_effort"),
        compatibility_evidence=selected.get("evidence"),required_capabilities=task["capabilities"],
        registry_versions={row["kind"]:row["version"] for row in (capabilities,models,performance)},
        rationale="mandatory_constraints_met" if compatible else "no_candidate_with_verified_compatibility",
        confidence="task_specific" if compatible and not compatible[0][1] else "limited" if compatible else "unknown",
        unknowns=["quota","effective_execution_settings"],
        budget=task["budget"],alternatives=[row[4] for row in compatible[1:]] if task["allow_fallback"] else [],
        escalation="owner_review" if task["allow_escalation"] else "pause",
        fallback="verified_compatible_and_authorized" if task["allow_fallback"] else "pause",
        quality_gates=task["quality_gates"],independent_review_required=task["independent_review"],
        preserve_output_detail=True)


class MockAdapter:
    """One deterministic adapter contract for all four reserved local interfaces."""

    def __init__(self, kind):
        if kind not in ADAPTERS + ("existing_session","native_imagegen"):
            raise ValueError("unsupported adapter interface")
        self.kind=kind

    def discover(self):
        return {"adapter":self.kind,"mode":"mock","account_access":None,"effective_settings":None}

    def plan(self, decision, *, timeout_seconds, cancelled=False, simulated_failure=None,
             simulated_effective=None):
        if isinstance(decision,dict) and type(decision.get("schema")) is int and decision["schema"]==2:
            decision=decision | {"requested_worker":decision.get("recommended_settings"),
                                 "escalation":"owner_review","task":decision.get("task","opaque-task")}
        else:
            _schema(decision)
        if decision.get("executable") is not False or decision.get("selected_execution")!=self.kind:
            raise ValueError("mock requires a compatible advisory-only decision")
        if type(timeout_seconds) is not int or timeout_seconds<=0 or type(cancelled) is not bool:
            raise ValueError("invalid timeout or cancellation")
        effective=settings_contract(simulated_effective)
        if effective is not None and decision.get("requested_worker")!=effective:
            simulated_failure="unexpected_effective_settings"
        failure=None
        if cancelled:
            release="cancelled"
        elif simulated_failure in ("timeout","quality_gate_failed","execution_failed","unavailable","unexpected_effective_settings"):
            release, failure="failed",simulated_failure
        elif simulated_failure is None:
            release="planned"
        else:
            raise ValueError("unknown mock failure")
        return dict(adapter=self.kind,mode="mock",status=release,failure=failure,task=decision["task"],
                    quality_gates=decision["quality_gates"],timeout_seconds=timeout_seconds,
                    artifact_references=[],usage=None,execution_provenance=None,
                    requested_worker=decision.get("requested_worker"),verified_effective_worker=None,
                    simulated_attribution="matched" if effective is not None and not failure and not cancelled else None,
                    parent_settings_change=False,silent_model_fallback=False,
                    next_action=decision["escalation"] if failure else None)


def evidence_exchange(record):
    """CEE handoff accepts references and explicit review state only."""
    _schema(record)
    if (set(record)!={"schema","stage","evidence_ref","policy_version","verified"} or
        record["stage"] not in EVIDENCE_STAGES or not _identifier(record["evidence_ref"]) or
        not _identifier(record["policy_version"]) or type(record["verified"]) is not bool):
        raise ValueError("invalid evidence exchange descriptor")
    if record["stage"] in ("confirmed","validated_policy") and not record["verified"]:
        raise ValueError("confirmed evidence requires verification")
    return record | {"automatic_policy_change":False}
