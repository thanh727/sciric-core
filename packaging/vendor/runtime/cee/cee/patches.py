"""Read-only baseline comparisons and evidence-linked patch candidate records."""

from pathlib import PurePosixPath

from .intake import fixed
from .store import SHA, digest, encode, identifier, scope_key

DDL=(
    """CREATE TABLE IF NOT EXISTS patch_candidates (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, plan TEXT NOT NULL, lesson TEXT NOT NULL,
        recorded_at TEXT NOT NULL, proposal TEXT NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS patch_reviews (
        evidence TEXT PRIMARY KEY, patch TEXT NOT NULL, scope TEXT NOT NULL, basis TEXT NOT NULL,
        result TEXT NOT NULL, recorded_at TEXT NOT NULL, reference TEXT NOT NULL) WITHOUT ROWID""",
)


def sha(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def validate(kind,p):
    if kind=="patch_candidate":
        fixed(p,{"schema","plan","lesson","baseline_manifest","candidate_manifest","current_source_digest","files","regression","risk"})
        if (p["schema"]!="cee.patch-candidate.v1" or not all(sha(p[k]) for k in ("plan","lesson","baseline_manifest","candidate_manifest","current_source_digest"))
            or p["baseline_manifest"]==p["candidate_manifest"] or not all(identifier(p[k]) for k in ("regression","risk"))
            or not isinstance(p["files"],list) or not 1<=len(p["files"])<=24):
            raise ValueError("exact baseline, candidate, lesson and targeted regression are required")
        seen=set()
        for file in p["files"]:
            fixed(file,{"path","before","after"})
            name=file["path"]
            if (not isinstance(name,str) or len(name)>180 or any(not identifier(part) for part in name.split("/"))
                or ".." in PurePosixPath(name).parts or name in seen or not all(sha(file[k]) for k in ("before","after"))
                or file["before"]==file["after"]):
                raise ValueError("changed files require safe relative paths and separate digests")
            seen.add(name)
    else:
        fixed(p,{"schema","patch","baseline_manifest","candidate_manifest","regression","outcome","reference"})
        if (p["schema"]!="cee.patch-review.v1" or not all(sha(p[k]) for k in ("patch","baseline_manifest","candidate_manifest"))
            or not all(identifier(p[k]) for k in ("regression","reference")) or p["outcome"] not in ("pass","fail","pending")):
            raise ValueError("exact patch and regression evidence required")


def process(db,row,p):
    _,identity,scope,kind,basis,actor,at,_=row
    if kind=="patch_candidate":
        from json import loads
        if loads(scope)["source_digest"]!=p["current_source_digest"]:
            return "patch_source_revision_mismatch"
        plan=db.execute("SELECT lesson,scope,basis FROM improvement_plans WHERE id=?",(p["plan"],)).fetchone()
        state=db.execute("SELECT state FROM lessons WHERE id=?",(p["lesson"],)).fetchone()
        if not plan or plan!=(p["lesson"],scope,basis) or not state or state[0] not in ("validated","approved"):
            return "patch_verified_scoped_plan_required"
        patch=digest([scope,basis,p])
        saved=db.execute("INSERT OR IGNORE INTO patch_candidates VALUES (?,?,?,?,?,?,?)",
                         (patch,scope,basis,p["plan"],p["lesson"],at,encode(p)))
        return "patch_candidate_recorded" if saved.rowcount else "patch_duplicate"
    import json
    found=db.execute("""SELECT proposal FROM patch_candidates WHERE id=? AND scope=? AND basis=?""",
                     (p["patch"],scope,basis)).fetchone()
    if not found:
        return "patch_review_not_in_scope"
    candidate=json.loads(found[0])
    if any(p[k]!=candidate[k] for k in ("baseline_manifest","candidate_manifest","regression")):
        return "patch_review_digest_mismatch"
    db.execute("INSERT INTO patch_reviews VALUES (?,?,?,?,?,?,?)",
               (identity,p["patch"],scope,basis,p["outcome"],at,p["reference"]))
    return "patch_regression_"+p["outcome"]


def describe(registry,scope,basis,limit=20):
    import json
    if type(limit) is not int or not 1<=limit<=50:
        raise ValueError("bounded patch retrieval required")
    with registry.connection() as db:
        return [{"patch":identity,"proposal":json.loads(p),"review":state or "pending","automatic_install":False}
                for identity,p,state in db.execute("""SELECT c.id,c.proposal,
                       (SELECT r.result FROM patch_reviews r WHERE c.id=r.patch ORDER BY r.recorded_at DESC LIMIT 1)
                       FROM patch_candidates c WHERE c.scope=? AND c.basis=? ORDER BY c.recorded_at DESC LIMIT ?""",
                    (scope_key(scope),basis,limit))]
