"""Private local session receipts and scoped learning through supported Codex hooks."""

from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
from time import time

from .store import BASIS, SHA, encode, identifier, now, scope_key

VERSION = "0.3.3"
START_EVENTS = {"SessionStart", "SubagentStart"}
START_SOURCES = ("startup", "resume", "fork", "clear")
MESSAGES = {
    "evaluated": "CEE-LAST is activated.",
    "unavailable": "CEE-LAST is unavailable.",
    "failed": "CEE-LAST activation failed.",
}
MAX_AGE = 180
RETENTION = 7 * 86400
CLASSIFICATIONS = ("globally_reusable", "project_scoped", "account_scoped", "organization_scoped",
                   "session_scoped", "restricted", "unattributed_quarantine")
SQL = (
    """CREATE TABLE IF NOT EXISTS sessions (
       session TEXT, actor TEXT, stage TEXT, observed INTEGER, state TEXT, version TEXT,
       PRIMARY KEY(session,actor,stage)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS turns (
       session TEXT, turn TEXT, project TEXT, task TEXT, opened INTEGER, state TEXT,
       delivery TEXT, lesson TEXT, revision INTEGER, eligible INTEGER, closed INTEGER,
       outcome TEXT, application TEXT, version TEXT NOT NULL, PRIMARY KEY(session,turn)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS issued (
       session TEXT, lesson TEXT, revision INTEGER, at INTEGER,
       PRIMARY KEY(session,lesson,revision)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS review_queue (
       id TEXT PRIMARY KEY, project TEXT, task TEXT, verified_digest TEXT, lesson TEXT, revision INTEGER,
       first_seen INTEGER, last_seen INTEGER, occurrences INTEGER) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS runtime_sessions_age ON sessions(observed)",
    "CREATE INDEX IF NOT EXISTS runtime_turn_age ON turns(opened)",
    "CREATE INDEX IF NOT EXISTS runtime_issued_age ON issued(at)",
)


def private_directory(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("requires existing owner-only directory")
    return path.resolve(strict=True)


def private_file(path, limit=None):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        entry = os.fstat(source.fileno())
        if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid()
                or entry.st_mode & 0o077 or entry.st_nlink != 1):
            raise PermissionError("requires an owner-only regular file")
        if limit is not None:
            raw = source.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("private file exceeds size limit")
            return raw


def namespace(value, key, field):
    if not identifier(value):
        raise ValueError("missing reliable event binding")
    return hmac.new(bytes.fromhex(key), f"{field}\0{value}".encode(), "sha256").hexdigest()


def prompt_digest(prompt):
    return sha256(prompt.strip().encode()).hexdigest()


def sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def config_read(raw):
    config = json.loads(raw)
    if set(config) != {"schema", "registry", "key", "projects"} or config["schema"] != 1 or not sha(config["key"]):
        raise ValueError("unsupported runtime configuration")
    if not isinstance(config["registry"], str) or not Path(config["registry"]).is_absolute():
        raise ValueError("expected absolute registry directory")
    if not isinstance(config["projects"], dict) or len(config["projects"]) > 32:
        raise ValueError("too many local project grants")
    for path, project in config["projects"].items():
        if not Path(path).is_absolute() or not identifier(project["project"]) or len(project["tasks"]) > 32:
            raise ValueError("invalid project grant")
        scope_key(project["scope"])
        task_ids = set()
        for selector, route in project["tasks"].items():
            if (not sha(selector) or not all(identifier(route[key]) for key in ("id", "family", "environment"))
                    or route["basis"] not in BASIS - {"unverified", "historical"}
                    or not isinstance(route["facts"], list) or len(route["facts"]) > 16
                    or not all(identifier(fact) for fact in route["facts"])):
                raise ValueError("invalid deterministic task selector")
            if route["id"] in task_ids:
                raise ValueError("task identity must be unique within a project")
            task_ids.add(route["id"])
            if set(route) - {"id", "family", "environment", "basis", "facts", "lesson", "proof"}:
                raise ValueError("unknown runtime task field")
            lesson = route.get("lesson")
            if lesson is not None:
                scope_key(lesson["scope"])
                if (not identifier(lesson["id"]) or not identifier(lesson["project"])
                        or type(lesson["revision"]) is not int or lesson["revision"] < 1
                        or lesson["sharing"] not in ("authorized_project", "authorized_cross_project")
                        or lesson["classification"] not in CLASSIFICATIONS
                        or not isinstance(lesson["text"], str) or not 0 < len(lesson["text"].encode()) <= 512):
                    raise ValueError("invalid authorized lesson revision")
            proof = route.get("proof")
            if proof is not None:
                name = proof["file"]
                failure_digest = proof.get("failure_sha256")
                if (not identifier(name) or not sha(proof["sha256"])
                        or failure_digest is not None and (not sha(failure_digest) or failure_digest == proof["sha256"])):
                    raise ValueError("invalid bounded artifact proof")
    return config


@contextmanager
def journal(state, *, create=False):
    database = state / "runtime.sqlite"
    if create:
        descriptor = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
    private_file(database)
    with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=.05)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        if create:
            for statement in SQL:
                db.execute(statement)
        yield db


@contextmanager
def engine(config):
    state = private_directory(config["registry"])
    database = state / "registry.sqlite"
    private_file(database)
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        controls = dict(db.execute("SELECT name,value FROM controls WHERE name IN ('last_tick','paused')"))
        receipt = json.loads(controls.get("last_tick", "null"))
        if not receipt or json.loads(controls.get("paused", "false")):
            yield None
            return
        age = time() - datetime.fromisoformat(receipt["at"]).timestamp()
        if (receipt.get("collector_version") != VERSION or receipt.get("status") != "ok"
                or not 0 <= age <= MAX_AGE):
            yield None
            return
        yield db


def health(config):
    try:
        with engine(config) as db:
            return "ready" if db is not None else "unavailable"
    except FileNotFoundError:
        return "unavailable"
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return "failed"


def admitted(db, project):
    if db is None or not isinstance(project, dict):
        return False
    from .selective import opted_out
    from .targets import scope_mode

    key = scope_key(project["scope"])
    if scope_mode(db,key,project['project']) == 'off':
        return False
    clock = now()
    authorized = db.execute("""SELECT 1 FROM plugin_projects scope
        JOIN plugin_grants grant_row ON grant_row.scope=scope.scope AND grant_row.project=scope.project
        JOIN producers p ON p.id=grant_row.actor AND p.scope=scope.scope
        LEFT JOIN producer_validity v ON v.actor=p.id
        WHERE scope.scope=? AND scope.project=? AND p.role='owner' AND p.active=1
        AND grant_row.active=1 AND grant_row.expires>? AND (v.expires IS NULL OR v.expires>?) LIMIT 1""",
        (key, project["project"], clock, clock)).fetchone()
    return bool(authorized) and not opted_out(db, project["scope"])


def retrieve(db, project, task):
    source = task.get("lesson")
    if (source is None or source["classification"] not in ("globally_reusable", "project_scoped")
            or not admitted(db, project) or not admitted(db, source)):
        return None
    same = (source["scope"], source["project"]) == (project["scope"], project["project"])
    if (same != (source["sharing"] == "authorized_project")
            or not same and source["classification"] != "globally_reusable"):
        return None
    from .learning import select_guidance

    found = select_guidance(db, source["scope"], task_family=task["family"], environment=task["environment"],
                            facts=task["facts"], basis=task["basis"], limit=50)
    for entry in found["guidance"]:
        if (entry["lesson"], entry["revision"]) != (source["id"], source["revision"]):
            continue
        if not same and (entry["state"] != "approved"
                         or entry.get("scope_level") not in ("CROSS_PACKAGE", "GLOBAL_OWNER_POLICY")):
            return None
        return entry | {"guidance": source["text"]}
    return None


def artifact(root, proof):
    """Check one declared basename without following links or retaining contents."""
    if not proof:
        return "not_required"
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(proof["file"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unverified"
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as source:
        stat_before = os.fstat(source.fileno())
        if not stat.S_ISREG(stat_before.st_mode) or stat_before.st_nlink != 1 or stat_before.st_uid != os.getuid():
            return "unverified"
        data = source.read(8193)
        stat_after = os.fstat(source.fileno())
        if (len(data) > 8192 or stat_before.st_mtime_ns != stat_after.st_mtime_ns
                or stat_before.st_ctime_ns != stat_after.st_ctime_ns):
            return "unverified"
        identity = sha256(data).hexdigest()
        if identity == proof["sha256"]:
            return "verified"
        return "verified_failure" if identity == proof.get("failure_sha256") else "unverified"


def startup(db, config, payload, session, project):
    event = payload["hook_event_name"]
    if event == "SessionStart":
        stage, actor = payload.get("source"), "supervisor"
        if stage not in START_SOURCES:
            return {}
    else:
        stage, actor = "subagent", namespace(payload.get("agent_id"), config["key"], "agent")
    try:
        with engine(config) as source:
            if source is None:
                state = "unavailable"
            elif project is None:
                state = "ready"
            else:
                state = "authorized_scope" if admitted(source, project) else "unattributed"
    except FileNotFoundError:
        state = "unavailable"
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        state = "failed"
    db.execute("""INSERT INTO sessions VALUES (?,?,?,?,?,?) ON CONFLICT(session,actor,stage)
                   DO UPDATE SET observed=excluded.observed,state=excluded.state""",
               (session, actor, stage, int(time()), state, VERSION))
    return {}


def on_submit(db, config, project, route, root, session, turn):
    from .targets import scope_mode
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM turns WHERE session=? AND turn=?", (session, turn)).fetchone():
        return {}
    try:
        with engine(config) as source:
            if source is not None and scope_mode(source,scope_key(project['scope']),project['project']) == 'off':
                return {}
            entry = retrieve(source, project, route)
    except FileNotFoundError:
        entry = None
    eligible = artifact(root, route.get("proof")) == "absent"
    lesson = entry["lesson"] if entry else None
    revision = entry["revision"] if entry else None
    issued = False
    if entry:
        issued = db.execute("INSERT OR IGNORE INTO issued VALUES (?,?,?,?)",
                            (session, lesson, revision, int(time()))).rowcount == 1
    delivery = sha256(encode([session, turn, lesson, revision]).encode()).hexdigest() if issued else None
    db.execute("""INSERT INTO turns VALUES (?,?,?,?,?,'open',?,?,?,?,NULL,NULL,NULL,?)""",
               (session, turn, project["project"], route["id"], int(time()), delivery, lesson, revision,
                int(eligible), VERSION))
    if issued:
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                       "additionalContext": entry["guidance"]}}
    return {}


def finalization(db, config, project, root, session, turn, *, interrupted):
    from .targets import scope_mode
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("""SELECT project,task,state,delivery,lesson,revision,eligible FROM turns
                        WHERE session=? AND turn=?""", (session, turn)).fetchone()
    if not row or row[2] != "open" or project is None or project["project"] != row[0]:
        return {}
    if interrupted:
        db.execute("UPDATE turns SET state='closed',closed=?,outcome='interrupted' WHERE session=? AND turn=?",
                   (int(time()), session, turn))
        return {}
    route = next((item for item in project["tasks"].values() if item["id"] == row[1]), None)
    if route is None:
        return {}
    proof = route.get("proof")
    disposition, application, outcome = "unavailable", "unknown", None
    try:
        with engine(config) as source:
            if source is not None and scope_mode(source,scope_key(project['scope']),project['project']) == 'off':
                return {}
            if admitted(source, project):
                disposition = "evaluated"
                observed = artifact(root, proof) if row[6] else "unverified"
                verified = observed == "verified"
                current = retrieve(source, project, route) if verified and row[3] else None
                applied = bool(current and (current["lesson"], current["revision"]) == (row[4], row[5]))
                outcome = "completion_unverified" if proof else "no_learning_needed"
                application = "behavior_verified_after_delivery" if applied else "unknown"
                if observed in ("verified", "verified_failure"):
                    outcome = "review_candidate" if verified else "review_candidate_verified_failure"
                    digest = proof["sha256" if verified else "failure_sha256"]
                    candidate = sha256(encode([row[0], row[1], digest, row[4], row[5]]).encode()).hexdigest()
                    at = int(time())
                    db.execute("""INSERT INTO review_queue VALUES (?,?,?,?,?,?,?,?,1)
                               ON CONFLICT(id) DO UPDATE SET occurrences=occurrences+1,last_seen=excluded.last_seen""",
                               (candidate, row[0], row[1], digest, row[4], row[5], at, at))
    except FileNotFoundError:
        pass
    db.execute("""UPDATE turns SET state='closed',closed=?,outcome=?,application=?
                  WHERE session=? AND turn=?""", (int(time()), outcome or disposition, application, session, turn))
    return {"systemMessage": MESSAGES[disposition]}


def handle(state, config, payload, cwd):
    if not isinstance(payload, dict) or payload.get("cwd") != str(cwd):
        return {}
    event = payload.get("hook_event_name")
    project = config["projects"].get(str(cwd))
    from .semantic import foreground
    if event == 'SessionStart' and payload.get('source') in ('resume','fork','clear'):
        foreground(config,payload,cwd)
    if event == 'Stop' and not (project and project['tasks']):
        from .discovery import finalize
        return foreground(config,payload,cwd) or finalize(config,cwd,payload)
    if event == "UserPromptSubmit":
        prompt = payload.get("prompt")
        if project is None or not isinstance(prompt, str) or len(prompt) > 8192:
            return foreground(config,payload,cwd)
        route = project["tasks"].get(prompt_digest(prompt))
        if route is None:
            return foreground(config,payload,cwd)
    elif event in ("Stop", "Interrupt"):
        if project is None or (event == "Stop" and payload.get("stop_hook_active") is not False):
            return {}
    elif event not in START_EVENTS:
        return {}
    session = namespace(payload.get("session_id"), config["key"], "session")
    with journal(state) as db:
        if event in START_EVENTS:
            startup(db, config, payload, session, project)
            older = int(time()) - RETENTION
            for table, field in (("sessions", "observed"), ("turns", "opened"), ("issued", "at")):
                db.execute(f"DELETE FROM {table} WHERE {field}<?", (older,))
            return {}
        turn = namespace(payload.get("turn_id"), config["key"], "turn")
        if event == "UserPromptSubmit":
            return on_submit(db, config, project, route, cwd, session, turn)
        return finalization(db, config, project, cwd, session, turn, interrupted=event == "Interrupt")
