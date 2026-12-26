"""Restricted, durable evidence lifecycle for local continuous learning."""

from collections import Counter
import json
from cro_observe_store import encode, parse_time, pseudonym
from cro_routing import _identifier

SCHEMA = 1
NEXT = {
    None: {"candidate_observation"},
    "candidate_observation": {"under_review"},
    "under_review": {"verified_lesson","rejected"},
    "verified_lesson": {"proposed_improvement"},
    "proposed_improvement": {"accepted","rejected"},
    "accepted": {"verified_implementation"},
    "verified_implementation": {"regression_monitoring"},
    "rejected": set(), "regression_monitoring": set(),
}
CAPABILITY = ("retrieval","context","routing","registry","performance","budget","learning","deployment")
IMPACT = ("small","moderate","high","unknown")
RISK = ("low","medium","high","unknown")
MEASUREMENT = ("replay","paired_comparison","acceptance_review","continuity_check")


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS evolution (
        identity TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY(identity,stage)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS evolution_time ON evolution(at)")


def validate(record):
    fields={"schema","evidence_key","at","stage","capability","expected_benefit","risk","validation",
            "independent_verified","owner_authorized","recommendation_outcome"}
    if not isinstance(record,dict) or set(record)!=fields or type(record["schema"]) is not int or record["schema"]!=SCHEMA:
        raise ValueError("invalid evolution evidence envelope")
    if not _identifier(record["evidence_key"]) or not parse_time(record["at"]) or record["stage"] not in tuple(NEXT)[1:]:
        raise ValueError("invalid evidence identity, timestamp or stage")
    if (record["capability"] not in CAPABILITY or record["expected_benefit"] not in IMPACT or record["risk"] not in RISK
            or record["validation"] not in MEASUREMENT or type(record["independent_verified"]) is not bool
            or type(record["owner_authorized"]) is not bool
            or record["recommendation_outcome"] not in ("accepted","rejected","unobservable")):
        raise ValueError("invalid evidence classification")
    if record["stage"] in ("verified_lesson","verified_implementation") and not record["independent_verified"]:
        raise ValueError("verified stage requires independent evidence")
    if record["stage"] in ("accepted","rejected") and not record["owner_authorized"]:
        raise ValueError("owner decision required")
    if (record["stage"] in ("accepted","rejected") and record["capability"]=="routing"
            and record["recommendation_outcome"]!=record["stage"]):
        raise ValueError("recommendation and owner decision disagree")
    return record


def record_evidence(db, key, record, now):
    validate(record)
    at = parse_time(record["at"])
    if at > now:
        raise ValueError("evidence timestamp is in the future")
    evidence_identity = pseudonym(key,"resource-evidence", record["evidence_key"])
    payload = encode({k:v for k,v in record.items() if k not in ("evidence_key","at","stage")})
    existing = db.execute("SELECT at,data FROM evolution WHERE identity=? AND stage=?",
                          (evidence_identity,record["stage"])).fetchone()
    if existing:
        if (existing["at"],existing["data"]) == (at.isoformat(),payload):
            return False
        raise ValueError("conflicting duplicate evidence")
    prior = db.execute("SELECT stage,at,data FROM evolution WHERE identity=? ORDER BY at DESC LIMIT 1",(evidence_identity,)).fetchone()
    previous = prior["stage"] if prior else None
    if (record["stage"] not in NEXT[previous] or (prior and (
        at.isoformat() <= prior["at"] or json.loads(prior["data"])["capability"]!=record["capability"]
    ))):
        raise ValueError("invalid evolution transition")
    db.execute("INSERT INTO evolution VALUES (?,?,?,?)",(evidence_identity,record["stage"],at.isoformat(),payload))
    return True


def evidence_summary(db, left, right):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='evolution'").fetchone():
        return dict(schema=1,coverage=None,stages={},recommendation_outcomes={},proposal_candidates=[])
    stages, outcomes, candidates = Counter(),Counter(),[]
    for row in db.execute("SELECT stage,data FROM evolution WHERE at>=? AND at<? ORDER BY at,identity",
                          (left.isoformat(),right.isoformat())):
        data = json.loads(row["data"])
        stages[row["stage"]]+=1
        if data["capability"]=="routing" and row["stage"] in ("accepted","rejected"):
            outcomes[data["recommendation_outcome"]]+=1
        if row["stage"]=="proposed_improvement":
            candidate={k:data[k] for k in ("capability","expected_benefit","risk","validation")}
            candidates.append(candidate)
    benefit={key:i for i,key in enumerate(IMPACT)}
    risk={key:i for i,key in enumerate(RISK)}
    candidates.sort(key=lambda row:(row["expected_benefit"]=="unknown",-benefit[row["expected_benefit"]],
                                    risk[row["risk"]],row["capability"],row["validation"]))
    return dict(schema=1,coverage="explicit_reviewed_local_records",stages=dict(stages),
                recommendation_outcomes=dict(outcomes),proposal_candidates=candidates[:12],
                automatic_policy_change=False)
