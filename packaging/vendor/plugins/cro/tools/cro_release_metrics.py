"""Optional deterministic credit and retry indicators from existing graph receipts."""

from collections import Counter
from decimal import Decimal


def measurements(events, rates):
    """Use caller-provided verified model and tier rates. Missing observations stay unknown.

    Rates map (model, tier) to a triple of uncached, cached and output credits
    per million tokens. Reasoning is a subset of output. Assessments and
    unrelated execution histories are outside this graph's ledger.
    """
    dispatched, latest, attempts, accepted = {}, {}, Counter(), set()
    rejected, corrective = set(), set()
    for event in events:
        if event["kind"] == "dispatch":
            receipt, decision = event["receipt"],event["decision"]
            if event["status"] == "BLOCKED":
                continue
            stage = decision["task"]
            attempts[stage] += 1
            turn = receipt.get("turn_id")
            latest[stage] = turn
            if turn:
                dispatched.setdefault(turn, receipt)
                if decision.get("corrective") or attempts[stage]>1:
                    corrective.add(turn)
        elif event["kind"] == "quality":
            turn = latest.get(event["task"])
            if event["verdict"] == "PASS" and turn:
                accepted.add(turn)
            elif event["verdict"] == "REVISE" and turn:
                rejected.add(turn)

    def prices(turns):
        measured, missing = Decimal(0), 0
        for turn in turns:
            receipt = dispatched[turn]
            usage = receipt.get("usage") or {}
            settings = receipt.get("configured") or {}
            rate = rates.get((settings.get("model"),receipt.get("service_tier")))
            i,c,o = (usage.get(k) for k in ("inputTokens","cachedInputTokens","outputTokens"))
            if rate is None or any(type(n) is not int or n<0 for n in (i,c,o)) or c>i:
                missing+=1
                continue
            measured += sum(Decimal(str(r))*n for r,n in zip(rate,(i-c,c,o),strict=True))/1000000
        return {"measured_credits":str(measured) if len(turns)>missing else None,
                "turns_with_unknown_cost":missing}

    return {"completed_response_cost":prices(accepted),"rejected_response_cost":prices(rejected),
            "retry_cost":prices(corrective),"all_attributable_turn_cost":prices(set(dispatched)),
            "first_attempt_passes":sum(1 for stage,n in attempts.items() if n==1 and latest[stage] in accepted),
            "distinct_task_slots":len(attempts), "accepted_meterable_turns":len(accepted),
            "context_local_reuse":sum(r.get("context_sections_reused",0) for r in dispatched.values()),
            "provider_cached_input_tokens":sum((r.get("usage") or {}).get("cachedInputTokens",0) for r in dispatched.values()),
            "actual_allowance_consumed":None}
