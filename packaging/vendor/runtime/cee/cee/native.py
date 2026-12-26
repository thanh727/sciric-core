"""Scoped projection of supported Codex notifications for an enrolled producer."""

import hashlib
import hmac
import json

from .intake import check_payload
from .store import digest, encode, identifier, now, scope_key
from .trust import _read_key, append, authenticate, sign

TERMINAL = {"completed", "failed", "interrupted"}


def pseudonym(key, domain, value):
    if not identifier(value):
        raise ValueError("invalid runtime reference")
    return hmac.new(key, (domain+"\0"+value).encode(), hashlib.sha256).hexdigest()[:32]


def enroll_thread(registry, source, actor, scope, thread, credential):
    key = _read_key(credential)
    if not identifier(source) or not identifier(actor) or scope.get("package") != "codex-runtime":
        raise ValueError("an exact enrolled runtime scope is required")
    fingerprint = hashlib.sha256(key).hexdigest()
    scope_id = scope_key(scope)
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        enrolled = db.execute("SELECT role,scope,key_hash,active FROM producers WHERE id=?", (actor,)).fetchone()
        if enrolled != ("observer", scope_id, fingerprint, 1):
            raise ValueError("runtime thread requires its active scoped observer")
        data = {"actor": actor, "thread": pseudonym(key, "thread", thread)}
        db.execute("INSERT INTO enrollments VALUES (?,?,?,?,?,?)", (source, "codex-native", "", scope_id, encode(data), "{}"))
    return {"status": "enrolled", "interface": "codex.app-server.scoped"}


def receive_notification(registry, source, message, credential, basis="observed"):
    if not isinstance(message, dict) or not isinstance(message.get("params"), dict):
        raise ValueError("expected a scoped lifecycle notification")
    key = _read_key(credential)
    params = message["params"]
    session = pseudonym(key, "thread", params.get("threadId"))
    method = message.get("method")
    if method == "thread/closed":
        status, task = "closed", "thread"
    elif method in ("turn/started", "turn/completed"):
        turn = params.get("turn")
        if not isinstance(turn, dict) or not isinstance(turn.get("status"), str):
            raise ValueError("expected a verified Turn status")
        task = pseudonym(key, "turn", turn.get("id"))
        status = turn["status"]
        if method == "turn/started" and status == "inProgress":
            status = "started"
        elif method != "turn/completed" or status not in TERMINAL:
            raise ValueError("runtime status does not match the lifecycle notification")
    else:
        raise ValueError("unsupported scoped lifecycle method")
    with registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT scope,options FROM enrollments WHERE id=? AND kind='codex-native'", (source,)).fetchone()
        if row is None:
            raise ValueError("runtime source is not enrolled")
        scope, options = map(json.loads, row)
        if options["thread"] != session:
            raise ValueError("notification is outside the enrolled runtime thread")
        payload = dict(session=session, task=task, runtime_status=status, task_result="unknown",
                       quality_acceptance="unknown", skill_usage="unknown", skill_reference=None)
        record = dict(schema="cee.evidence.v2", actor=options["actor"], id=digest([source, task, status]),
                      kind="lifecycle", scope=scope, basis=basis, at=now(), payload=payload)
        authenticate(db, record, sign(record, credential), key)
        check_payload("lifecycle", payload)
        from .selective import opted_out
        if opted_out(db,scope):
            return {"status":"workspace_opted_out"}
        return append(db, record)
