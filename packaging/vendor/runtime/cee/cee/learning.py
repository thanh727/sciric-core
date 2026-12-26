"""Incremental evidence-to-guidance learning with append-only decisions."""

import json

from .store import BASIS, digest, encode, identifier, scope_key

OWNER_GATED={"owner_policy","owner_preference"}
DECISIONS={"validate","reject_validation","approve_policy","reject_policy","recurrence"}


def _transition(db, lesson, status, actor, at, evidence, revision=None):
    if revision is None:
        db.execute("UPDATE lessons SET state=?,updated=? WHERE id=?",(status,at,lesson))
    else:
        db.execute("UPDATE lessons SET state=?,updated=?,revision=? WHERE id=?",(status,at,revision,lesson))
    db.execute("INSERT INTO lesson_history(id,event,actor,at,evidence) VALUES (?,?,?,?,?)",
               (lesson,status,actor,at,evidence))
    if status in ('validated','approved'):
        from .evolution import queue_validated
        queue_validated(db,lesson,evidence)


def _overlap(left,right):
    # Requirements are positive prerequisites. Two nonexclusive requirement
    # sets may both hold, so they do not resolve conflicts by themselves.
    return all(left[key]==right[key] for key in ("task_family","environment"))


def _candidate(db, row, p):
    seq,identity,scope,_,basis,actor,at,_=row
    lesson=digest([scope,basis,p])
    if db.execute("SELECT 1 FROM lessons WHERE id=?",(lesson,)).fetchone():
        db.execute("INSERT OR IGNORE INTO lesson_sources VALUES (?,?)",(lesson,identity))
        return "corroborated"
    db.execute("INSERT INTO lessons VALUES (?,?,?,?,?,?,?,?,?,?)",
               (lesson,scope,p["topic"],p["category"],basis,encode(p),actor,"candidate",1,at))
    db.execute("INSERT INTO lesson_sources VALUES (?,?)",(lesson,identity))
    db.execute("INSERT INTO lesson_history(id,event,actor,at,evidence) VALUES (?,?,?,?,?)",
               (lesson,"candidate",actor,at,identity))
    return "candidate"


def _role(db, actor):
    found=db.execute("SELECT role,active,key_hash FROM producers WHERE id=?",(actor,)).fetchone()
    return found if found and found[1] else None


def _decide(db,row,p,*,checked_revision=False):
    _,identity,scope,kind,basis,actor,at,_=row
    lesson=p["lesson"]
    info=db.execute("SELECT scope,basis,proposal,origin,state,revision,kind FROM lessons WHERE id=?",(lesson,)).fetchone()
    if info is None or info[:2]!=(scope,basis) or info[5]!=p["revision"]:
        return "out_of_scope_or_revision"
    _,_,proposal,origin,state,revision,category=info
    actor_role=_role(db,actor)
    if actor_role is None:
        return "inactive_authority"
    if kind=="recurrence" and actor_role[0]=="observer" and state in ("validated","approved"):
        _transition(db,lesson,"reopened",actor,at,identity,revision+1)
        if db.execute("SELECT 1 FROM capabilities WHERE id=?",(lesson,)).fetchone():
            from .capability import reopen
            reopen(db,lesson,actor,at,identity)
        return "reopened"
    if kind in ("validate","reject_validation") and actor_role[0]=="reviewer" and state in ("candidate","reopened"):
        origin_role=_role(db,origin)
        prefix="cro-index-adapter."
        enrolled_adapter=origin.startswith(prefix) and db.execute(
            "SELECT 1 FROM enrollments WHERE id=? AND kind='cro' AND scope=?", (origin[len(prefix):],scope)
        ).fetchone()
        distinct=origin_role and origin_role[2]!=actor_role[2]
        if actor==origin or (not distinct and not enrolled_adapter) or basis=="unverified":
            return "independence_or_provenance_missing"
        if kind=="validate" and db.execute("SELECT 1 FROM selective_constraints WHERE lesson=?",(lesson,)).fetchone():
            if not checked_revision:
                return "selective_validation_evidence_required"
        next_state="rejected" if kind=="reject_validation" else "validated"
    elif kind in ("approve_policy","reject_policy") and actor_role[0]=="owner" and state in ("validated","approved") and category in OWNER_GATED:
        next_state="approved" if kind=="approve_policy" else "rejected"
    else:
        return "invalid_transition"
    _transition(db,lesson,next_state,actor,at,identity)
    return next_state


def process(registry, limit=256):
    from .targets import scope_mode

    if type(limit) is not int or not 1<=limit<=512:
        raise ValueError("learning batch must be bounded")
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        previous=db.execute("SELECT seq FROM learning_cursor WHERE name='lessons'").fetchone()
        cursor=previous[0] if previous else 0
        rows=db.execute("SELECT * FROM evidence WHERE seq>? ORDER BY seq LIMIT ?",(cursor,limit)).fetchall()
        counts={}
        for row in rows:
            seq,identity,scope,kind,basis,actor,at,payload=row
            p=json.loads(payload)
            if (kind in ("selective_event","owner_event","artifact_observation","artifact_review","artifact_feedback",
                         "candidate","improvement_plan","patch_candidate","review_event") and scope_mode(db,scope) == 'off'):
                result='target_off'
            elif kind in ("plugin_observe","plugin_review","plugin_owner"):
                from .plugin_events import process as plugin_process
                result=plugin_process(db,row,p)
            elif kind in ("selective_event","owner_event"):
                from .selective import apply
                result=apply(db,row,p)
            elif kind=="eligibility_coverage":
                from .selective import coverage_decision
                result=coverage_decision(db,row,p)
            elif kind in ("artifact_observation","artifact_review","artifact_feedback"):
                from .revision import process as revision_process
                result=revision_process(db,row,p)
                if result.endswith("_pending"):
                    db.execute("INSERT OR IGNORE INTO artifact_pending VALUES (?,?)",(seq,result))
            elif kind in ("patch_candidate","patch_review"):
                from .patches import process as patch_process
                result=patch_process(db,row,p)
            elif kind=="improvement_plan":
                from .improvement import apply
                result=apply(db,row,p)
            elif kind=="review_event":
                from .review import apply
                result=apply(db,row,p)
            elif kind=="candidate":
                result=_candidate(db,row,p)
            elif kind in DECISIONS:
                result=_decide(db,row,p)
            elif kind=="exchange_ack":
                from .exchange import acknowledge
                result=acknowledge(db,row,p)
            elif kind=="resource" and p["category"]=="retrieval" and p.get("execution_status")=="failed" and basis!="unverified":
                pattern={"topic":"resource_retrieval_failure","category":"failure_pattern",
                         "finding":"bounded_retrieval_command_failed","guidance":"use_native_fallback_and_diagnose",
                         "authority":"minimized_resource_execution_receipt","applicability":{
                             "task_family":"bounded_retrieval","environment":"codex_local","requires":["retrieval_failed"]}}
                result=_candidate(db,row,pattern)
            elif kind in ("advance_capability","accept_regression"):
                from .capability import apply
                result=apply(db,row,p)
            else:
                result="retained_observation"
            counts[result]=counts.get(result,0)+1
            cursor=seq
            db.execute("UPDATE receipts_v2 SET status=? WHERE identity=?",(result,identity))
        if rows:
            db.execute("INSERT OR REPLACE INTO learning_cursor VALUES ('lessons',?)",(cursor,))
        if any(row[3] in ("artifact_observation","artifact_review","artifact_feedback") for row in rows):
            from .revision import process as revision_process
            for row in db.execute("""SELECT e.* FROM artifact_pending p JOIN evidence e ON e.seq=p.seq
                                     ORDER BY p.seq LIMIT ?""",(limit,)).fetchall():
                if scope_mode(db,row[2]) == 'off':
                    continue
                result=revision_process(db,row,json.loads(row[7]))
                if not result.endswith("_pending"):
                    db.execute("DELETE FROM artifact_pending WHERE seq=?",(row[0],))
                    db.execute("UPDATE receipts_v2 SET status=? WHERE identity=?",(result,row[1]))
                    counts[result]=counts.get(result,0)+1
        if any(row[3] in ("artifact_observation","artifact_review","artifact_feedback") or
               (row[3] in ("plugin_observe","plugin_review","plugin_owner")
                and json.loads(row[7])["event"] in ("produced","corrective_action","feedback","validated"))
               for row in rows):
            from .plugin_events import process as plugin_process
            last=db.execute("SELECT value FROM controls WHERE name='plugin_retry_cursor'").fetchone()
            previous=int(last[0]) if last else 0
            queued=db.execute("""SELECT e.* FROM plugin_pending p JOIN evidence e ON e.seq=p.seq
                      WHERE p.seq>? AND p.seq<=? ORDER BY p.seq LIMIT ?""",(previous,cursor,limit)).fetchall()
            if not queued and previous:
                queued=db.execute("""SELECT e.* FROM plugin_pending p JOIN evidence e ON e.seq=p.seq
                                       WHERE p.seq<=? ORDER BY p.seq LIMIT ?""",(cursor,limit)).fetchall()
            for row in queued:
                result=plugin_process(db,row,json.loads(row[7]))
                db.execute("UPDATE receipts_v2 SET status=? WHERE identity=?",(result,row[1]))
            if queued:
                db.execute("INSERT OR REPLACE INTO controls VALUES ('plugin_retry_cursor',?)",
                           (str(queued[-1][0] if len(queued)==limit else 0),))
    return {"processed":len(rows),"cursor":cursor,"outcomes":counts,"pending_possible":len(rows)==limit}


def guidance(registry, scope, *, task_family, environment, facts, basis="observed", limit=20):
    with registry.connection() as db:
        return select_guidance(db, scope, task_family=task_family, environment=environment, facts=facts,
                               basis=basis, limit=limit)


def select_guidance(db, scope, *, task_family, environment, facts, basis, limit=20):
    key=scope_key(scope)
    if (not identifier(task_family) or not identifier(environment) or basis not in BASIS-{"unverified"}
          or type(limit) is not int or not 1<=limit<=50 or not isinstance(facts,list) or len(facts)>32
          or not all(identifier(s) for s in facts)):
        raise ValueError("scope, task and an explicit bounded evidence cohort are required")
    from .selective import opted_out
    from .targets import scope_mode
    if scope_mode(db,key) == 'off':
        return {"basis":basis,"guidance":[],"conflicting_topics":[],"coverage":"target_off","more":False}
    if opted_out(db,scope):
        return {"basis":basis,"guidance":[],"conflicting_topics":[],"coverage":"workspace_opted_out","more":False}
    from .evolution import active_version
    active=active_version(db,key)
    rows=db.execute("""SELECT l.id,l.topic,l.kind,l.proposal,l.state,l.revision,c.scope_level,c.limitations,c.exclusions,l.scope
                       FROM lessons l LEFT JOIN selective_constraints c ON c.lesson=l.id
                       WHERE (l.scope=? OR EXISTS (SELECT 1 FROM evolution_inheritance i
                         WHERE i.scope=? AND i.candidate=? AND i.lesson=l.id AND i.revision=l.revision
                         AND i.disposition='ACTIVE')) AND l.basis=? AND l.state IN ('validated','approved')
                       AND json_extract(l.proposal,'$.applicability.task_family')=?
                       AND json_extract(l.proposal,'$.applicability.environment')=?
                       ORDER BY l.topic,l.id LIMIT 501""",(key,key,active[1] if active else None,basis,task_family,environment)).fetchall()
    if len(rows)>500:
        return {"basis":basis,"guidance":[],"conflicting_topics":[],"coverage":"scope_too_broad"}
    by={}
    assessed={}
    tags=set(facts)
    for identity,topic,category,raw,state,revision,scope_level,limitations,exclusions,source_scope in rows:
        if category in OWNER_GATED and state!="approved":
            continue
        proposal=json.loads(raw)
        if scope_level and tags.intersection(json.loads(exclusions)):
            continue
        by.setdefault(topic,[]).append(proposal)
        if set(proposal["applicability"]["requires"])<=tags:
            assessed.setdefault(topic,[]).append({"lesson":identity,"revision":revision,"kind":category,
                "guidance":proposal["guidance"],"authority_reference":proposal["authority"],"state":state}
                | ({"scope_level":scope_level,"limitations":json.loads(limitations)} if scope_level else {})
                | ({"inherited":True} if source_scope!=key else {}))
    conflicting=sorted(topic for topic, proposals in by.items() if any(
         _overlap(a["applicability"],b["applicability"]) and a["guidance"]!=b["guidance"]
         for index,a in enumerate(proposals) for b in proposals[index+1:]))
    found=[entry for topic,entries in assessed.items() if topic not in conflicting for entry in entries]
    return dict(basis=basis,guidance=found[:limit],conflicting_topics=conflicting,
                coverage="exact_scope_explicit_applicability",more=len(found)>limit)
