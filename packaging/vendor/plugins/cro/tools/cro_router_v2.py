"""Capability-based planning under affirmative authorization and measured quality."""

from collections import Counter
from statistics import median

from cro_context import nonnegative
from cro_model_policy import POLICY, advisory_settings
from cro_registry import _object, accepted_production, performance_registry, resource_registry
from cro_routing import EFFORTS, _identifier, _identifiers, task_contract


def plan(request, *, enforce_model_policy=False):
    _object(request,("schema","task","capabilities","resources","performance","as_of","authorization",
                     "workload","delegation_overhead_ms"),"allocation request")
    if type(request["schema"]) is not int or request["schema"]!=2 or not _identifier(request["workload"]):
        raise ValueError("expected allocation schema 2")
    task=task_contract(request["task"])
    authorization=request["authorization"]
    _object(authorization,("owner_approved","resources","environments","purpose"),"allocation authorization")
    if (type(authorization["owner_approved"]) is not bool or not _identifiers(authorization["resources"])
            or not _identifiers(authorization["environments"]) or authorization["purpose"]!="advisory"):
        raise ValueError("invalid allocation authorization")
    known=request["capabilities"]
    if not _identifiers(known):
        raise ValueError("invalid known capabilities")
    overhead=request["delegation_overhead_ms"]
    if overhead is not None and nonnegative(overhead) is None:
        raise ValueError("invalid comparable delegation overhead")
    catalog=resource_registry(request["resources"],request["as_of"])
    measurements=performance_registry(request["performance"])
    candidates, skipped=[], Counter()
    required_settings = advisory_settings(task) if enforce_model_policy else None
    if authorization["owner_approved"]:
        for row in catalog["resources"].values():
            defects=[]
            if row["id"] not in authorization["resources"] or row["authorized"] is not True:
                defects.append("resource_not_authorized")
            if row["availability"]!="verified":
                defects.append("availability_unverified")
            if (row["environment"] not in authorization["environments"] or row["environment"] not in task["environments"]
                    or task["sensitivity"] not in (row["sensitivities"] or ())):
                defects.append("privacy_or_environment")
            if not set(task["capabilities"])<=set(known) or any(
                    not set(task[field])<=set(row[field] or ()) for field in
                    ("capabilities","input_modalities","output_modalities","tools")):
                defects.append("capability_coverage")
            mode={"local":"LOCAL","existing_session":"IN_PLACE"}.get(row["interface"],"DELEGATE")
            if task["independent_review"] and (row["independent_agent"] is not True or mode!="DELEGATE"):
                defects.append("independence_required")
            requested=task["requested_worker"]
            parent=task["parent"]
            if mode=="IN_PLACE":
                settings=parent
                if (not settings or settings["model"]!=row["model"] or settings["reasoning"] not in (row["efforts"] or ())
                    or (requested is not None and requested!=settings)):
                    defects.append("parent_settings_mismatch")
            elif mode=="DELEGATE" and row["interface"]!="native_imagegen":
                if enforce_model_policy:
                    settings=required_settings
                elif requested is not None:
                    settings=requested
                elif row["model"] and len(row["efforts"] or ())==1:
                    settings={"model":row["model"],"reasoning":row["efforts"][0]}
                else:
                    settings=None
                if not settings or not row["model"] or settings["model"]!=row["model"] or settings["reasoning"] not in (row["efforts"] or ()):
                    defects.append("worker_settings_unverified")
            else:
                settings=None
                if requested is not None:
                    defects.append("explicit_worker_request_incompatible")
            if (enforce_model_policy and mode != "LOCAL" and row["interface"] != "native_imagegen"
                    and (required_settings is None or settings != required_settings)):
                defects.append("owner_model_policy")
            if defects:
                skipped.update(defects)
                continue
            comparable=[obs["metrics"]["duration_ms"] for obs in measurements if obs["resource"]==row["id"]
                and obs["package"]==task["package"] and obs["task"]==task["task"]
                and obs["workload"]==request["workload"] and obs["rubric"] in task["quality_gates"]
                and obs["runtime_version"]==row["runtime_version"] and set(task["capabilities"])<=set(obs["capabilities"])
                and obs["effective"]==settings and accepted_production(obs,non_model=mode=="LOCAL")
                and obs["metrics"].get("duration_ms") is not None]
            runtime=median(comparable) if len(comparable)>=3 else None
            cost=(runtime+(overhead if mode=="DELEGATE" else 0)
                  if runtime is not None and (mode!="DELEGATE" or overhead is not None) else None)
            budget=task["budget"]
            if budget is not None and (cost is None or cost>budget["max_seconds"]*1000):
                skipped["budget_unverified_or_exceeded"]+=1
                continue
            candidates.append({"id":row["id"],"mode":mode,"interface":row["interface"],"settings":settings,"cost":cost,
                               "evidence_n":len(comparable),"runtime_version":row["runtime_version"],"source":row["source"]})
    else:
        skipped["owner_authorization_missing"]+=1
    order={"LOCAL":0,"IN_PLACE":1,"DELEGATE":2}
    candidates.sort(key=lambda x:(order[x["mode"]],x["cost"] is None,x["cost"] or 0,x["id"]))
    chosen=candidates[0] if candidates else None
    if chosen and chosen["mode"]=="IN_PLACE" and chosen["cost"] is not None:
        better=[c for c in candidates if c["mode"]=="DELEGATE" and c["cost"] is not None and c["cost"]<chosen["cost"]]
        if better:
            chosen=min(better,key=lambda x:(x["cost"],x["id"]))
    mode=chosen["mode"] if chosen else ("ESCALATE" if not enforce_model_policy and authorization["owner_approved"] and task["allow_escalation"] else "BLOCKED")
    return dict(schema=2,mode="advisory",execution_mode=mode,executable=False,parent=task["parent"],
                parent_settings_change=False,task=task["task"],package=task["package"],recommended_settings=chosen["settings"] if chosen else None,
                requested_worker=task["requested_worker"],verified_effective_worker=None,
                selected_resource=chosen["id"] if chosen else None,selected_execution=chosen["interface"] if chosen else None,
                compatibility_source=chosen["source"] if chosen else None,verified_workload_samples=chosen["evidence_n"] if chosen else 0,
                comparable_estimate_ms=chosen["cost"] if chosen else None,delegation_overhead_ms=overhead,
                reasoning="verified_compliant_option" if chosen else "no_compliant_option_established",
                rejections=dict(sorted(skipped.items())),resource_registry_version=catalog["version"],
                performance_registry_version=request["performance"]["version"],policy_version=POLICY if enforce_model_policy else "capability-2",
                quality_gates=task["quality_gates"],independent_review_required=task["independent_review"],
                preserve_output_detail=True,eligibility="bounded_by_authorization",
                alternatives=[x["id"] for x in candidates if x!=chosen] if task["allow_fallback"] else [],
                automatic_fallback=False,automatic_escalation=False,provider_quota=None)
