"""Evidence-bound improvement proposals for source-owned capabilities."""

import json

from .intake import fixed
from .store import SHA, digest, encode, identifier, scope_key

DDL=(
    """CREATE TABLE IF NOT EXISTS improvement_plans (
        id TEXT PRIMARY KEY, lesson TEXT NOT NULL, scope TEXT NOT NULL, basis TEXT NOT NULL,
        evidence TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS improvement_scope ON improvement_plans(scope,basis,at)",
)
FIELDS={"schema","lesson","revision","trigger","evidence","target_version","target_digest","problem","cause",
        "change","applicability","limitations","benefit","risks","validation","authority","rollback"}


def validate(p):
    from .selective import identifiers
    fixed(p,FIELDS)
    names={"lesson","trigger","target_version","problem","change","applicability","benefit",
           "validation","rollback"}
    if (p["schema"]!="cee.improvement.v1" or not all(identifier(p[k]) for k in names)
        or type(p["revision"]) is not int or p["revision"]<1
        or not isinstance(p["target_digest"],str) or not SHA.fullmatch(p["target_digest"])
        or (p["cause"] is not None and not identifier(p["cause"]))
        or not all(identifiers(p[k]) for k in ("evidence","limitations","risks")) or not p["evidence"]
        or p["authority"]!="scoped_owner"):
        raise ValueError("incomplete improvement plan or package authority")


def apply(db,row,p):
    _,identity,scope,kind,basis,actor,at,_=row
    lesson=db.execute("SELECT scope,basis,state,revision FROM lessons WHERE id=?",(p["lesson"],)).fetchone()
    if not lesson or lesson[:2]!=(scope,basis) or lesson[3]!=p["revision"]:
        return "improvement_scope_or_revision_mismatch"
    sources={record[0] for record in db.execute("SELECT evidence FROM lesson_sources WHERE lesson=?",
                                                (p["lesson"],))}
    if not set(p["evidence"])<=sources:
        return "improvement_evidence_not_linked"
    if p["cause"] and not db.execute("""SELECT 1 FROM capability_history WHERE id=?
                                         AND state='root_cause_verified'
                                         AND json_extract(payload,'$.reference')=?""",(p["lesson"],p["cause"])).fetchone():
        return "improvement_cause_unverified"
    plan=digest([scope,basis,p])
    saved=db.execute("INSERT OR IGNORE INTO improvement_plans VALUES (?,?,?,?,?,?,?)",
                     (plan,p["lesson"],scope,basis,identity,at,encode(p)))
    return "improvement_candidate" if saved.rowcount else "improvement_duplicate"


def pending(registry,scope,basis,limit=20):
    if basis not in ("observed","controlled","synthetic","historical") or type(limit) is not int or not 1<=limit<=50:
        raise ValueError("bounded improvement request required")
    with registry.connection() as db:
        return [json.loads(payload)|{"id":identity,"source_deployment_authorized":False}
                for identity,payload in db.execute("""SELECT id,payload FROM improvement_plans
                        WHERE scope=? AND basis=? ORDER BY at DESC LIMIT ?""",(scope_key(scope),basis,limit))]
