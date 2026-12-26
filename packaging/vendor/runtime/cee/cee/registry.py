"""Transactional intake for explicit, content-minimized operational receipts."""

import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
SCOPE = ("workspace", "package", "skill", "version", "source_digest")
FIELDS = set(SCOPE) | {"schema", "session", "task", "event", "usage", "outcome", "basis"}
VALUES = {
    "event": {"milestone", "task", "closure", "interrupted", "resumed"},
    "usage": {"installed", "discovered", "loaded", "used", "uncertain"},
    "outcome": {"success", "failure", "pending", "no-new-learning"},
    "basis": {"observed", "historical", "synthetic", "controlled", "unverified"},
}


def validate(receipt):
    if type(receipt) is not dict or set(receipt) != FIELDS:
        raise ValueError("Expected exactly the CEE receipt v1 fields")
    if receipt["schema"] != "cee.receipt.v1":
        raise ValueError("Unsupported receipt schema")
    for key in (set(SCOPE) - {"source_digest"}) | {"session", "task"}:
        if not isinstance(receipt[key], str) or not IDENTIFIER.fullmatch(receipt[key]):
            raise ValueError(f"Invalid identifier for {key}")
    if not isinstance(receipt["source_digest"], str) or not DIGEST.fullmatch(receipt["source_digest"]):
        raise ValueError("Invalid source digest")
    for key, allowed in VALUES.items():
        if not isinstance(receipt[key], str) or receipt[key] not in allowed:
            raise ValueError(f"Invalid value for {key}")


class Registry:
    """Use a dedicated, private, operator-selected state directory."""

    def __init__(self, directory):
        requested = Path(directory).absolute()
        self.directory = requested.parent.resolve(strict=True) / requested.name
        self.directory.mkdir(mode=0o700, exist_ok=True)
        info = self.directory.lstat()
        if self.directory.resolve() != self.directory or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("CEE requires a private state directory owned by the current user")
        self.database = self.directory / "registry.sqlite"
        fd = os.open(self.database, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                raise ValueError("CEE requires a private registry file")
        finally:
            os.close(fd)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute("""CREATE TABLE receipts (
                    sequence INTEGER PRIMARY KEY,
                    digest TEXT UNIQUE NOT NULL,
                    scope TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                db.execute("CREATE INDEX receipts_scope ON receipts(scope, sequence)")
                db.execute("""CREATE TABLE cursors (
                    scope TEXT PRIMARY KEY,
                    sequence INTEGER NOT NULL REFERENCES receipts(sequence)
                )""")
                db.execute("PRAGMA user_version = 1")
            elif version != 1:
                raise ValueError("Unsupported registry version")
            from .store import ensure
            ensure(db)

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            yield db

    def record(self, receipt):
        validate(receipt)
        payload = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(payload.encode()).hexdigest()
        scope = json.dumps([receipt[key] for key in SCOPE])
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """INSERT INTO receipts(digest, scope, payload) VALUES (?, ?, ?)
                   ON CONFLICT(digest) DO NOTHING RETURNING sequence""",
                (digest, scope, payload),
            ).fetchone()
            if row is None:
                return {"status": "duplicate", "digest": digest}
            db.execute(
                """INSERT INTO cursors(scope, sequence) VALUES (?, ?)
                   ON CONFLICT(scope) DO UPDATE SET sequence = excluded.sequence""",
                (scope, row[0]),
            )
        return {"status": "recorded", "digest": digest, "sequence": row[0]}

    def receipts(self, scope, limit=20):
        if len(scope) != len(SCOPE) or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("An exact five-part scope and a limit of 1–100 are required")
        with self.connection() as db:
            rows = db.execute(
                "SELECT payload FROM receipts WHERE scope = ? ORDER BY sequence DESC LIMIT ?",
                (json.dumps(list(scope)), limit),
            )
            return [json.loads(row[0]) for row in rows]
