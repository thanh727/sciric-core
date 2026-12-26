"""Minimal Codex lifecycle hooks and idempotent local reconciliation."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4

from cro_platform import open_regular, private_directory, private_regular

EVENTS = ("SessionStart", "SessionEnd", "Stop", "Interrupt", "PreCompact", "PostCompact")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)
INPUT_LIMIT = 64 * 1024


def hook_configuration(python, handler, state, supported):
    """Generate a local config for caller review and normal Codex hook trust."""
    args = [str(Path(path).resolve(strict=True)) for path in (python, handler, state)]
    command = shlex.join(args)
    return {"hooks": {
        event: [{"hooks": [{"type": "command", "command": command, "timeout": 2}]}]
        for event in EVENTS if event[0].lower() + event[1:] in supported
    }}



def register_isolated(home, configuration):
    """Write a standalone hook registration without replacing an existing source."""
    home = Path(home).resolve(strict=True)
    path = home / "hooks.json"
    encoded = (json.dumps(configuration, sort_keys=True) + "\n").encode()
    with NamedTemporaryFile(dir=home, prefix=".cro-hooks-") as staged:
        staged.write(encoded)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)
    return hashlib.sha256(encoded).hexdigest()


def unregister_isolated(home, expected_sha256):
    """Remove an unchanged isolated registration using its installation digest."""
    path = Path(home).resolve(strict=True) / "hooks.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("managed lifecycle registration unavailable")
    with path.open("rb") as stream:
        current = stream.read(INPUT_LIMIT + 1)
    if len(current) > INPUT_LIMIT or hashlib.sha256(current).hexdigest() != expected_sha256:
        raise ValueError("lifecycle registration changed since installation")
    path.unlink()

def project_hook(payload):
    if not isinstance(payload, dict) or payload.get("hook_event_name") not in EVENTS:
        raise ValueError("unsupported lifecycle event")
    event = payload["hook_event_name"]
    session, turn = payload.get("session_id"), payload.get("turn_id")
    for value in (session, turn):
        if value is not None and (not isinstance(value, str) or not IDENTIFIER.fullmatch(value)):
            raise ValueError("invalid lifecycle identity")
    if session is None:
        raise ValueError("missing session identity")
    source = payload.get("source") if event == "SessionStart" else payload.get("trigger")
    known = ("startup", "resume", "clear", "compact", "fork") if event == "SessionStart" else ("manual", "auto")
    return {"event": event, "session": session, "turn": turn, "source": source if source in known else None}


def record_hook(directory, payload, *, occurrence=None):
    record = project_hook(payload)
    if occurrence is not None:
        if not isinstance(occurrence, str) or not IDENTIFIER.fullmatch(occurrence):
            raise ValueError("invalid lifecycle occurrence identity")
        record |= {"occurrence": occurrence, "provenance": "codex_hook"}
    return _record(directory, record)


def reconcile_notification(directory, notification, *, occurrence):
    """Project an authorized App Server notification from an existing source."""
    if not isinstance(occurrence, str) or not IDENTIFIER.fullmatch(occurrence):
        raise ValueError("invalid passive occurrence identity")
    if not isinstance(notification, dict) or not isinstance(notification.get("params"), dict):
        raise ValueError("invalid passive notification")
    params = notification["params"]
    method = notification.get("method")
    if method == "thread/started":
        thread = params.get("thread")
        if not isinstance(thread, dict):
            raise ValueError("missing thread metadata")
        payload = {"hook_event_name": "SessionStart", "session_id": thread.get("id"), "source": "startup"}
        fork = thread.get("forkedFromId")
        if fork is not None and (not isinstance(fork, str) or not IDENTIFIER.fullmatch(fork)):
            raise ValueError("invalid fork parent identity")
    elif method == "thread/closed":
        payload = {"hook_event_name": "SessionEnd", "session_id": params.get("threadId")}
        fork = None
    else:
        raise ValueError("unsupported passive notification")
    record = project_hook(payload)
    if fork is not None:
        record["source"] = "fork"
    return _record(directory, record | {"occurrence": occurrence, "provenance": "app_server"})


def _record(directory, record, *, timeout=0.1):
    directory = Path(directory).absolute()
    filename = directory / "lifecycle.sqlite"
    try:
        private_directory(directory)
        if directory.resolve() != directory:
            raise PermissionError("noncanonical lifecycle directory")
        descriptor = open_regular(filename, os.O_CREAT | os.O_RDWR)
        try:
            private_regular(filename, descriptor)
        finally:
            os.close(descriptor)
    except PermissionError as exc:
        raise ValueError("unsafe lifecycle state") from exc
    encoded = json.dumps(record, sort_keys=True, separators=(",", ":"))
    identity = hashlib.sha256(encoded.encode()).hexdigest()
    with closing(sqlite3.connect(filename, timeout=timeout)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS lifecycle_events (
            digest TEXT PRIMARY KEY, event TEXT NOT NULL, record TEXT NOT NULL,
            recorded_at TEXT DEFAULT CURRENT_TIMESTAMP
        )""")
        change = db.execute("INSERT OR IGNORE INTO lifecycle_events(digest,event,record) VALUES (?,?,?)",
                            (identity, record["event"], encoded))
    return change.rowcount == 1


def record_enrolled_hook(directory, payload, *, occurrence):
    """Project only enrolled Observe hooks into the shared pseudonym namespace."""
    from cro_observe_store import pseudonym, secret

    directory = Path(directory).absolute()
    if (directory.name != "orchestration-production" or directory.resolve() != directory
            or not (directory.parent / "key").is_file()):
        raise ValueError("hook state is not enrolled with Observe")
    if not isinstance(occurrence, str) or not IDENTIFIER.fullmatch(occurrence):
        raise ValueError("invalid hook occurrence")
    record = project_hook(payload)
    workspace = payload.get("cwd")
    if not isinstance(workspace, str) or not Path(workspace).is_absolute() or len(workspace) > 8192:
        raise ValueError("missing absolute hook workspace")
    key = secret(directory.parent)
    return _record(directory, record | {
        "session": pseudonym(key, "session", record["session"]),
        "turn": pseudonym(key, "turn", record["turn"]),
        "workspace": pseudonym(key, "project", workspace),
        "occurrence": pseudonym(key, "lifecycle", occurrence),
        "provenance": "codex_hook_enrolled",
    }, timeout=0.65)


def main():
    """Emit no context. Storage failures surface through native hook health."""
    if len(sys.argv) != 2:
        return 0
    try:
        raw = sys.stdin.buffer.read(INPUT_LIMIT + 1)
        if len(raw) <= INPUT_LIMIT:
            record_enrolled_hook(sys.argv[1], json.loads(raw), occurrence=uuid4().hex)
    except ValueError:
        return 0
    except (OSError, sqlite3.Error):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
