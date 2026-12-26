"""Authenticated plugin receipts at production checkpoints, with minimized data."""

import json
from datetime import datetime,timedelta,timezone
from time import perf_counter_ns

from .intake import check_payload, fixed
from .store import BASIS, SHA, digest, encode, identifier, now, scope_key, utc

SCHEMA="cee.plugin-evidence.v1"
ROLES={"plugin_observe":"observer","plugin_review":"reviewer","plugin_owner":"owner"}
EVENT_ROLES={
    "usage":"observer","produced":"observer","corrective_action":"observer","guidance_applied":"observer",
    "review":"reviewer","validated":"reviewer","assessment":"reviewer",
    "feedback":"owner","owner_decision":"owner",
}
EVENT_KINDS={
    "usage":"selective_event","produced":"artifact_observation","corrective_action":"artifact_observation",
    "review":"artifact_review","validated":"artifact_review","feedback":"artifact_feedback","assessment":"review_event",
}
REVISIONS={"produced":"PRODUCED","corrective_action":"REVISED","review":"EVALUATED",
           "validated":"VERIFIED","feedback":"FEEDBACK_RECORDED"}
FIELDS={"schema","project","turn","event","reference","body"}
DECISIONS={"accepted","rejected","accepted_limitation","pending"}
DDL=(
    """CREATE TABLE IF NOT EXISTS plugin_projects (
        scope TEXT PRIMARY KEY, project TEXT NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS plugin_grants (
        actor TEXT PRIMARY KEY, scope TEXT NOT NULL, project TEXT NOT NULL, expires TEXT NOT NULL,
        allowed TEXT NOT NULL, active INTEGER NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS plugin_checkpoints (
        evidence TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, project TEXT NOT NULL,
        session TEXT, turn TEXT NOT NULL, event TEXT NOT NULL, at TEXT NOT NULL, result TEXT NOT NULL,
        duration_us INTEGER NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS plugin_checkpoint_day ON plugin_checkpoints(at,basis,event)",
    """CREATE TABLE IF NOT EXISTS plugin_pending (
        seq INTEGER PRIMARY KEY, reason TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS plugin_owner_decisions (
        evidence TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, project TEXT NOT NULL,
        artifact TEXT NOT NULL, revision TEXT NOT NULL, decision TEXT NOT NULL, body TEXT NOT NULL,
        at TEXT NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS guidance_deliveries (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, project TEXT NOT NULL,
        session TEXT NOT NULL, at TEXT NOT NULL, expires TEXT NOT NULL, bytes INTEGER NOT NULL,
        descriptor TEXT NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS plugin_guidance_day ON guidance_deliveries(at,basis)",
    """CREATE TABLE IF NOT EXISTS guidance_applications (
        evidence TEXT PRIMARY KEY, delivery TEXT NOT NULL, lesson TEXT NOT NULL, revision INTEGER NOT NULL,
        UNIQUE(delivery,lesson,revision)) WITHOUT ROWID""",
)


def validate(p,kind):
    fixed(p,FIELDS)
    e=p["event"]
    if (p["schema"]!=SCHEMA or not isinstance(e,str) or EVENT_ROLES.get(e)!=ROLES.get(kind)
        or not all(identifier(p[k]) for k in ("project","turn","reference"))):
        raise ValueError("invalid plugin event, role, or opaque project/turn reference")
    body=p["body"]
    if e in EVENT_KINDS:
        check_payload(EVENT_KINDS[e],body)
        if e in REVISIONS and body["phase"]!=REVISIONS[e]:
            raise ValueError("plugin checkpoint does not match revision phase")
    elif e=="owner_decision":
        fixed(body,{"session","task","artifact","revision","artifact_sha256","decision","defects"})
        from .selective import identifiers
        if (not all(identifier(body[k]) for k in ("session","task","artifact","revision"))
            or not isinstance(body["artifact_sha256"],str) or not SHA.fullmatch(body["artifact_sha256"])
            or not isinstance(body["decision"],str) or body["decision"] not in DECISIONS
            or not identifiers(body["defects"]) or (body["decision"]=="accepted_limitation" and not body["defects"])):
            raise ValueError("Owner decision must bind the exact revision and its limitations")
    elif e=="guidance_applied":
        fixed(body,{"session","task","delivery","lesson","revision"})
        if (not all(identifier(body[k]) for k in ("session","task","delivery","lesson"))
            or type(body["revision"]) is not int or body["revision"]<1):
            raise ValueError("application must bind a current guidance delivery")


def grant(registry,actor,scope,project,expires,allowed):
    from .selective import identifiers
    from .trust import active
    if not identifier(actor) or not identifier(project) or not identifiers(allowed):
        raise ValueError("grant requires exact actor, project and bounded checkpoint types")
    scope_id=scope_key(scope)
    expiry=utc(expires)
    if not now()<expiry<=utc((datetime.now(timezone.utc)+timedelta(days=90)).isoformat()):
        raise ValueError("grant expiry must be in the next 90 days")
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        person=db.execute("SELECT scope,role,active FROM producers WHERE id=?",(actor,)).fetchone()
        if not person or person[0]!=scope_id or not person[2] or not active(db,actor) or not allowed or any(
                EVENT_ROLES.get(e)!=person[1] for e in allowed):
            raise ValueError("producer enrollment and checkpoint authority must match")
        project_binding=db.execute("SELECT project FROM plugin_projects WHERE scope=?",(scope_id,)).fetchone()
        if project_binding and project_binding[0]!=project:
            raise ValueError("use a distinct workspace scope for each project")
        db.execute("INSERT OR IGNORE INTO plugin_projects VALUES (?,?)",(scope_id,project))
        previous=db.execute("SELECT scope,project FROM plugin_grants WHERE actor=?",(actor,)).fetchone()
        if previous and previous!=(scope_id,project):
            raise ValueError("a producer grant cannot be rebound to another project")
        db.execute("INSERT OR REPLACE INTO plugin_grants VALUES (?,?,?,?,?,1)",
                   (actor,scope_id,project,expiry,encode(allowed)))
    return {"status":"granted","project":project,"expires":expiry}


def revoke(registry,actor):
    if not identifier(actor):
        raise ValueError("opaque actor name required")
    with registry.connection() as db:
        changed=db.execute("UPDATE plugin_grants SET active=0 WHERE actor=? AND active=1",(actor,)).rowcount
    return {"status":"revoked" if changed else "inactive"}


def authorize(db,record):
    p=record["payload"]
    grant_row=db.execute("SELECT scope,project,expires,allowed,active FROM plugin_grants WHERE actor=?",
                         (record["actor"],)).fetchone()
    if (not grant_row or grant_row[:2]!=(scope_key(record["scope"]),p["project"])
        or not grant_row[4] or grant_row[2]<=now() or p["event"] not in json.loads(grant_row[3])
        or record["basis"]=="unverified"):
        raise ValueError("plugin checkpoint grant missing, expired, or outside authorization")


def _match_review(db,row,p):
    key,basis=row[2],row[4]
    body=p["body"]
    data=db.execute("""SELECT artifact_sha256 FROM artifact_versions
                       WHERE scope=? AND basis=? AND artifact=? AND revision=?""",
                    (key,basis,body["artifact"],body["revision"])).fetchone()
    return data and data[0]==body["artifact_sha256"]


def _owner_decision(db,row,p):
    bound=_match_review(db,row,p)
    if bound is None:
        return "plugin_owner_revision_pending"
    if not bound:
        return "plugin_owner_revision_mismatch"
    body=p["body"]
    db.execute("INSERT OR IGNORE INTO plugin_owner_decisions VALUES (?,?,?,?,?,?,?,?,?)",
               (row[1],row[2],row[4],p["project"],body["artifact"],body["revision"],body["decision"],encode(body),row[6]))
    return "plugin_owner_"+body["decision"]


def _application(db,row,p):
    from .learning import select_guidance
    key,basis=row[2],row[4]
    b=p["body"]
    found=db.execute("""SELECT descriptor,expires FROM guidance_deliveries
                        WHERE id=? AND scope=? AND basis=? AND project=? AND session=?""",
                     (b["delivery"],key,basis,p["project"],b["session"])).fetchone()
    if not found or found[1]<row[6]:
        return "plugin_guidance_invalid_delivery"
    descriptor=json.loads(found[0])
    if descriptor["task"]!=b["task"] or [b["lesson"],b["revision"]] not in descriptor["revisions"]:
        return "plugin_guidance_out_of_scope"
    guidance=select_guidance(db,json.loads(key),**descriptor["query"],basis=basis,limit=50)
    if not any(x["lesson"]==b["lesson"] and x["revision"]==b["revision"] for x in guidance["guidance"]):
        return "plugin_guidance_stale"
    saved=db.execute("INSERT OR IGNORE INTO guidance_applications VALUES (?,?,?,?)",
                     (row[1],b["delivery"],b["lesson"],b["revision"]))
    return "plugin_guidance_application_reported" if saved.rowcount else "plugin_guidance_application_duplicate"


def process(db,row,p):
    from . import revision,review,selective,targets,topics
    start=perf_counter_ns()
    key,basis=row[2],row[4]
    if targets.scope_mode(db,key,p['project']) == 'off':
        db.execute("DELETE FROM plugin_pending WHERE seq=?",(row[0],))
        return 'target_off'
    if selective.opted_out(db,json.loads(key)):
        return "workspace_opted_out"
    e=p["event"]
    b=p["body"]
    if e in REVISIONS:
        result=revision.process(db,row,b)
    elif e=="owner_decision":
        result=_owner_decision(db,row,p)
    elif e=="guidance_applied":
        result=_application(db,row,p)
    elif e=="assessment":
        result=review.apply(db,row,b)
    else:
        result=selective.apply(db,row,b)
    elapsed=(perf_counter_ns()-start)//1000
    db.execute("""INSERT INTO plugin_checkpoints VALUES (?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(evidence) DO UPDATE SET result=excluded.result,duration_us=excluded.duration_us""",
               (row[1],key,basis,p["project"],b.get("session"),p["turn"],e,row[6],result,elapsed))
    if result.endswith("_pending"):
        db.execute("INSERT OR IGNORE INTO plugin_pending VALUES (?,?)",(row[0],result))
    else:
        db.execute("DELETE FROM plugin_pending WHERE seq=?",(row[0],))
    topics.on_event(db,row[0],row[1],key,e,result,p)
    return result


def resolve(registry,scope,project,session,task,task_family,environment,facts,*,basis="observed",limit=10):
    from .learning import select_guidance
    from .targets import scope_mode
    if not all(identifier(i) for i in (project,session,task)) or basis not in BASIS-{"unverified"}:
        raise ValueError("exact project, task, session and evidence cohort required")
    key=scope_key(scope)
    query={"task_family":task_family,"environment":environment,"facts":facts}
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if scope_mode(db,key,project) == 'off':
            return {"delivery":None,"guidance":[],"coverage":"target_off"}
        if db.execute("SELECT project FROM plugin_projects WHERE scope=?",(key,)).fetchone()!=(project,):
            return {"delivery":None,"guidance":[],"coverage":"plugin_project_not_enrolled"}
        result=select_guidance(db,scope,**query,basis=basis,limit=limit)
        result["delivery"]=None
        if result["guidance"]:
            size=len(encode(result["guidance"]).encode())
            issued=now()
            expires=utc((datetime.now(timezone.utc)+timedelta(hours=4)).isoformat())
            descriptor={"task":task,"query":query,"revisions":[[i["lesson"],i["revision"]] for i in result["guidance"]]}
            token=digest([key,basis,project,session,descriptor,issued])
            db.execute("INSERT INTO guidance_deliveries VALUES (?,?,?,?,?,?,?,?,?)",
                       (token,key,basis,project,session,issued,expires,size,encode(descriptor)))
            result|={"delivery":token,"expires":expires,"guidance_bytes":size}
    return result


def submit(registry,record,signature,credential):
    from .intake import receive
    from .learning import process as learn
    if not isinstance(record,dict) or not isinstance(record.get("kind"),str) or record["kind"] not in ROLES:
        raise ValueError("expected a universal plugin evidence envelope")
    receipt=receive(registry,record,signature,credential)
    if receipt.get("status") in ("recorded","duplicate"):
        with registry.connection() as db:
            phase=db.execute("SELECT status FROM receipts_v2 WHERE identity=?",(receipt["identity"],)).fetchone()
        if phase is None or phase[0]!="accepted":
            receipt["learning_decision"]=phase[0] if phase else "pending"
            return classify_receipt(receipt,record["payload"])
        for _ in range(4):
            step=learn(registry,limit=256)
            if step["cursor"]>=receipt["sequence"] or not step["pending_possible"]:
                break
    if "identity" in receipt:
        with registry.connection() as db:
            result=db.execute("SELECT status FROM receipts_v2 WHERE identity=?",(receipt["identity"],)).fetchone()
            receipt["learning_decision"]=result[0] if result else "pending"
    return classify_receipt(receipt,record["payload"])


def classify_receipt(receipt,payload):
    result=receipt.get("learning_decision")
    if receipt["status"]=="duplicate" or result=="SKIP_DUPLICATE_EVIDENCE":
        category="EXACT_DUPLICATE" if receipt["status"]=="duplicate" else "NO_NEW_LEARNING"
    elif result=="CAPABILITY_REGRESSION":
        category="REGRESSION"
    elif result in ("validated","revision_verified_validated"):
        category="VALIDATED_IMPROVEMENT"
    elif result in ("LEARNING_CANDIDATE","EXISTING_LESSON_UPDATED"):
        body=payload["body"]
        assessment=body.get("assessment")
        if isinstance(assessment,dict) and "assessment" in assessment:
            assessment=assessment["assessment"]
        category=assessment.get("category") if isinstance(assessment,dict) else None
        if result=="EXISTING_LESSON_UPDATED" and category not in ("RECURRING_DEFECT","POLICY_CHANGE"):
            category="CORROBORATING_EVIDENCE"
        category=category or "CANDIDATE_IMPROVEMENT"
    else:
        category="NO_NEW_LEARNING" if result and result.startswith("SKIP_") else None
    return receipt|{"classification":category}
