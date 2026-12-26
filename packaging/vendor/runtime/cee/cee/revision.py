"""Revision lineage and evidence links. Every recorded phase remains auditable."""

import json

from .intake import fixed
from .store import SHA, encode, identifier

PHASES = {"PRODUCED", "EVALUATED", "FEEDBACK_RECORDED", "REVISED", "VERIFIED"}
ROLES = {"PRODUCED":"observer","EVALUATED":"reviewer","FEEDBACK_RECORDED":"owner",
         "REVISED":"observer","VERIFIED":"reviewer"}
DDL=(
    """CREATE TABLE IF NOT EXISTS artifact_versions (
        scope TEXT NOT NULL, basis TEXT NOT NULL, artifact TEXT NOT NULL, revision TEXT NOT NULL,
        predecessor TEXT, artifact_sha256 TEXT NOT NULL, producer TEXT NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(scope,basis,artifact,revision)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS artifact_events (
        identity TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, artifact TEXT NOT NULL,
        revision TEXT NOT NULL, phase TEXT NOT NULL, defect TEXT, attempt TEXT, outcome TEXT,
        reference TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS artifact_timeline ON artifact_events(scope,basis,artifact,revision,at)",
    """CREATE TABLE IF NOT EXISTS artifact_pending (
        seq INTEGER PRIMARY KEY, reason TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS artifact_lessons (
        scope TEXT NOT NULL, basis TEXT NOT NULL, artifact TEXT NOT NULL, revision TEXT NOT NULL,
        defect TEXT NOT NULL, lesson TEXT NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(scope,basis,artifact,revision,defect,lesson,evidence)) WITHOUT ROWID""",
)
FIELDS={"schema","session","task","artifact","revision","predecessor","artifact_sha256","phase","defect",
        "attempt","requested_change","attempted_modification","outcome","reference","validation_method","limitations","assessment"}


def validate(p,role):
    from .selective import identifiers, validate as validate_event
    fixed(p,FIELDS)
    if (p["schema"]!="cee.revision.v1" or not isinstance(p["phase"],str) or ROLES.get(p["phase"])!=role
        or not all(identifier(p[k]) for k in ("session","task","artifact","revision","reference"))
        or not isinstance(p["artifact_sha256"],str) or not SHA.fullmatch(p["artifact_sha256"])
        or not identifiers(p["limitations"])):
        raise ValueError("invalid revision, scope or phase authority")
    for field in ("predecessor","defect","attempt","requested_change","attempted_modification"):
        if p[field] is not None and not identifier(p[field]):
            raise ValueError("revision metadata requires an opaque reference")
    phase=p["phase"]
    if (p["predecessor"]==p["revision"] or
        (phase in ("EVALUATED","REVISED","VERIFIED","FEEDBACK_RECORDED") and not p["defect"]) or
        (phase in ("REVISED","VERIFIED") and not p["attempt"]) or
        (phase=="REVISED" and (not p["predecessor"] or not p["attempted_modification"])) or
        (phase=="FEEDBACK_RECORDED" and not p["requested_change"])):
        raise ValueError("incomplete revision lineage or change metadata")
    if phase=="VERIFIED" and not identifier(p["validation_method"]):
        raise ValueError("verified revisions require a validation method and evidence reference")
    if phase!="VERIFIED" and p["validation_method"] is not None:
        raise ValueError("validation method requires a verification event")
    if phase in ("EVALUATED","VERIFIED"):
        if p["outcome"] not in ("pass","fail","partial","unresolved"):
            raise ValueError("reviewed evaluation outcome is required")
    elif p["outcome"] is not None:
        raise ValueError("phase cannot claim verified evaluation")
    if p["assessment"] is not None:
        if phase!="FEEDBACK_RECORDED":
            raise ValueError("only attached Owner feedback uses a selective assessment")
        assessment=p["assessment"]
        validate_event(assessment,"owner_event")
        if (assessment["artifact"]!={"artifact":p["artifact"],"revision":p["revision"]}
            or assessment["session"]!=p["session"] or assessment["task"]!=p["task"]
            or assessment["feedback_reference"]!=p["reference"]
            or (assessment["assessment"] and assessment["assessment"]["problem"]!=p["defect"])):
            raise ValueError("feedback must bind the exact revision and defect")


def process(db,row,p):
    from .learning import _role
    from .selective import apply, opted_out
    seq,identity,key,kind,basis,actor,at,_=row
    role=_role(db,actor)
    if not role or ROLES.get(p["phase"])!=role[0] or basis=="unverified":
        return "revision_authority_missing"
    if opted_out(db,json.loads(key)):
        return "workspace_opted_out"
    scope=(key,basis,p["artifact"])
    revision=p["revision"]
    prefix=(*scope,revision)
    old=db.execute("SELECT predecessor,artifact_sha256,producer FROM artifact_versions WHERE scope=? AND basis=? AND artifact=? AND revision=?",
                   prefix).fetchone()
    phase=p["phase"]
    if phase=="PRODUCED":
        if old:
            return "revision_duplicate" if old[:2]==(p["predecessor"],p["artifact_sha256"]) else "revision_conflict"
        if p["predecessor"] and not db.execute(
                "SELECT 1 FROM artifact_versions WHERE scope=? AND basis=? AND artifact=? AND revision=?",
                (*scope,p["predecessor"])).fetchone():
            return "revision_predecessor_pending"
        db.execute("INSERT INTO artifact_versions VALUES (?,?,?,?,?,?,?,?)",
                   (*prefix,p["predecessor"],p["artifact_sha256"],actor,identity))
    elif not old:
        return "revision_link_pending"
    elif old[:2]!=(p["predecessor"],p["artifact_sha256"]):
        return "revision_link_mismatch"
    elif phase=="REVISED":
        if not db.execute("""WITH RECURSIVE ancestors(revision, depth) AS (
                             SELECT ?,1 UNION ALL SELECT v.predecessor,a.depth+1 FROM artifact_versions v
                             JOIN ancestors a ON v.revision=a.revision WHERE v.scope=? AND v.basis=? AND v.artifact=?
                             AND a.depth<64 AND v.predecessor IS NOT NULL)
                             SELECT 1 FROM artifact_events e JOIN ancestors a ON e.revision=a.revision
                             WHERE e.scope=? AND e.basis=? AND e.artifact=? AND e.defect=? AND e.phase='FEEDBACK_RECORDED'""",
                          (p["predecessor"],*scope,*scope,p["defect"])).fetchone():
            return "revision_feedback_pending"
    elif phase=="VERIFIED":
        if not db.execute("""SELECT 1 FROM artifact_events WHERE scope=? AND basis=? AND artifact=? AND revision=?
                             AND defect=? AND attempt=? AND phase='REVISED'""",
                          (*prefix,p["defect"],p["attempt"])).fetchone():
            return "revision_attempt_pending"
    db.execute("INSERT INTO artifact_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (identity,*prefix,phase,p["defect"],p["attempt"],p["outcome"],p["reference"],at,encode(p)))
    if p["assessment"] is not None:
        return apply(db,row,p["assessment"])
    if phase=="VERIFIED":
        lesson=db.execute("SELECT lesson FROM selective_targets WHERE scope=? AND basis=? AND problem=?",
                          (key,basis,p["defect"])).fetchone()
        if lesson:
            link_lesson(db,row,{"artifact":p["artifact"],"revision":revision},p["defect"],lesson[0])
            if p["outcome"]=="pass":
                required=db.execute("SELECT required_validation FROM selective_constraints WHERE lesson=?",(lesson[0],)).fetchone()
                if required is not None and p["validation_method"]!=required[0]:
                    return "revision_verified_validation_mismatch"
                verified=promote_fix(db,row,lesson[0],p["reference"])
                return "revision_verified_"+verified
            return "revision_verified_"+p["outcome"]
    return "revision_"+phase.lower()


def supports(db,row,p):
    a=p["artifact"]
    if not db.execute("SELECT 1 FROM artifact_versions WHERE scope=? AND basis=? AND artifact=? AND revision=?",
                      (row[2],row[4],a["artifact"],a["revision"])).fetchone():
        return False
    if p["assessment"]["category"]=="VALIDATED_FIX":
        item=p["assessment"]
        return bool(db.execute("""SELECT 1 FROM artifact_events WHERE scope=? AND basis=? AND artifact=? AND revision=?
                                  AND phase='VERIFIED' AND outcome='pass' AND defect=? AND reference=?""",
                               (row[2],row[4],a["artifact"],a["revision"],item["problem"],item["validation"])).fetchone())
    return True


def link_lesson(db,row,a,defect,lesson):
    db.execute("INSERT OR IGNORE INTO artifact_lessons VALUES (?,?,?,?,?,?,?)",
               (row[2],row[4],a["artifact"],a["revision"],defect,lesson,row[1]))
    db.execute("INSERT OR IGNORE INTO lesson_sources VALUES (?,?)",(lesson,row[1]))


def promote_fix(db,row,lesson,reference):
    from .learning import _decide
    revision=db.execute("SELECT revision FROM lessons WHERE id=?",(lesson,)).fetchone()[0]
    payload={"lesson":lesson,"revision":revision,"reference":reference}
    return _decide(db,(*row[:3],"validate",*row[4:]),payload, checked_revision=True)


def apply_verification(db,row,p,lesson):
    # Observer evidence can link to a verified fix. Only its independent review can promote it.
    db.execute("INSERT OR IGNORE INTO lesson_sources VALUES (?,?)",(lesson,row[1]))


def timeline(registry,scope,basis,artifact,limit):
    from .store import BASIS, scope_key
    if not identifier(artifact) or basis not in BASIS or type(limit) is not int or not 1<=limit<=100:
        raise ValueError("bounded revision lookup required")
    with registry.connection() as db:
        return [{"phase":phase,"evidence":identity,"at":at,"revision":revision,"defect":defect,"outcome":outcome,
                 "attempt":attempt} for phase,identity,at,revision,defect,outcome,attempt in db.execute(
                     """SELECT phase,identity,at,revision,defect,outcome,attempt FROM artifact_events
                        WHERE scope=? AND basis=? AND artifact=? ORDER BY at DESC,identity DESC LIMIT ?""",
                     (scope_key(scope),basis,artifact,limit))]
