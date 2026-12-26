"""Authenticated local reference exchange for the CRO-008 wire contracts."""

import hashlib
import hmac
import json
import re

from .intake import check_payload, fixed
from .learning import select_guidance
from .store import SHA, digest, encode, now, scope_key
from .trust import _read_key, active, append

INBOUND = "cro.cee.outbox.v1"
RETURN = "cee.cro.learning.v1"
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z", re.ASCII)
BASES = {"observed", "controlled", "historical", "synthetic"}
CATEGORIES = {"routing": "routing", "compaction": "context", "retrieval": "retrieval",
              "budget": "resources", "quality": "quality", "recovery": "rework"}
KEYS = {"workspace", "package", "skill", "version", "correlation_id", "evidence_ref"}


def available(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cro008_receipts (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, actor TEXT NOT NULL, basis TEXT NOT NULL,
        acknowledgement TEXT NOT NULL
    ) WITHOUT ROWID""")


def valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def authority(db, actor, scope, basis, role, key):
    entry = db.execute("SELECT role,scope,bases,key_hash,active FROM producers WHERE id=?", (actor,)).fetchone()
    if not entry or entry[:2] != (role, scope) or not entry[4] or basis not in json.loads(entry[2]) or not active(db,actor):
        raise ValueError("CRO interface actor or workspace is not enrolled for this action")
    if not hmac.compare_digest(entry[3], hashlib.sha256(key).hexdigest()):
        raise ValueError("CRO interface credential does not match enrollment")


def wire(envelope, event_id):
    fixed(envelope, KEYS | {"schema", "kind", "basis", "source_sha256"})
    if (envelope["schema"] != INBOUND or any(not valid(KEY, envelope[field]) for field in KEYS)
        or not isinstance(envelope["kind"], str) or envelope["kind"] not in CATEGORIES
        or not isinstance(envelope["basis"], str) or envelope["basis"] not in BASES
        or not valid(SHA, envelope["source_sha256"]) or not valid(SHA, event_id)
        or not hmac.compare_digest(digest(envelope), event_id)):
        raise ValueError("invalid CRO-008 reference or canonical identifier")
    return {k: envelope[k] for k in ("workspace", "package", "skill", "version")} | {
        "source_digest": envelope["source_sha256"]}


def signature(key, label, material):
    return hmac.new(key, encode([label, material]).encode(), hashlib.sha256).hexdigest()


def sign_delivery(actor, event_id, envelope, credential):
    wire(envelope, event_id)
    body = {"id": event_id, "evidence": envelope, "actor": actor}
    return body | {"signature": signature(_read_key(credential), INBOUND, body)}


def accept(registry, signed, credential):
    fixed(signed, {"id", "evidence", "actor", "signature"})
    evidence, event_id, actor = signed["evidence"], signed["id"], signed["actor"]
    scope = wire(evidence, event_id)
    scope_id = scope_key(scope)
    key = _read_key(credential)
    body = {k: v for k, v in signed.items() if k != "signature"}
    expected = signature(key, INBOUND, body)
    if not valid(KEY, actor) or not valid(SHA, signed["signature"]) or not hmac.compare_digest(expected, signed["signature"]):
        raise ValueError("CRO-008 producer signature verification failed")
    basis = evidence["basis"]
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        authority(db, actor, scope_id, basis, "observer", key)
        available(db)
        stored = db.execute("SELECT acknowledgement,scope,basis FROM cro008_receipts WHERE id=?", (event_id,)).fetchone()
        if stored:
            if stored[1:] != (scope_id, basis):
                raise ValueError("CRO-008 receipt identity has changed scope")
            return json.loads(stored[0])
        from .selective import opted_out
        if opted_out(db,scope):
            response={"id":event_id,"workspace":scope["workspace"],"status":"rejected","reference":"workspace-opted-out"}
            db.execute("INSERT INTO cro008_receipts VALUES (?,?,?,?,?)",(event_id,scope_id,actor,basis,encode(response)))
            return response
        payload = {"category": CATEGORIES[evidence["kind"]], "reference": evidence["evidence_ref"],
                   "effective_model": None, "model_basis": "unknown", "task_result": "unknown",
                   "execution_status": "unknown", "quality_acceptance": "unknown", "metrics": {}, "protocol": INBOUND}
        check_payload("resource", payload)
        receipt = {"schema": "cee.evidence.v2", "actor": actor, "id": event_id, "kind": "resource",
                   "scope": scope, "basis": basis, "at": now(), "payload": payload}
        recorded = append(db, receipt, identity=digest([INBOUND, event_id]))
        response = {"id": event_id, "workspace": evidence["workspace"], "status": "accepted",
                    "reference": recorded["identity"]}
        db.execute("INSERT INTO cro008_receipts VALUES (?,?,?,?,?)",
                   (event_id, scope_id, actor, basis, encode(response)))
        return response


def return_reference(registry, scope, *, actor, credential, lesson, policy, task_family, environment,
                     facts, basis="observed"):
    if scope.get("package") != "cro" or not valid(KEY, scope.get("workspace")) or not valid(KEY, actor):
        raise ValueError("an enrolled CRO workspace and reviewer required")
    if basis not in ("observed", "controlled") or not valid(SHA, policy) or not valid(SHA, lesson):
        raise ValueError("invalid review cohort, lesson or trusted policy digest")
    key = _read_key(credential)
    scoped = scope_key(scope)
    with registry.connection() as db:
        db.execute("BEGIN")
        authority(db, actor, scoped, basis, "reviewer", key)
        found = select_guidance(db, scope, task_family=task_family, environment=environment, facts=facts,
                                basis=basis, limit=50)
        state = next((entry for entry in found["guidance"] if entry["lesson"] == lesson), None)
        verification = db.execute("""SELECT evidence,event FROM lesson_history
                                     WHERE id=? AND event IN ('validated','approved')
                                     ORDER BY seq DESC LIMIT 1""", (lesson,)).fetchone()
        if state is None or verification is None:
            raise ValueError("lesson is unavailable, unresolved, conflicting, or outside scope")
        record = {"schema": RETURN, "workspace": scope["workspace"], "lesson_ref": lesson,
                  "evidence_sha256": digest([scoped, state["revision"], *verification]), "policy_sha256": policy}
    wrapper = {"envelope": record, "reviewer": actor, "basis": basis, "scope": scope,
               "applicability": {"task_family": task_family, "environment": environment, "facts": facts}}
    return wrapper | {"signature": signature(key, RETURN, wrapper)}


def verify_reference(registry, signed, credential, *, scope, policy, basis="observed"):
    fixed(signed, {"envelope", "reviewer", "basis", "scope", "applicability", "signature"})
    record = signed["envelope"]
    fixed(record, {"schema", "workspace", "lesson_ref", "evidence_sha256", "policy_sha256"})
    if (record["schema"] != RETURN or record["workspace"] != scope.get("workspace")
        or not valid(SHA, policy) or record["policy_sha256"] != policy or signed["basis"] != basis
        or signed["scope"] != scope or not valid(KEY, signed["reviewer"])
        or not all(valid(SHA, record[k]) for k in ("lesson_ref", "evidence_sha256"))):
        return False
    fixed(signed["applicability"], {"task_family", "environment", "facts"})
    # Recompute the scoped and reviewed record to detect withdrawal, changed evidence, and conflicts.
    try:
        expected = return_reference(registry, scope, actor=signed["reviewer"], credential=credential,
                                    lesson=record["lesson_ref"], policy=policy, basis=basis, **signed["applicability"])
    except ValueError:
        return False
    return (expected["envelope"] == record and valid(SHA, signed["signature"])
            and hmac.compare_digest(expected["signature"], signed["signature"]))
