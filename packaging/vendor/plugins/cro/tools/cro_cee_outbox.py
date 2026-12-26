"""Durable, reference-only CRO evidence pending a verified CEE consumer."""

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from cro_platform import open_regular, private_directory, private_regular

from cro_report_clock import ensure_clock

KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", re.ASCII)
DIGEST = re.compile(r"[a-f0-9]{64}", re.ASCII)
IDS = {"workspace", "package", "skill", "version", "correlation_id", "evidence_ref"}
KINDS = {"routing", "compaction", "retrieval", "budget", "quality", "recovery"}
BASES = {"observed", "controlled", "historical", "synthetic"}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def envelope(record):
    if not isinstance(record, dict) or set(record) != IDS | {"schema", "kind", "basis", "source_sha256"}:
        raise ValueError("unexpected CEE envelope fields")
    if record["schema"] != "cro.cee.outbox.v1":
        raise ValueError("unsupported CEE envelope version")
    if any(not _matches(KEY, record[key]) for key in IDS) or not _matches(DIGEST, record["source_sha256"]):
        raise ValueError("expected opaque identifiers and a source digest")
    if record["kind"] not in tuple(KINDS) or record["basis"] not in tuple(BASES):
        raise ValueError("unsupported evidence kind or basis")
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _activity(db, cohort, event):
    db.execute("""INSERT INTO exchange_activity(day,basis,event,count)
                  VALUES(date('now','+7 hours'),?,?,1)
                  ON CONFLICT(day,basis,event) DO UPDATE SET count=count+1""", (cohort, event))


class Outbox:
    def __init__(self, directory):
        requested = Path(directory).absolute()
        directory = requested.parent.resolve(strict=True) / requested.name
        directory.mkdir(mode=0o700, exist_ok=True)
        self.path = directory / "outbox.sqlite"
        try:
            private_directory(directory)
            fd = open_regular(self.path, os.O_CREAT | os.O_RDWR)
            try:
                private_regular(self.path, fd)
            finally:
                os.close(fd)
        except PermissionError as exc:
            raise ValueError("outbox requires private state") from exc
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS pending_evidence (
                digest TEXT PRIMARY KEY, workspace TEXT NOT NULL, payload TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS pending_scope ON pending_evidence(workspace)")
            db.execute("""CREATE TABLE IF NOT EXISTS delivery_receipts (
                digest TEXT PRIMARY KEY, consumer TEXT NOT NULL,
                status TEXT NOT NULL, acknowledgement TEXT NOT NULL
            )""")
            for table in ("pending_evidence", "delivery_receipts"):
                ensure_clock(db, table)
            db.execute("""CREATE TABLE IF NOT EXISTS exchange_activity (
                day TEXT NOT NULL, basis TEXT NOT NULL, event TEXT NOT NULL, count INTEGER NOT NULL,
                PRIMARY KEY(day,basis,event)
            ) WITHOUT ROWID""")

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def enqueue(self, record, *, typed=None):
        payload = envelope(record)
        event_id = hashlib.sha256(payload.encode()).hexdigest()
        with self._connect() as db:
            row = db.execute(
                """INSERT INTO pending_evidence(digest,workspace,payload,recorded_at) VALUES (?, ?, ?,CURRENT_TIMESTAMP)
                   ON CONFLICT(digest) DO NOTHING""",
                (event_id, record["workspace"], payload),
            )
            if typed is not None:
                encoded = json.dumps(typed, sort_keys=True, separators=(",", ":"), allow_nan=False)
                if len(encoded.encode()) > 8192:
                    raise ValueError("typed evidence exceeds exchange limit")
                checksum = hashlib.sha256(encoded.encode()).hexdigest()
                db.execute("""CREATE TABLE IF NOT EXISTS delivery_typed (
                    digest TEXT PRIMARY KEY, payload TEXT NOT NULL, checksum TEXT NOT NULL
                )""")
                if row.rowcount:
                    db.execute("INSERT INTO delivery_typed VALUES (?,?,?)", (event_id, encoded, checksum))
                else:
                    previous = db.execute("SELECT payload,checksum FROM delivery_typed WHERE digest=?",
                                          (event_id,)).fetchone()
                    if previous != (encoded, checksum):
                        raise ValueError("same evidence identity has different typed material")
            status = "queued" if row.rowcount else "duplicate"
            _activity(db, record["basis"], f"enqueue_{status}")
            return {"id": event_id, "status": status}

    def pending(self, workspace, limit=20):
        if not _matches(KEY, workspace) or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("expected a workspace identifier and limit in 1–100")
        with self._connect() as db:
            rows = db.execute(
                """SELECT digest,payload FROM pending_evidence WHERE workspace=?
                   AND digest NOT IN (SELECT digest FROM delivery_receipts)
                   ORDER BY rowid LIMIT ?""",
                (workspace, limit),
            ).fetchall()
        output = []
        for event_id, payload in rows:
            record = json.loads(payload)
            if (payload != envelope(record) or record["workspace"] != workspace
                    or hashlib.sha256(payload.encode()).hexdigest() != event_id):
                raise ValueError("outbox integrity check failed")
            output.append({"id": event_id, "evidence": record})
        return output

    def record_advisory_observation(self, occurrence, basis, status):
        """Keep only local reportable status. This records neither lesson text nor adoption."""
        if (not _matches(KEY, occurrence) or basis not in BASES
                or status not in ("reference_available", "policy_conflict", "validation_required",
                                  "invalid_reference", "out_of_scope")):
            raise ValueError("invalid advisory observation")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS advisory_observations (
                occurrence TEXT PRIMARY KEY, basis TEXT NOT NULL, status TEXT NOT NULL,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            ) WITHOUT ROWID""")
            db.execute("CREATE INDEX IF NOT EXISTS advisory_report_clock ON advisory_observations(recorded_at)")
            result = db.execute("INSERT OR IGNORE INTO advisory_observations(occurrence,basis,status) VALUES (?,?,?)",
                                (occurrence, basis, status))
            return result.rowcount == 1

    def deliver_one(self, workspace, consumer, *, authorize, now=None, enrollment=None):
        """Deliver through an enrolled local endpoint that deduplicates event IDs.

        Consumer acknowledgement is committed separately from authoritative
        evidence. A crash before commit can replay the same event ID.
        """
        if not _matches(KEY, workspace):
            raise ValueError("workspace identifier required")
        if consumer is None or not _matches(KEY, consumer.identity):
            return {"status": "deferred"}
        if authorize(workspace, consumer) is not True:
            return {"status": "deferred"}
        if consumer.protocol != "cro.cee.outbox.v1":
            return {"status": "deferred", "reason": "incompatible_protocol"}

        if now is not None and (type(now) is not int or not 0 <= now < 2**53):
            raise ValueError("delivery clock must be an integer epoch")
        parameters = (workspace, now, now)
        filter_scope = ""
        if enrollment is not None:
            package, skill, version, source_digest, basis = enrollment
            # Invalid rows are selected for integrity quarantine. A valid row
            # for a different enrollment stays pending for its own peer.
            filter_scope = """AND CASE WHEN NOT json_valid(e.payload) THEN 1
                WHEN json_extract(e.payload,'$.schema') IS NULL THEN 1
                ELSE json_extract(e.payload,'$.package')=? AND json_extract(e.payload,'$.skill')=?
                  AND json_extract(e.payload,'$.version')=? AND json_extract(e.payload,'$.source_sha256')=?
                  AND json_extract(e.payload,'$.basis')=? END"""
            parameters += (package, skill, version, source_digest, basis)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS delivery_retry (
                digest TEXT PRIMARY KEY, attempts INTEGER NOT NULL, due INTEGER NOT NULL
            )""")
            ensure_clock(db, "delivery_retry")
            row = db.execute(
                f"""SELECT e.digest,e.payload,coalesce(r.attempts,0)
                   FROM pending_evidence e LEFT JOIN delivery_retry r ON r.digest=e.digest
                   WHERE e.workspace=? AND e.digest NOT IN (SELECT digest FROM delivery_receipts)
                   AND (? IS NULL OR coalesce(r.due,0)<=?)
                   {filter_scope} ORDER BY e.rowid LIMIT 1""",
                parameters,
            ).fetchone()
            if row is None:
                return {"status": "empty"}
            event_id, payload, attempts = row
            try:
                evidence = json.loads(payload)
                if (payload != envelope(evidence) or evidence["workspace"] != workspace
                        or hashlib.sha256(payload.encode()).hexdigest() != event_id):
                    raise ValueError("outbox integrity check failed")
            except (TypeError, ValueError):
                if now is None:
                    raise
                db.execute("INSERT INTO delivery_receipts(digest,consumer,status,acknowledgement,recorded_at) VALUES (?, ?, ?, ?,CURRENT_TIMESTAMP)",
                           (event_id, consumer.identity, "quarantined", "invalid_envelope"))
                return {"status": "quarantined", "reason": "invalid_envelope", "id": event_id}
            try:
                typed_table = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_typed'"
                ).fetchone()
                typed = db.execute("SELECT payload,checksum FROM delivery_typed WHERE digest=?",
                                   (event_id,)).fetchone() if typed_table else None
                if typed is None:
                    ack = consumer.accept(event_id, evidence)
                else:
                    if not callable(getattr(consumer, "accept_with_resource", None)):
                        return {"status": "deferred", "reason": "typed_protocol_unavailable", "id": event_id}
                    if hashlib.sha256(typed[0].encode()).hexdigest() != typed[1]:
                        raise ValueError("typed evidence checksum mismatch")
                    ack = consumer.accept_with_resource(event_id, evidence, json.loads(typed[0]))
            except (OSError, sqlite3.OperationalError):
                if now is None:
                    return {"status": "deferred", "id": event_id}
                attempts += 1
                _activity(db, evidence["basis"], "retry_failure")
                if attempts >= 5:
                    db.execute("INSERT INTO delivery_receipts(digest,consumer,status,acknowledgement,recorded_at) VALUES (?, ?, ?, ?,CURRENT_TIMESTAMP)",
                               (event_id, consumer.identity, "quarantined", "retry_limit"))
                    return {"status": "quarantined", "reason": "retry_limit", "id": event_id}
                db.execute("""INSERT INTO delivery_retry(digest,attempts,due,recorded_at) VALUES (?,?,?,CURRENT_TIMESTAMP)
                              ON CONFLICT(digest) DO UPDATE SET attempts=excluded.attempts,due=excluded.due,
                                  recorded_at=excluded.recorded_at""",
                           (event_id, attempts, now + 15 * 2**(attempts - 1)))
                return {"status": "deferred", "id": event_id, "attempts": attempts}
            except ValueError:
                if now is None:
                    raise
                db.execute("INSERT INTO delivery_receipts(digest,consumer,status,acknowledgement,recorded_at) VALUES (?, ?, ?, ?,CURRENT_TIMESTAMP)",
                           (event_id, consumer.identity, "quarantined", "peer_rejected_authority"))
                return {"status": "quarantined", "reason": "peer_rejected_authority", "id": event_id}
            if (not isinstance(ack, dict) or set(ack) != {"id", "workspace", "status", "reference"}
                    or ack["id"] != event_id or ack["workspace"] != workspace
                    or ack["status"] not in ("accepted", "rejected") or not _matches(KEY, ack["reference"])):
                db.execute("INSERT INTO delivery_receipts(digest,consumer,status,acknowledgement,recorded_at) VALUES (?, ?, ?, ?,CURRENT_TIMESTAMP)",
                           (event_id, consumer.identity, "quarantined", "invalid_acknowledgement"))
                return {"status": "quarantined", "reason": "invalid_acknowledgement", "id": event_id}
            db.execute("INSERT INTO delivery_receipts(digest,consumer,status,acknowledgement,recorded_at) VALUES (?, ?, ?, ?,CURRENT_TIMESTAMP)",
                       (event_id, consumer.identity, ack["status"], ack["reference"]))
            _activity(db, evidence["basis"], "receipt_after_retry" if attempts else "receipt_without_recorded_retry")
            return {"status": ack["status"], "id": event_id}


def learning_reference(record, *, workspace, policy_sha256, validate):
    """Accept only independently validated scoped references, with no policy mutation."""
    if not isinstance(record, dict) or set(record) != {
        "schema", "workspace", "lesson_ref", "evidence_sha256", "policy_sha256"
    } or record["schema"] != "cee.cro.learning.v1":
        raise ValueError("unsupported learning return")
    if (not _matches(KEY, workspace) or record["workspace"] != workspace
            or not _matches(KEY, record["lesson_ref"])
            or not _matches(DIGEST, record["evidence_sha256"])
            or not _matches(DIGEST, record["policy_sha256"])):
        raise ValueError("invalid learning reference")
    if not _matches(DIGEST, policy_sha256) or record["policy_sha256"] != policy_sha256:
        return {"status": "policy_conflict"}
    if validate(record.copy()) is not True:
        return {"status": "validation_required"}
    return {"status": "reference_available", "lesson_ref": record["lesson_ref"], "automatic_policy_change": False}
