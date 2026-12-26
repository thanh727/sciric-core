"""Daily selective learning coverage and independently reviewed denominators."""

from datetime import datetime
import json

from .review import METRICS
from .store import utc

OUTCOMES={"LEARNING_CANDIDATE","EXISTING_LESSON_UPDATED","CAPABILITY_REGRESSION","OWNER_DIRECTIVE"}
SKIPS={"SKIP_NO_NEW_EVIDENCE","SKIP_NO_SKILL_USED","SKIP_NO_IMPROVEMENT_OPPORTUNITY","SKIP_DUPLICATE_EVIDENCE"}


def grouped(db,statement,start,end):
    result={}
    for basis,key,n in db.execute(statement,(start,end)):
        result.setdefault(basis,{})[key]=n
    return result


def report(db,start,end):
    decisions=grouped(db,"""SELECT basis,outcome,count(*) FROM selective_decisions
                         WHERE at>=? AND at<? GROUP BY basis,outcome""",start,end)
    eligible=grouped(db,"""SELECT basis,category,count(*) FROM selective_decisions WHERE at>=? AND at<?
                          AND outcome IN ('LEARNING_CANDIDATE','EXISTING_LESSON_UPDATED','CAPABILITY_REGRESSION','OWNER_DIRECTIVE')
                          AND category IS NOT NULL GROUP BY basis,category""",start,end)
    relations=grouped(db,"""SELECT basis,relationship,count(*) FROM selective_decisions WHERE at>=? AND at<?
                           AND relationship IS NOT NULL GROUP BY basis,relationship""",start,end)
    revision=grouped(db,"""SELECT basis,phase||coalesce(':'||outcome,''),count(*) FROM artifact_events
                           WHERE at>=? AND at<? GROUP BY basis,phase,outcome""",start,end)
    plans={basis:n for basis,n in db.execute("""SELECT basis,count(*) FROM improvement_plans
                                              WHERE at>=? AND at<? GROUP BY basis""",(start,end))}
    cohorts={}
    for basis,sessions,policy,used,uncertain,unused,learned,skipped in db.execute("""
        WITH covered AS (
          SELECT basis,session,
          max(policy_seen IS NOT NULL) AS policy,max(usage='USED') AS used,
          max(usage NOT IN ('USED','NOT_USED')) AS uncertain,max(usage='NOT_USED') AS unused,
          max(outcome IN ('LEARNING_CANDIDATE','EXISTING_LESSON_UPDATED','CAPABILITY_REGRESSION','OWNER_DIRECTIVE')) AS learned,
          max(outcome LIKE 'SKIP_%') AS skipped
          FROM selective_decisions WHERE at>=? AND at<? GROUP BY basis,session)
        SELECT basis,count(*),sum(policy),sum(used),sum(uncertain AND NOT used),sum(unused AND NOT used AND NOT uncertain),
               sum(learned),sum(skipped AND NOT learned) FROM covered GROUP BY basis""",(start,end)):
        cohorts[basis]={"selective_sessions":sessions,"policy_evidence_sessions":policy,"verified_use_sessions":used,
                        "usage_uncertain_sessions":uncertain,"explicit_no_use_sessions":unused,
                        "eligible_sessions":learned,"skip_only_sessions":skipped}
    passive={basis:count for basis,count in db.execute("""SELECT basis,count(DISTINCT json_extract(payload,'$.session')) FROM evidence
                         WHERE kind='lifecycle' AND at>=? AND at<? GROUP BY basis""",(start,end))}
    metric_rows={}
    for basis,metric,num,den,reviewed in db.execute("""SELECT basis,metric,sum(successful),sum(eligible),count(*)
                              FROM selective_reviews WHERE at>=? AND at<? GROUP BY basis,metric""",(start,end)):
        if metric in METRICS:
            metric_rows.setdefault(basis,{})[metric]={"numerator":num,"denominator":den,"reviewed":reviewed,
                                                     "rate":num/den if den else None}
    latency={}
    for basis,observed,available in db.execute("""SELECT d.basis,d.at,MIN(h.at)
                          FROM selective_decisions d JOIN lesson_history h ON h.id=d.lesson
                          JOIN lessons l ON l.id=d.lesson
                          WHERE d.at>=? AND d.at<? AND h.at>=d.at AND d.category IN ('OWNER_CORRECTION','NEW_REQUIREMENT')
                          AND ((l.kind IN ('owner_policy','owner_preference') AND h.event='approved') OR
                               (l.kind NOT IN ('owner_policy','owner_preference') AND h.event='validated'))
                          GROUP BY d.identity""",(start,end)):
        delta=(datetime.fromisoformat(available)-datetime.fromisoformat(observed)).total_seconds()
        latency.setdefault(basis,[]).append(delta)
    overhead={basis:{"decisions":count,"processing_us":amount,"mean_us":amount/count,
                     "model_calls":None,"retrieval_bytes":None}
              for basis,count,amount in db.execute("""SELECT basis,count(*),sum(duration_us) FROM selective_decisions
                                                     WHERE at>=? AND at<? GROUP BY basis""",(start,end))}
    for basis in set(decisions)|set(cohorts)|set(passive)|set(metric_rows)|set(revision)|set(plans):
        item=cohorts.setdefault(basis,{})
        item["passively_observed_sessions"]=passive.get(basis)
        metrics=metric_rows.setdefault(basis,{})
        for key in METRICS:
            metrics.setdefault(key,{"numerator":None,"denominator":None,"reviewed":0,"rate":None})
        times=latency.get(basis,[])
        metrics["feedback_to_guidance"]={"sample_size":len(times),"mean_seconds":sum(times)/len(times) if times else None}
    return {"schema":"cee.event-report.v1","decisions":decisions,"material_events":eligible,
            "relationships":relations,"revision_phases":revision,"improvement_candidates":plans,
            "session_coverage":cohorts,"effectiveness":metric_rows,"overhead":overhead,
            "coverage":"independent denominators and enrolled metadata only","production_adoption":None}


def current_metrics(registry,day):
    from datetime import datetime,time,timedelta
    from .service import ZONE
    start=datetime.combine(day,time.min,ZONE)
    with registry.connection() as db:
        return report(db,utc(start.isoformat()),utc((start+timedelta(days=1)).isoformat()))
