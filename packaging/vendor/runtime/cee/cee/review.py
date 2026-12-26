"""Independent assessments bound to an exact selective lesson revision."""

import json

from .intake import fixed
from .store import identifier


DDL=(
    """CREATE TABLE IF NOT EXISTS selective_reviews (
        evidence TEXT PRIMARY KEY, scope TEXT NOT NULL, basis TEXT NOT NULL, lesson TEXT,
        subject TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, metric TEXT NOT NULL,
        eligible INTEGER NOT NULL, successful INTEGER NOT NULL, reference TEXT NOT NULL,
        UNIQUE(scope,basis,metric,subject)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS selective_review_report ON selective_reviews(at,basis,metric)",
)
METRICS={"feedback_capture","learning_precision","defect_recurrence","improvement_integration",
         "unnecessary_learning","no_learning_fast_path"}


def validate(p):
    fixed(p,{"schema","lesson","revision","subject","reference","validation","metric","eligible","successful"})
    if (p["schema"]!="cee.review.v1" or not identifier(p["subject"]) or not identifier(p["reference"])
        or not isinstance(p["metric"],str) or p["metric"] not in METRICS|{"guidance_validation"}
        or type(p["eligible"]) is not bool or type(p["successful"]) is not bool
        or (p["successful"] and not p["eligible"])):
        raise ValueError("invalid independent assessment")
    if p["lesson"] is not None and (not identifier(p["lesson"]) or type(p["revision"]) is not int or p["revision"]<1):
        raise ValueError("exact lesson and revision required")
    if p["metric"]=="guidance_validation" and (p["lesson"] is None or not identifier(p["validation"])):
        raise ValueError("validation type and exact lesson required")


def apply(db,row,p):
    from .learning import _decide,_role
    seq,identity,key,kind,basis,actor,at,_=row
    role=_role(db,actor)
    if role is None or role[0]!="reviewer" or basis=="unverified":
        return "review_authority_missing"
    if p["lesson"] is not None:
        lesson=db.execute("SELECT scope,basis,origin,revision FROM lessons WHERE id=?",(p["lesson"],)).fetchone()
        if not lesson or (lesson[0],lesson[1],lesson[3])!=(key,basis,p["revision"]) or lesson[2]==actor:
            return "review_lesson_outside_scope"
    if p["metric"]=="guidance_validation":
        test=db.execute("SELECT required_validation FROM selective_constraints WHERE lesson=?",(p["lesson"],)).fetchone()
        if not test or test[0]!=p["validation"] or not p["eligible"]:
            return "review_validation_mismatch"
    exists=db.execute("""INSERT OR IGNORE INTO selective_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                      (identity,key,basis,p["lesson"],p["subject"],actor,at,p["metric"],p["eligible"],p["successful"],p["reference"]))
    if not exists.rowcount:
        return "review_duplicate"
    if p["metric"]=="guidance_validation":
        kind="validate" if p["successful"] else "reject_validation"
        return _decide(db,(*row[:3],kind,*row[4:]),p,checked_revision=True)
    return "independent_metric_review"
