"""Explicit owner budgets and comparable stage estimates. Advisory only."""

from cro_context import nonnegative
from cro_registry import _object
from cro_routing import _identifier

FIELDS=("input_tokens","cached_input_tokens","uncached_input_tokens","output_tokens","duration_ms","retrieved_bytes")
BUDGETABLE={"input_tokens","output_tokens","duration_ms","retrieved_bytes"}


def _metrics(data, fields):
    if not isinstance(data,dict) or data.keys()-set(fields) or any(
            value is not None and nonnegative(value) is None for value in data.values()):
        raise ValueError("invalid budget measurements")
    if all(data.get(k) is not None for k in ("input_tokens","cached_input_tokens","uncached_input_tokens")) and (
            data["cached_input_tokens"]+data["uncached_input_tokens"]!=data["input_tokens"]):
        raise ValueError("contradictory measured input categories")
    return data


def budget_advice(record):
    _object(record,("schema","scope","scope_id","measured","stages","owner_budget","escalation_reserve","warning_percent",
                    "quality_gates"),"budget")
    if type(record["schema"]) is not int or record["schema"]!=1 or record["scope"] not in ("task","project","package") or (
        not _identifier(record["scope_id"])):
        raise ValueError("invalid budget scope")
    measured=_metrics(record["measured"],FIELDS)
    stages=record["stages"]
    if not isinstance(stages,list) or len(stages)>64:
        raise ValueError("invalid budget stages")
    seen,planned=set(),[]
    for item in stages:
        _object(item,("stage","provenance","estimate"),"budget stage")
        if not _identifier(item["stage"]) or item["stage"] in seen or item["provenance"] not in (
                "matched_history","owner_estimate","unknown"):
            raise ValueError("invalid or duplicate stage estimate")
        seen.add(item["stage"])
        estimate=_metrics(item["estimate"],FIELDS)
        if item["provenance"]=="unknown":
            estimate={}
        planned.append({"stage":item["stage"],"provenance":item["provenance"],
                        "estimate":{metric:estimate.get(metric) for metric in FIELDS}})
    owner=record["owner_budget"]
    limits={}
    if owner is not None:
        _object(owner,("approved","limits"),"owner budget")
        if owner["approved"] is not True:
            raise ValueError("budget requires owner approval")
        limits=_metrics(owner["limits"],BUDGETABLE)
    reserve=_metrics(record["escalation_reserve"],BUDGETABLE)
    threshold=record["warning_percent"]
    if threshold is not None and (type(threshold) is not int or not 1<=threshold<=100):
        raise ValueError("invalid optional owner warning threshold")
    gates=record["quality_gates"]
    if not isinstance(gates,list) or not gates or not all(_identifier(item) for item in gates):
        raise ValueError("quality gates are required")
    categories={}
    for metric in FIELDS:
        estimate=[stage["estimate"][metric] for stage in planned]
        limit=limits.get(metric)
        known=measured.get(metric)
        remaining=limit-known if limit is not None and known is not None else None
        future=sum(estimate) if estimate and None not in estimate else None
        margin=remaining-(reserve.get(metric) or 0)-future if remaining is not None and future is not None else None
        warning=(known*100 >= limit*threshold if limit and threshold and known is not None else None)
        categories[metric]={"measured":known,"estimated_remaining":future,"estimate_stages_covered":len(
            [value for value in estimate if value is not None]),"owner_limit":limit,"remaining_before_reserve":remaining,
            "escalation_reserve":reserve.get(metric),"margin_after_estimate_and_reserve":margin,"warning":warning}
    return dict(schema=1,mode="advisory",scope=record["scope"],stages=planned,metrics=categories,
                quality_gates=gates,monetary_estimate=None,provider_quota=None,hard_enforcement=False)
