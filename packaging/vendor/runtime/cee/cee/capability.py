"""Evidence-bound capability evolution. Changes remain package-owned proposals."""

import json

from .store import SHA, encode, identifier

STAGES=("lesson_recorded","root_cause_verified","method_validated","capability_integrated",
        "regression_tested","generalization_verified")
WAIT=("evidence_pending","root_cause_unknown","validation_pending","independent_review_pending",
      "owner_decision_pending","improvement_required","blocked","implementation_blocked")
TERMINAL=("superseded","retired")
OWNER_STAGES={"capability_integrated","owner_decision_pending","blocked","implementation_blocked",*TERMINAL}
REVIEW_STAGES={"lesson_recorded","root_cause_verified","method_validated","regression_tested",
               "generalization_verified","evidence_pending","root_cause_unknown","validation_pending",
               "independent_review_pending","improvement_required","capability_regression"}


def capability_payload(payload):
    if not isinstance(payload,dict) or set(payload)!={"lesson","target_version","target_digest","change","validation_plan",
                                                    "rollback","next_state","reference"}:
        raise ValueError("invalid capability proposal")
    if not all(identifier(payload[k]) for k in ("lesson","target_version","change","validation_plan","rollback","reference")):
        raise ValueError("missing scoped change, test or rollback reference")
    if not isinstance(payload["target_digest"],str) or not SHA.fullmatch(payload["target_digest"]):
        raise ValueError("target revision digest required")
    if payload["next_state"] not in set(STAGES+WAIT+TERMINAL+("capability_regression",)):
        raise ValueError("unsupported capability transition")


def apply(db,row,payload):
    _,identity,scope,action,basis,actor,at,_=row
    name=payload["lesson"]
    lesson=db.execute("SELECT scope,basis,state,origin FROM lessons WHERE id=?",(name,)).fetchone()
    if lesson is None or lesson[:2]!=(scope,basis) or lesson[2] not in ("validated","approved","reopened"):
        return "capability_lesson_unavailable"
    role=db.execute("SELECT role,active,key_hash FROM producers WHERE id=?",(actor,)).fetchone()
    origin=db.execute("SELECT key_hash FROM producers WHERE id=?",(lesson[3],)).fetchone()
    if role is None or not role[1] or (origin and origin[0]==role[2]):
        return "capability_authority_missing"
    status=payload["next_state"]
    if not ((role[0]=="owner" and status in OWNER_STAGES) or (role[0]=="reviewer" and status in REVIEW_STAGES)):
        return "capability_role_mismatch"
    if action=="accept_regression" and status!="capability_regression":
        return "invalid_capability_transition"
    proposal=encode({k:v for k,v in payload.items() if k not in ("next_state","reference")})
    prior=db.execute("SELECT state,proposal FROM capabilities WHERE id=?",(name,)).fetchone()
    progress=db.execute("SELECT state FROM capability_history WHERE id=? ORDER BY seq",(name,)).fetchall()
    if status=="capability_integrated" and db.execute("SELECT 1 FROM selective_constraints WHERE lesson=?",(name,)).fetchone():
        plans=db.execute("SELECT payload FROM improvement_plans WHERE lesson=? AND scope=? AND basis=?",(name,scope,basis))
        if not any(all(json.loads(raw)[k]==payload[k] for k in ("target_version","target_digest","change","rollback"))
                   for (raw,) in plans):
            return "capability_evidence_bound_plan_required"
    if prior is None:
        if status!="lesson_recorded" or lesson[2]=="reopened":
            return "invalid_capability_transition"
        db.execute("INSERT INTO capabilities VALUES (?,?,?,?)",(name,scope,status,proposal))
    else:
        current, original=prior
        if current in TERMINAL or original!=proposal:
            return "invalid_capability_transition"
        confirmed="lesson_recorded"
        for (step,) in progress:
            if step in STAGES:
                confirmed=step
            elif step=="capability_regression":
                confirmed="lesson_recorded"
        target=STAGES[STAGES.index(confirmed)+1] if confirmed!=STAGES[-1] else None
        permissible=(status==target or (status in WAIT and status!=current) or status in TERMINAL or (
            status=="capability_regression" and current!="capability_regression" and confirmed in STAGES[3:]))
        if not permissible or (lesson[2]=="reopened" and status==target):
            return "invalid_capability_transition"
        db.execute("UPDATE capabilities SET state=? WHERE id=?",(status,name))
    db.execute("INSERT INTO capability_history(id,state,actor,payload,at,evidence) VALUES (?,?,?,?,?,?)",
               (name,status,actor,encode(payload),at,identity))
    return status


def reopen(db,name,actor,at,evidence):
    row=db.execute("SELECT state,proposal FROM capabilities WHERE id=?",(name,)).fetchone()
    if row is None or row[0] in TERMINAL or row[0]=="capability_regression":
        return
    db.execute("UPDATE capabilities SET state='capability_regression' WHERE id=?",(name,))
    db.execute("INSERT INTO capability_history(id,state,actor,payload,at,evidence) VALUES (?,?,?,?,?,?)",
               (name,"capability_regression",actor,row[1],at,evidence))


def history(registry,name,limit=40):
    if not identifier(name) or type(limit) is not int or not 1<=limit<=100:
        raise ValueError("bounded capability history requires an opaque id")
    with registry.connection() as db:
        return [{"state":row[0],"at":row[1],"evidence":row[2]} for row in db.execute(
            "SELECT state,at,evidence FROM capability_history WHERE id=? ORDER BY seq DESC LIMIT ?",(name,limit))]
