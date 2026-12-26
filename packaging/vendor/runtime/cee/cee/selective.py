"""Evidence eligibility and novelty for exact, enrolled learning targets."""

import json

from .intake import check_payload, fixed
from .store import SHA, digest, encode, identifier

USAGE = {"INSTALLED", "DISCOVERED", "INSTRUCTIONS_READ", "USED", "USAGE_UNCERTAIN", "NOT_USED"}
CATEGORIES = {"NEW_DEFECT", "RECURRING_DEFECT", "NEW_REQUIREMENT", "OWNER_CORRECTION",
              "REVIEW_GAP", "NEW_METHOD", "VALIDATED_FIX", "POLICY_CHANGE"}
SCOPES = {"ARTIFACT_SPECIFIC", "PROJECT_SPECIFIC", "WORKFLOW_SPECIFIC", "SKILL_SPECIFIC",
          "PACKAGE_WIDE", "CROSS_PACKAGE", "GLOBAL_OWNER_POLICY"}
LOCAL = {"ARTIFACT_SPECIFIC", "PROJECT_SPECIFIC"}
RELATIONSHIPS = {"EXACT_DUPLICATE", "SEMANTICALLY_EQUIVALENT", "NEW_OBSERVATION_OF_KNOWN_DEFECT",
                 "CORROBORATING_EVIDENCE", "NEW_ROOT_CAUSE", "NEW_VALIDATION_EVIDENCE", "MATERIAL_CHANGE",
                 "NEW_LESSON_CANDIDATE", "REGRESSION_EVIDENCE", "CONFLICTING_EVIDENCE", "INSUFFICIENT_EVIDENCE"}
CLASSIFICATIONS = {"ordinary", "artifact_revision", "reusable_feedback", "explicit_policy", "development_directive"}
RECURSIVE = {"learning_pipeline", "generated_guidance", "scheduled_reporting"}
FIELDS = {"schema", "session", "task", "usage", "usage_reference", "policy_reference", "trigger",
          "feedback_class", "feedback_reference", "opportunity", "general_workflow", "assessment", "artifact"}
DETAILS = {"category", "scope_level", "problem", "reference", "source_sha256", "signature_fields", "facts",
           "root_cause", "validation", "relationship", "relationship_reference", "proposal",
           "limitations", "exclusions", "required_validation", "promotion_authority"}
DDL = (
    """CREATE TABLE IF NOT EXISTS selective_decisions (
        identity TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, seq INTEGER NOT NULL,
        at TEXT NOT NULL, outcome TEXT NOT NULL, relationship TEXT, category TEXT, usage TEXT NOT NULL,
        session TEXT NOT NULL, policy_seen INTEGER, lesson TEXT, duration_us INTEGER NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS selective_daily ON selective_decisions(at,basis,session)",
    """CREATE TABLE IF NOT EXISTS selective_cursors (
        scope TEXT NOT NULL, basis TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(scope,basis)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS selective_material (
        scope TEXT NOT NULL, basis TEXT NOT NULL, material TEXT NOT NULL, fingerprint TEXT NOT NULL,
        problem TEXT NOT NULL, evidence TEXT NOT NULL, lesson TEXT, category TEXT NOT NULL,
        root_cause TEXT, validation TEXT, metadata TEXT NOT NULL, PRIMARY KEY(scope,basis,material)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS selective_problem ON selective_material(scope,basis,problem)",
    "CREATE INDEX IF NOT EXISTS selective_equivalence ON selective_material(scope,basis,fingerprint)",
    """CREATE TABLE IF NOT EXISTS selective_targets (
        scope TEXT NOT NULL, basis TEXT NOT NULL, problem TEXT NOT NULL, lesson TEXT NOT NULL,
        PRIMARY KEY(scope,basis,problem)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS selective_constraints (
        lesson TEXT PRIMARY KEY, scope_level TEXT NOT NULL, limitations TEXT NOT NULL, exclusions TEXT NOT NULL,
        required_validation TEXT NOT NULL, promotion_authority TEXT NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS workspace_optouts (
        workspace TEXT PRIMARY KEY) WITHOUT ROWID""",
)


def label(value, allowed):
    return isinstance(value,str) and value in allowed


def identifiers(values, maximum=16):
    return (isinstance(values,list) and len(values)<=maximum and all(identifier(v) for v in values)
            and len(values)==len(set(values)))


def validate(p, kind):
    fixed(p,FIELDS)
    if (p["schema"]!="cee.selective.v1" or not all(identifier(p[k]) for k in ("session","task"))
        or not label(p["usage"],USAGE) or not label(p["trigger"],{"completion","feedback","revision","milestone",*RECURSIVE})
        or not label(p["feedback_class"],CLASSIFICATIONS) or not label(p["opportunity"],{"none","potential","material"})
        or type(p["general_workflow"]) is not bool):
        raise ValueError("invalid selective evidence")
    for field in ("usage_reference","policy_reference","feedback_reference"):
        if p[field] is not None and not identifier(p[field]):
            raise ValueError("opaque evidence references required")
    if p["usage"]=="USED" and not p["usage_reference"]:
        raise ValueError("USED requires a workflow or execution reference")
    if kind=="owner_event" and not p["feedback_reference"]:
        raise ValueError("Owner feedback requires an explicit scoped reference")
    if kind!="owner_event" and p["feedback_class"]!="ordinary":
        raise ValueError("Owner feedback is accepted only from the enrolled Owner")
    if p["artifact"] is not None:
        fixed(p["artifact"],{"artifact","revision"})
        if not all(identifier(v) for v in p["artifact"].values()):
            raise ValueError("opaque artifact and revision required")
    a=p["assessment"]
    if a is None:
        if p["opportunity"]=="material":
            raise ValueError("material opportunities need structured evidence")
        return
    fixed(a,DETAILS)
    if (not label(a["category"],CATEGORIES) or not label(a["scope_level"],SCOPES)
        or not all(identifier(a[k]) for k in ("problem","reference","required_validation"))
        or not isinstance(a["source_sha256"],str) or not SHA.fullmatch(a["source_sha256"])
        or not all(identifiers(a[k]) for k in ("signature_fields","facts","limitations","exclusions"))
        or not label(a["promotion_authority"],{"independent_review","owner_and_independent_review"})):
        raise ValueError("invalid opportunity, scope or validation evidence")
    for field in ("root_cause","validation","relationship_reference"):
        if a[field] is not None and not identifier(a[field]):
            raise ValueError("invalid assessment reference")
    if a["relationship"] is not None and (not label(a["relationship"],RELATIONSHIPS) or not a["relationship_reference"]):
        raise ValueError("explicit assessment needs a relationship evidence reference")
    if a["scope_level"] in ("GLOBAL_OWNER_POLICY","CROSS_PACKAGE","PACKAGE_WIDE") and (
            a["promotion_authority"]!="owner_and_independent_review"):
        raise ValueError("broader applicability requires Owner and independent review")
    if a["category"] in ("OWNER_CORRECTION","POLICY_CHANGE") and kind!="owner_event":
        raise ValueError("explicit Owner attribution requires authority")
    if a["category"]=="POLICY_CHANGE" and (p["feedback_class"]!="explicit_policy" or a["scope_level"]!="GLOBAL_OWNER_POLICY"):
        raise ValueError("policy requires explicit Owner scope")
    if a["proposal"] is not None:
        check_payload("candidate",a["proposal"])


def eligible(p, scope, basis):
    a=p["assessment"]
    if p["trigger"] in RECURSIVE:
        return "SKIP_NO_IMPROVEMENT_OPPORTUNITY"
    if basis=="unverified":
        return "INSUFFICIENT_EVIDENCE"
    if p["feedback_class"]=="development_directive":
        return "OWNER_DIRECTIVE"
    if p["feedback_class"]=="artifact_revision" or (a and a["scope_level"] in LOCAL):
        return "PROJECT_SPECIFIC_ONLY"
    if p["feedback_class"]=="ordinary" and p["usage"] in {"NOT_USED","INSTALLED","DISCOVERED","INSTRUCTIONS_READ"}:
        if not p["general_workflow"]:
            return "SKIP_NO_SKILL_USED"
    if p["opportunity"]=="none":
        return "SKIP_NO_NEW_EVIDENCE"
    if not a or p["opportunity"]!="material":
        return "SKIP_NO_IMPROVEMENT_OPPORTUNITY"
    if p["general_workflow"] and (scope["package"],scope["skill"],a["scope_level"])!=(
            "general-workflow","workflow","WORKFLOW_SPECIFIC"):
        return "INSUFFICIENT_EVIDENCE"
    if p["usage"]!="USED" and not p["general_workflow"] and p["feedback_class"] not in (
            "reusable_feedback","explicit_policy"):
        return "INSUFFICIENT_EVIDENCE"
    if not a["signature_fields"] and not a["relationship_reference"]:
        return "INSUFFICIENT_EVIDENCE"
    return "LEARNING_CANDIDATE"


def classify(db,scope,basis,a):
    problem=a["problem"]
    material=digest([a["category"],problem,a["source_sha256"],a["reference"],a["root_cause"],a["validation"]])
    proposal=a["proposal"]
    if proposal:
        applicability=proposal["applicability"]
        proposal={k:v for k,v in proposal.items() if k!="authority"}|{
            "applicability":applicability|{"requires":sorted(applicability["requires"])}}
    fingerprint=digest([a["category"],problem,sorted(a["signature_fields"]),sorted(a["facts"]),
                        a["root_cause"],a["validation"],a["scope_level"],proposal])
    lookup=(scope,basis)
    exact=db.execute("SELECT lesson FROM selective_material WHERE scope=? AND basis=? AND material=?",(*lookup,material)).fetchone()
    previous=db.execute("""SELECT lesson FROM selective_targets WHERE scope=? AND basis=? AND problem=?""",
                        (*lookup,problem)).fetchone()
    existing=previous[0] if previous else None
    state=db.execute("SELECT state FROM lessons WHERE id=?", (existing,)).fetchone() if existing else None
    known=db.execute("""SELECT 1 FROM selective_material WHERE scope=? AND basis=? AND problem=? LIMIT 1""",
                     (*lookup,problem)).fetchone()
    equivalent=db.execute("SELECT lesson FROM selective_material WHERE scope=? AND basis=? AND fingerprint=? LIMIT 1",
                          (*lookup,fingerprint)).fetchone()
    stated=a["relationship"]
    if exact:
        relation="EXACT_DUPLICATE"
    elif a["category"]=="RECURRING_DEFECT":
        relation=("REGRESSION_EVIDENCE" if state and state[0] in ("approved","validated","reopened") else
                  "NEW_OBSERVATION_OF_KNOWN_DEFECT" if existing and known else "INSUFFICIENT_EVIDENCE")
    elif stated=="CONFLICTING_EVIDENCE":
        relation=stated
    elif stated=="INSUFFICIENT_EVIDENCE" or not a["signature_fields"]:
        relation="INSUFFICIENT_EVIDENCE"
    elif a["root_cause"] and known and not equivalent:
        root=db.execute("""SELECT 1 FROM selective_material WHERE scope=? AND basis=? AND problem=? AND root_cause=? LIMIT 1""",
                        (*lookup,problem,a["root_cause"])).fetchone()
        relation="NEW_ROOT_CAUSE" if not root else "CORROBORATING_EVIDENCE"
    elif a["validation"] and known and not equivalent:
        relation="NEW_VALIDATION_EVIDENCE" if stated=="NEW_VALIDATION_EVIDENCE" else "CORROBORATING_EVIDENCE"
    elif equivalent or (known and stated=="SEMANTICALLY_EQUIVALENT"):
        relation="SEMANTICALLY_EQUIVALENT"
    elif not known:
        relation="NEW_LESSON_CANDIDATE"
    elif stated in ("CORROBORATING_EVIDENCE","NEW_OBSERVATION_OF_KNOWN_DEFECT","MATERIAL_CHANGE"):
        relation=stated
    else:
        relation="INSUFFICIENT_EVIDENCE"
    return relation, material, fingerprint, existing


def opt_out(registry, workspace, *, disabled):
    if not identifier(workspace) or type(disabled) is not bool:
        raise ValueError("exact workspace identifier required")
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if disabled:
            db.execute("INSERT OR IGNORE INTO workspace_optouts VALUES (?)",(workspace,))
        else:
            db.execute("DELETE FROM workspace_optouts WHERE workspace=?",(workspace,))
    return {"workspace":workspace,"selective_learning_enabled":not disabled}


def opted_out(db, scope):
    return db.execute("SELECT 1 FROM workspace_optouts WHERE workspace=?",
                      (scope["workspace"],)).fetchone() is not None


def apply(db,row,p):
    from time import perf_counter_ns
    from . import learning

    start=perf_counter_ns()
    seq,identity,key,kind,basis,actor,at,_=row
    scope=json.loads(key)
    a=p["assessment"]
    relation=lesson=None
    outcome=eligible(p,scope,basis)
    if opted_out(db,scope):
        return "workspace_opted_out"
    if outcome=="LEARNING_CANDIDATE":
        from .revision import supports
        if p["artifact"] and not supports(db,row,p):
            outcome="INSUFFICIENT_EVIDENCE"
    if outcome=="LEARNING_CANDIDATE":
        relation,material,fingerprint,lesson=classify(db,key,basis,a)
        if relation in ("EXACT_DUPLICATE","SEMANTICALLY_EQUIVALENT"):
            outcome="SKIP_DUPLICATE_EVIDENCE"
        elif relation=="INSUFFICIENT_EVIDENCE":
            outcome=relation
        elif relation=="NEW_LESSON_CANDIDATE":
            if a["proposal"] is None or a["category"] in ("RECURRING_DEFECT","VALIDATED_FIX"):
                outcome="INSUFFICIENT_EVIDENCE"
            else:
                proposal=a["proposal"]|{"topic":a["problem"]}
                if a["promotion_authority"]=="owner_and_independent_review":
                    proposal=proposal|{"category":"owner_policy"}
                learning._candidate(db,row,proposal)
                lesson=digest([key,basis,proposal])
                db.execute("INSERT INTO selective_targets VALUES (?,?,?,?)",(key,basis,a["problem"],lesson))
                db.execute("INSERT OR IGNORE INTO selective_constraints VALUES (?,?,?,?,?,?)",
                           (lesson,a["scope_level"],encode(a["limitations"]),encode(a["exclusions"]),
                            a["required_validation"],a["promotion_authority"]))
        elif lesson:
            outcome="EXISTING_LESSON_UPDATED"
            db.execute("INSERT OR IGNORE INTO lesson_sources VALUES (?,?)",(lesson,identity))
            status,revision=db.execute("SELECT state,revision FROM lessons WHERE id=?",(lesson,)).fetchone()
            if relation in ("REGRESSION_EVIDENCE","CONFLICTING_EVIDENCE") and status in ("validated","approved"):
                learning._transition(db,lesson,"reopened",actor,at,identity,revision+1)
                from .capability import reopen
                reopen(db,lesson,actor,at,identity)
                outcome="CAPABILITY_REGRESSION" if relation=="REGRESSION_EVIDENCE" else "EXISTING_LESSON_UPDATED"
            from .revision import apply_verification
            if a["category"]=="VALIDATED_FIX":
                apply_verification(db,row,p,lesson)
        else:
            outcome="INSUFFICIENT_EVIDENCE"
        if outcome in ("LEARNING_CANDIDATE","EXISTING_LESSON_UPDATED","CAPABILITY_REGRESSION"):
            db.execute("INSERT INTO selective_material VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (key,basis,material,fingerprint,a["problem"],identity,lesson,a["category"],
                        a["root_cause"],a["validation"],encode(a)))
            if p["artifact"] and lesson:
                from .revision import link_lesson
                link_lesson(db,row,p["artifact"],a["problem"],lesson)
    timing=(perf_counter_ns()-start)//1000
    record_decision(db,row,p["usage"],p["session"],bool(p["policy_reference"]),outcome,relation,
                    a["category"] if a else None,lesson,timing)
    return outcome


def coverage(record):
    """Store only routine eligibility metadata after the full envelope was authenticated."""
    if record["kind"]!="selective_event" or record["basis"]=="unverified":
        return None
    p=record["payload"]
    if (p["assessment"] is not None or p["artifact"] is not None or p["general_workflow"]
        or p["feedback_class"]!="ordinary" or p["opportunity"]!="none"):
        return None
    outcome=eligible(p,record["scope"],record["basis"])
    return [p["usage"],p["session"],bool(p["policy_reference"]),outcome]


def coverage_decision(db,row,p):
    import time
    start=time.perf_counter_ns()
    if opted_out(db,json.loads(row[2])):
        return "workspace_opted_out"
    usage,session,policy,outcome=p
    record_decision(db,row,usage,session,policy,outcome,None,None,None,(time.perf_counter_ns()-start)//1000)
    return outcome


def record_decision(db,row,usage,session,policy,outcome,relation,category,lesson,timing):
    seq,identity,key,_,basis,_,at,_=row
    db.execute("INSERT OR IGNORE INTO selective_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (identity,digest(key),basis,seq,at,outcome,relation,category,usage,session,1 if policy else None,lesson,timing))
    db.execute("""INSERT INTO selective_cursors VALUES (?,?,?)
                  ON CONFLICT(scope,basis) DO UPDATE SET seq=max(seq,excluded.seq)""",(key,basis,seq))
