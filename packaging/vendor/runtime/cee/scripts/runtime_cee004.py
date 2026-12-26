"""Configure and invoke the opt-in CEE hook adapter for a local Codex home."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cee import runtime
from cee.store import encode

SETTINGS = "runtime.json"
LIMIT = 128 * 1024


def optional(path, limit=LIMIT):
    try:
        return runtime.private_file(path, limit)
    except FileNotFoundError:
        return None


@contextmanager
def lock(home):
    import fcntl

    fd = os.open(home / ".cee004-hooks.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("invalid registration lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def prepare(state, config_path):
    from cee.service import atomic

    raw = runtime.private_file(config_path, LIMIT)
    config = json.loads(raw)
    if "key" in config:
        raise ValueError("runtime key is generated locally")
    config["key"] = os.urandom(32).hex()
    runtime.config_read(encode(config))
    if runtime.health(config) != "ready":
        raise ValueError("requires a healthy compatible CEE collector")
    if optional(state / SETTINGS) is not None:
        raise FileExistsError("runtime state is already configured")
    with runtime.journal(state, create=True):
        atomic(state / SETTINGS, encode(config).encode())


def definitions(state):
    import shlex

    raw = runtime.private_file(state / SETTINGS, LIMIT)
    runtime.config_read(raw)
    command = shlex.join([sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()),
                          "--state", str(state), "hook", sha256(raw).hexdigest()])
    base = {"hooks": [{"type": "command", "command": command, "timeout": 1}]}
    return {"SessionStart": [base | {"matcher": "^(" + "|".join(runtime.START_SOURCES) + ")$"}],
            **{event: [base] for event in ("SubagentStart", "UserPromptSubmit", "Stop", "Interrupt")}}


def json_object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate configuration field")
    return result


def registration(state, home, *, rollback=False):
    from cee.service import atomic

    target = home / "hooks.json"
    saved = home / ".cee004-registration.json"
    with lock(home):
        previous = optional(saved)
        installed = optional(target)
        if rollback:
            data = json.loads(previous or b"{}")
            if data.get("state") != str(state):
                raise ValueError("no matching CEE registration")
            original = data["before"]
            original = original.encode() if original is not None else None
            if installed == data["after"].encode():
                if original is None:
                    target.unlink()
                else:
                    atomic(target, original)
            elif installed != original:
                raise ValueError("hooks changed after registration; preserve the other edits")
            saved.unlink()
            return
        if previous is not None:
            raise ValueError("existing CEE registration must be reconciled first")
        document = json.loads(installed or b"{}", object_pairs_hook=json_object)
        hooks = document.setdefault("hooks", {})
        for event, entries in definitions(state).items():
            current = hooks.setdefault(event, [])
            if any(item in current for item in entries):
                raise ValueError("CEE hook already present")
            current.extend(entries)
        after = encode(document)
        data = encode({"state": str(state), "before": installed.decode() if installed is not None else None,
                       "after": after}).encode()
        if len(data) > LIMIT:
            raise ValueError("hook rollback record exceeds the configuration limit")
        atomic(saved, data)
        if optional(target) != installed:
            saved.unlink()
            raise ValueError("hooks changed during registration")
        atomic(target, after.encode())


def hook(state, checksum):
    response = {}
    finalizing = False
    try:
        raw = sys.stdin.buffer.read(128 * 1024 + 1)
        if len(raw) > 128 * 1024:
            return {}
        payload = json.loads(raw)
        cwd = Path.cwd().resolve()
        raw_config = runtime.private_file(state / SETTINGS, LIMIT)
        if sha256(raw_config).hexdigest() != checksum:
            return {}
        config = runtime.config_read(raw_config)
        finalizing = (isinstance(payload, dict) and payload.get("hook_event_name") == "Stop"
                      and payload.get("cwd") == str(cwd) and str(cwd) in config["projects"]
                      and payload.get("stop_hook_active") is False)
        response = runtime.handle(state, config, payload, cwd)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, sqlite3.Error):
        if finalizing:
            return {"systemMessage": runtime.MESSAGES["failed"]}
    return response


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--state" and sys.argv[3] == "hook":
        state = Path(sys.argv[2])
        try:
            state = runtime.private_directory(state)
        except (OSError, ValueError):
            print("{}")
            return
        print(encode(hook(state, sys.argv[4])))
        return

    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("configuration", type=Path)
    for action in ("register", "rollback"):
        commands.add_parser(action).add_argument("--codex-home", type=Path, required=True)
    commands.add_parser("hook-config")
    commands.add_parser("status")
    commands.add_parser("hook").add_argument("checksum")
    args = parser.parse_args()
    try:
        state = runtime.private_directory(args.state)
        if args.command == "hook":
            print(encode(hook(state, args.checksum)))
        elif args.command == "prepare":
            prepare(state, args.configuration)
        elif args.command == "hook-config":
            print(encode({"hooks": definitions(state)}))
        elif args.command == "status":
            config = runtime.config_read(runtime.private_file(state / SETTINGS, LIMIT))
            with runtime.journal(state) as db:
                sessions = db.execute("SELECT stage,state,COUNT(*) FROM sessions GROUP BY 1,2").fetchall()
                evaluated = db.execute("SELECT outcome,application,COUNT(*) FROM turns GROUP BY 1,2").fetchall()
                queued = db.execute("SELECT COUNT(*) FROM review_queue").fetchone()[0]
            print(encode({"collector": runtime.health(config), "participation": sessions,
                          "outcomes": evaluated, "pending_review": queued, "account_attribution": "unknown"}))
        else:
            registration(state, runtime.private_directory(args.codex_home), rollback=args.command == "rollback")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
        parser.exit(1, f"CEE configuration operation failed: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
