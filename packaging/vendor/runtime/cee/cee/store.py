"""Additive schema for enrolled producers, learning and deployment journals."""

from datetime import datetime, timezone
import hashlib
import json
import re

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z", re.ASCII)
SHA = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
KINDS = frozenset(("success_pattern","failure_pattern","root_cause","new_method","reviewer_blind_spot",
                   "owner_preference","experiment","limitation","reusable_knowledge","owner_policy"))
BASIS = frozenset(("synthetic","historical","controlled","observed","unverified"))
SCOPE = ("workspace","package","skill","version","source_digest")
TABLES = (
    "CREATE TABLE IF NOT EXISTS producer_validity (actor TEXT PRIMARY KEY,expires TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS producers (
        id TEXT PRIMARY KEY, role TEXT NOT NULL, scope TEXT NOT NULL, bases TEXT NOT NULL, key_hash TEXT NOT NULL,
        active INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS enrollments (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, path TEXT NOT NULL, scope TEXT NOT NULL,
        options TEXT NOT NULL, checkpoint TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS evidence (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, identity TEXT UNIQUE NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL,
        basis TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS evidence_scope ON evidence(scope,seq)",
    "CREATE INDEX IF NOT EXISTS evidence_time ON evidence(at)",
    "CREATE TABLE IF NOT EXISTS learning_cursor (name TEXT PRIMARY KEY, seq INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS receipts_v2 (
        identity TEXT PRIMARY KEY, payload_digest TEXT NOT NULL, status TEXT NOT NULL, seq INTEGER)""",
    """CREATE TABLE IF NOT EXISTS lessons (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, topic TEXT NOT NULL, kind TEXT NOT NULL, basis TEXT NOT NULL,
        proposal TEXT NOT NULL, origin TEXT NOT NULL, state TEXT NOT NULL, revision INTEGER NOT NULL, updated TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS lessons_scope ON lessons(scope,topic,state)",
    """CREATE TABLE IF NOT EXISTS lesson_history (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, event TEXT NOT NULL, actor TEXT NOT NULL,
        at TEXT NOT NULL, evidence TEXT NOT NULL, UNIQUE(id,event,evidence))""",
    """CREATE TABLE IF NOT EXISTS lesson_sources (
        lesson TEXT, evidence TEXT, PRIMARY KEY(lesson,evidence)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS capability_history (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, state TEXT NOT NULL,
        actor TEXT NOT NULL, payload TEXT NOT NULL, at TEXT NOT NULL, evidence TEXT NOT NULL, UNIQUE(id,evidence))""",
    """CREATE TABLE IF NOT EXISTS capabilities (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, state TEXT NOT NULL, proposal TEXT NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS controls (name TEXT PRIMARY KEY,value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS upgrades (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, transaction_id TEXT NOT NULL,
        package TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL)""",
)


def ensure(db):
    from .selective import DDL
    from .revision import DDL as REVISION_DDL

    from .review import DDL as REVIEW_DDL

    from .improvement import DDL as IMPROVEMENT_DDL

    from .plugin_events import DDL as PLUGIN_DDL

    from .patches import DDL as PATCH_DDL
    from .targets import DDL as TARGET_DDL
    from .topics import DDL as TOPIC_DDL
    from .evolution import DDL as EVOLUTION_DDL
    from .topic_history import DDL as HISTORY_DDL
    from .orchestration import DDL as ORCHESTRATION_DDL
    from .native_release import DDL as RELEASE_DDL
    from .component import DDL as COMPONENT_DDL
    from .discovery import DDL as DISCOVERY_DDL
    from .semantic import DDL as SEMANTIC_DDL
    from .builder import DDL as BUILDER_DDL

    for statement in (*TABLES,*DDL,*REVISION_DDL,*REVIEW_DDL,*IMPROVEMENT_DDL,*PLUGIN_DDL,*PATCH_DDL,
                      *TARGET_DDL,*TOPIC_DDL,*EVOLUTION_DDL,*HISTORY_DDL,*ORCHESTRATION_DDL,*RELEASE_DDL,
                      *COMPONENT_DDL,*DISCOVERY_DDL,*SEMANTIC_DDL,*BUILDER_DDL):
        db.execute(statement)


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False,ensure_ascii=True)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def identifier(value):
    return isinstance(value,str) and ID.fullmatch(value) is not None


def scope_key(scope):
    if not isinstance(scope,dict) or set(scope)!=set(SCOPE):
        raise ValueError("exact five-part evidence scope required")
    if any(not identifier(scope[k]) for k in SCOPE[:-1]) or not isinstance(scope["source_digest"],str) or not SHA.fullmatch(scope["source_digest"]):
        raise ValueError("invalid scoped identity or digest")
    return encode(scope)


def utc(value):
    if not isinstance(value,str) or len(value)>40:
        raise ValueError("timestamp with explicit offset required")
    stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("timestamp with explicit offset required")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")
