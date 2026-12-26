"""Scoped CRO-009 hook. Observe covered operations without changing tool permissions."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import sqlite3
import sys
import time
from contextlib import closing, contextmanager

from cro_lifecycle_health import inspect as inspect_collector
from cro_lifecycle_recovery import recover
from cro_manifest import INDEX, NativeRequired, bound_index, private_dir, private_file
from cro_version import VERSION
from cro_platform import open_regular, private_regular


MAX_INPUT = 128 * 1024
MAX_EVENTS = 4096
RETENTION_SECONDS = 7 * 86400
ACTIVATION_MESSAGES = {
    "activated": "CRO-FIRST is activated.",
    "unavailable": "CRO-FIRST is unavailable.",
    "failed": "CRO-FIRST activation failed.",
}
# The handler knows the supported event interface. Only the client knows hook trust provenance.
METHOD = "codex_lifecycle_hook"
START_EVENTS = ("SessionStart", "SubagentStart")
SCOPED_STAGES = ("startup", "resume")
GLOBAL_STAGES = ("startup", "resume", "fork", "clear")


def identifier(payload, field):
    value = payload.get(field)
    if not isinstance(value, str) or not 0 < len(value) <= 128:
        raise ValueError("unknown event binding")
    return value


def operation(payload, config):
    if payload.get("tool_name") != "Bash":
        return None
    arguments = payload.get("tool_input")
    command = arguments.get("command") if isinstance(arguments, dict) else None
    if not isinstance(command, str) or len(command) > 4096:
        return None
    if not command.startswith(("jq ", "/usr/bin/jq ", config["query_prefix"] + " ")):
        return None
    words = shlex.split(command)
    if (len(words) == 7 and words[:1] in (["jq"], ["/usr/bin/jq"]) and
            words[1:4] == ["-c", "--arg", "id"] and
            words[-2:] == ["select(.id == $id)", config["filename"]]):
        return "native_lookup_observed"
    prefix = config["query_words"]
    if words[:len(prefix)] == prefix and len(words) > len(prefix):
        return "cro_lookup_invocation_observed"
    return None


@contextmanager
def journal(state):
    path = state / "runtime-v1.sqlite3"
    fd = open_regular(path, os.O_CREAT | os.O_RDWR)
    try:
        private_regular(path, fd)
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path, timeout=0.2)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def record(state, event, binding):
    now = int(time.time())
    with journal(state) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS receipts (binding BLOB UNIQUE, event TEXT, at INTEGER)")
        db.execute("DELETE FROM receipts WHERE at < ?", (now - RETENTION_SECONDS,))
        if db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] >= MAX_EVENTS:
            return False
        result = db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, ?)", (binding, event, now))
        return result.rowcount == 1



def token(config, kind, value):
    digest = hashlib.blake2b(key=bytes.fromhex(config["salt"]), digest_size=16)
    digest.update(json.dumps([kind, value]).encode())
    return digest.hexdigest()


def plan_session(state, config):
    if not config["cue"]:
        return "unavailable", "planning_disabled"
    try:
        with bound_index(state, Path(config["workspace"]), config["filename"]) as (_, _, db, __):
            db.execute("SELECT offset,size FROM entries LIMIT 1").fetchone()
    except (NativeRequired, FileNotFoundError):
        return "unavailable", "missing_or_stale_index"
    except (OSError, ValueError, sqlite3.Error):
        return "failed", "invalid_or_unreadable_index"
    return "activated", "native_first_manifest_plan"



def global_plan(config):
    try:
        state = Path(config["observe_state"])
        collector, reason = inspect_collector(state)
        tried = None
        if collector is None and "recovery_codex_home" in config:
            collector, reason, tried = recover(state, Path(config["recovery_codex_home"]), reason)
    except (OSError, ValueError, KeyError, TypeError):
        return "failed", "invalid_collector_health"
    if collector is None:
        return "unavailable", {"reason": reason, "refresh": tried}
    return "activated", {"strategy": "native_first_bounded_retrieval", **collector, "refresh": tried}


def activation_receipt(state, session, actor, stage, outcome, decision):
    """Commit the plan before emitting its status. Return whether to surface it and deliver a new plan."""
    now = int(time.time())
    if isinstance(decision, dict):
        decision = json.dumps(decision, separators=(",", ":"))
    with journal(state) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS activations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, actor TEXT NOT NULL,
            stage TEXT NOT NULL, version TEXT NOT NULL, at INTEGER NOT NULL,
            outcome TEXT NOT NULL, method TEXT NOT NULL, decision TEXT NOT NULL,
            plan_issued INTEGER NOT NULL)""")
        db.execute("""CREATE INDEX IF NOT EXISTS activation_lookup
                      ON activations(session, actor, version, id)""")
        db.execute("DELETE FROM activations WHERE at < ?", (now - RETENTION_SECONDS,))
        scope = (session, actor, VERSION)
        previous = db.execute("""SELECT stage,outcome FROM activations
                              WHERE session=? AND actor=? AND version=? ORDER BY id DESC LIMIT 1""", scope).fetchone()
        if previous == (stage, outcome):
            return False, False
        if stage == "startup" and previous is not None and previous[1] == "activated":
            return False, False
        if db.execute("SELECT COUNT(*) FROM activations").fetchone()[0] >= MAX_EVENTS:
            raise sqlite3.OperationalError("activation receipt limit reached")
        issued = outcome == "activated" and db.execute(
            "SELECT 1 FROM activations WHERE session=? AND actor=? AND version=? AND plan_issued=1", scope
        ).fetchone() is None
        db.execute("""INSERT INTO activations(session,actor,stage,version,at,outcome,method,decision,plan_issued)
                      VALUES (?,?,?,?,?,?,?,?,?)""",
                   (session, actor, stage, VERSION, now, outcome, METHOD, decision, int(issued)))
        return True, issued


def status_message(outcome):
    return {"systemMessage": ACTIVATION_MESSAGES[outcome]}


def guidance(config, event):
    if config.get("profile") == "global":
        plan = ("CRO resource plan: use efficient native tools for simple reads and complete evidence. "
                "For large or repeated inspection, use bounded retrieval when it preserves required evidence. "
                "Use CRO when it improves that workflow. Keep critical constraints and review depth.")
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": plan}}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext":
        "For repeated ID lookups in the enrolled evidence manifest, use " + config["query_prefix"] +
        " ID [ID ...]. For a single lookup, use native jq. If the index is unavailable or full evidence "
        "is needed, use the native workflow."}}


def activate(payload, state, config):
    event = payload["hook_event_name"]
    session = token(config, "session", identifier(payload, "session_id"))
    stage = payload.get("source") if event == "SessionStart" else "subagent"
    global_profile = config.get("profile") == "global"
    root_stages = GLOBAL_STAGES if global_profile else SCOPED_STAGES
    if stage not in (*root_stages, "subagent"):
        return {}
    is_subagent = event == "SubagentStart"
    actor = token(config, "agent", identifier(payload, "agent_id")) if is_subagent else "supervisor"
    outcome, decision = global_plan(config) if global_profile else plan_session(state, config)
    try:
        emit, issued = activation_receipt(state, session, actor, stage, outcome, decision)
    except (OSError, sqlite3.Error):
        # The Codex hook completion carries the failure even when the local journal is unavailable.
        return {} if is_subagent else status_message("failed")
    output = status_message(outcome) if emit and not is_subagent else {}
    return output | guidance(config, event) if issued else output


def handle(payload, state, config):
    if not isinstance(payload, dict):
        return {}
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return {}
    if config.get("profile") != "global" and cwd != config["workspace"]:
        return {}
    event = payload.get("hook_event_name")
    if config.get("activation_signals") is True and event in START_EVENTS:
        return activate(payload, state, config)
    if event == "SessionStart":
        identifier(payload, "session_id")
        source = payload.get("source")
        if source == "resume":
            record(state, "resume_observed", None)
            return {}
        if source != "startup":
            return {}
        binding = (event, identifier(payload, "session_id"))
        kind = "startup_observed"
    elif event == "PostToolUse":
        kind = operation(payload, config)
        if kind is None:
            return {}
        binding = tuple(identifier(payload, field) for field in ("session_id", "turn_id", "tool_use_id"))
    else:
        return {}
    digest = hashlib.blake2b(json.dumps(binding).encode(), key=bytes.fromhex(config["salt"]), digest_size=16)
    fresh = record(state, kind, digest.digest())
    if kind == "startup_observed" and fresh and config["cue"] and (state / INDEX).is_file():
        return guidance(config, event)
    return {}


def main():
    result = {}
    failure_status = {}
    try:
        args = sys.argv[1:]
        global_profile = len(args) == 3 and args[2] == "--global"
        scoped = len(args) == 4 and args[2] == "--signal-scope"
        if not (len(args) == 2 or scoped or global_profile):
            return
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return
        payload = json.loads(raw)
        if (isinstance(payload, dict) and (global_profile or scoped and payload.get("cwd") == args[3])
                and payload.get("hook_event_name") == "SessionStart"
                and payload.get("source") in (GLOBAL_STAGES if global_profile else SCOPED_STAGES)):
            identifier(payload, "session_id")
            failure_status = status_message("failed")
        state = private_dir(Path(args[0]))
        config_path = private_file(state / "runtime.json")
        with config_path.open("rb") as settings:
            config = settings.read(8193)
        if len(config) > 8192 or hashlib.sha256(config).hexdigest() != args[1]:
            result = failure_status
            return
        result = handle(payload, state, json.loads(config))
    except FileNotFoundError:
        result = status_message("unavailable") if failure_status else {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error):
        result = failure_status
    finally:
        print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
