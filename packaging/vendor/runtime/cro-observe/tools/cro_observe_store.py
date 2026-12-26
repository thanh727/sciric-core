"""Private versioned store for allowlisted CRO operational metadata."""

from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import NamedTemporaryFile
from uuid import uuid4
from zoneinfo import ZoneInfo
from cro_knowledge import migrate
from cro_platform import open_regular, private_directory as check_directory, private_regular
from cro_telemetry import merge_response

ZONE = ZoneInfo("Asia/Saigon")
from cro_lifecycle_reconcile import ensure as ensure_lifecycle, passive as passive_lifecycle

SCHEMA = 1
DEFAULT_RETENTION = 30

DDL = (
    """CREATE TABLE IF NOT EXISTS events (
        identity TEXT PRIMARY KEY, day TEXT NOT NULL, at TEXT NOT NULL,
        session TEXT, project TEXT, turn TEXT, kind TEXT NOT NULL, data TEXT NOT NULL
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS events_day ON events(day)",
    """CREATE TABLE IF NOT EXISTS cursors (
        file TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, position INTEGER NOT NULL,
        state TEXT NOT NULL, touched TEXT NOT NULL, size INTEGER NOT NULL,
        mtime INTEGER NOT NULL
    ) WITHOUT ROWID""",
    "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS dirty_days (day TEXT PRIMARY KEY) WITHOUT ROWID",
    """CREATE TABLE IF NOT EXISTS findings (
        finding_id TEXT NOT NULL, day TEXT NOT NULL, frequency INTEGER NOT NULL,
        evidence TEXT NOT NULL, PRIMARY KEY (finding_id, day)
    ) WITHOUT ROWID""",
)


def default_home():
    return Path(os.environ.get("CRO_HOME") or Path.home() / ".local/share/cro-observe")


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return check_directory(path)

def atomic_write(path, data):
    """Publish a complete file with owner-only permissions."""
    with NamedTemporaryFile(dir=path.parent, prefix=".cro-", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def secret(home):
    path = home / "key"
    # Publish a fully written key atomically, without replacing a concurrent key.
    if not path.exists():
        with NamedTemporaryFile(dir=home, prefix=".key-", delete=False) as temp:
            staged = Path(temp.name)
            try:
                temp.write(secrets.token_bytes(32))
                temp.close()
                try:
                    os.link(staged, path)
                except FileExistsError:
                    pass
            finally:
                staged.unlink(missing_ok=True)
    descriptor = open_regular(path)
    with os.fdopen(descriptor, "rb") as handle:
        private_regular(path, handle.fileno(), single_link=False)
        key = handle.read(33)
    if len(key) != 32:
        raise ValueError("invalid CRO key size")
    return key


def pseudonym(key, domain, value):
    if not isinstance(value, str) or not value or len(value) > 8192:
        return None
    return hmac.new(key, (domain + "\0" + value).encode("utf-8", "surrogatepass"), sha256).hexdigest()[:32]


def parse_time(value):
    if not isinstance(value, str) or not 10 <= len(value) <= 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone(ZONE)
    except (ValueError, OverflowError):
        pass
    return None


def encode(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


@contextmanager
def connect(home, *, timeout=2.0):
    private_directory(home)
    path = home / "observe.sqlite3"
    fd = open_regular(path, os.O_CREAT | os.O_RDWR)
    try:
        private_regular(path, fd)
    finally:
        os.close(fd)
    db = sqlite3.connect(path, timeout=timeout)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA secure_delete=ON")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("BEGIN IMMEDIATE")
                for statement in DDL:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={SCHEMA}")
        elif version != SCHEMA:
            raise ValueError("unsupported CRO store schema")
        if setting(db, "knowledge_schema") is None:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if setting(db, "knowledge_schema") is None:
                    migrate(db)
        if setting(db, "knowledge_schema") != 1:
            raise ValueError("unsupported CRO knowledge schema")
        with db:
            ensure_lifecycle(db)
        yield db
    finally:
        db.close()


def insert(db, identity, at, session, project, turn, kind, data):
    day = at.date().isoformat()
    result = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?)",
                        (identity, day, at.isoformat(), session, project, turn, kind, encode(data)))
    if result.rowcount:
        db.execute("INSERT OR IGNORE INTO dirty_days VALUES (?)", (day,))
        passive_lifecycle(db, identity, project, session, turn, kind, data, day)
    return result.rowcount


def insert_response(db, identity, at, session, project, turn, data):
    added = insert(db, identity, at, session, project, turn, "response", data)
    if added:
        return added
    stored = db.execute("SELECT day, turn, data FROM events WHERE identity=?", (identity,)).fetchone()
    old = json.loads(stored["data"])
    merged = merge_response(old, data)
    turn = stored["turn"] or turn
    if merged != old or turn != stored["turn"]:
        db.execute("UPDATE events SET data=?, turn=? WHERE identity=?", (encode(merged), turn, identity))
        db.execute("INSERT OR IGNORE INTO dirty_days VALUES (?)", (stored["day"],))
    return 0


def cro_identity(key, session, call):
    if isinstance(session, str) and isinstance(call, str) and 0 < len(call) <= 256:
        return pseudonym(key, "cro-call", session + "\0" + call)
    return None


def insert_cro(db, identity, at, session, project, data):
    count = insert(db, identity, at, session, project, None, "cro", data)
    if count:
        return count
    old = db.execute("SELECT day, data FROM events WHERE identity=?", (identity,)).fetchone()
    existing = json.loads(old["data"])
    incoming = data.get("evidence")
    evidence = existing.get("evidence")
    if incoming == "direct" and evidence != "rollout_cli":
        # One shell tool call can explicitly execute CRO more than once.
        return insert(db, uuid4().hex, at, session, project, None, "cro", data)
    if {incoming, evidence} != {"direct", "rollout_cli"}:
        return 0
    direct, shell = (data, existing) if incoming == "direct" else (existing, data)
    merged = direct | {"shell_duration_ms": shell.get("shell_duration_ms")}
    for field in ("collector_version", "diagnostic", "output_cap", "advisory_mode"):
        if merged.get(field) is None and shell.get(field) is not None:
            merged[field] = shell[field]
    if merged != existing:
        db.execute("UPDATE events SET data=? WHERE identity=?", (encode(merged), identity))
        db.execute("INSERT OR IGNORE INTO dirty_days VALUES (?)", (old["day"],))
    return 0


def setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, encode(value)))


def health(home, component, error):
    """Describe failure type without paths, inputs or tracebacks."""
    try:
        private_directory(home)
        atomic_write(home / f"{component}-health.json", encode({
            "at": datetime.now(ZONE).isoformat(), "failure": type(error).__name__,
        }).encode())
    except OSError:
        pass
