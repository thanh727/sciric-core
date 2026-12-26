"""Minimized production checkpoint coverage for daily and on-demand reporting."""


def _groups(db,sql,start,end):
    result={}
    for basis,key,total in db.execute(sql,(start,end)):
        result.setdefault(basis,{})[key]=total
    return result


def report(db,start,end):
    checkpoints=_groups(db,"""SELECT basis,event,count(*) FROM plugin_checkpoints WHERE at>=? AND at<?
                              GROUP BY basis,event""",start,end)
    outcomes=_groups(db,"""SELECT basis,result,count(*) FROM plugin_checkpoints WHERE at>=? AND at<?
                           GROUP BY basis,result""",start,end)
    decisions=_groups(db,"""SELECT basis,decision,count(*) FROM plugin_owner_decisions WHERE at>=? AND at<?
                            GROUP BY basis,decision""",start,end)
    usage={}
    for row in db.execute("""SELECT p.basis,json_extract(p.scope,'$.package'),json_extract(p.scope,'$.skill'),
                             count(*),count(DISTINCT p.session),sum(p.duration_us)
                             FROM plugin_checkpoints p WHERE p.at>=? AND p.at<? GROUP BY 1,2,3""",(start,end)):
        basis,package,skill,total,sessions,elapsed=row
        usage.setdefault(basis,[]).append(dict(package=package,skill=skill,checkpoints=total,
                                               foreground_sessions=sessions,processing_us=elapsed))
    guidance=_groups(db,"""SELECT g.basis,'delivered',count(*) FROM guidance_deliveries g WHERE g.at>=?1 AND g.at<?2
                            GROUP BY g.basis UNION ALL
                            SELECT p.basis,'authenticated_applications',count(*) FROM guidance_applications a
                            JOIN plugin_checkpoints p ON p.evidence=a.evidence WHERE p.at>=?1 AND p.at<?2
                            GROUP BY p.basis""",start,end)
    prompt={basis:dict(total_bytes=total,max_bytes=maximum,delivery_count=n)
            for basis,total,maximum,n in db.execute("""SELECT basis,sum(bytes),max(bytes),count(*) FROM guidance_deliveries
                                                      WHERE at>=? AND at<? GROUP BY basis""",(start,end))}
    states={}
    for basis,scope,artifact,defect in db.execute("""SELECT DISTINCT basis,scope,artifact,defect FROM artifact_events
                              WHERE at>=? AND at<? AND defect IS NOT NULL""",(start,end)):
        row=db.execute("""SELECT outcome FROM artifact_events WHERE at<? AND scope=? AND basis=? AND artifact=?
                          AND defect=? AND phase IN ('VERIFIED','EVALUATED','FEEDBACK_RECORDED','REVISED')
                          ORDER BY at DESC,identity DESC LIMIT 1""",(end,scope,basis,artifact,defect)).fetchone()
        key="resolved" if row and row[0]=="pass" else "open_or_unverified"
        category=states.setdefault(basis,{})
        category[key]=category.get(key,0)+1
    return {"schema":"cee.production-report.v1","checkpoints":checkpoints,"outcomes":outcomes,"owner_decisions":decisions,
            "activity_by_scope":usage,"guidance":guidance,"guidance_retrieval_volume":prompt,"revision_defects":states,
            "expired_or_missing_producer_coverage":None,"confirmed_global_foreground_adoption":None,
            "model_calls_attributable_to_learning":None}
