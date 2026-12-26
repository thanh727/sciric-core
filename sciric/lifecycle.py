"""Manage Codex hook registrations and coalesce local collector ticks."""
import fcntl
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import time

from .contracts import digest
from .registry import ROOT, load_json
from .state import put_json

START = ("SessionStart", "SubagentStart")
CEE_EVENTS = (*START, "UserPromptSubmit", "Stop", "Interrupt")
COMPONENTS = ("cro", "cee")
STANDALONE_COLLECTORS = {"cro": "org.local.cro-observe", "cee": "org.local.cee-observe"}
HOOK_LIMIT = 128 * 1024


def read_hooks(path):
    if path.is_symlink():
        raise ValueError("native hooks configuration must be a regular file")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_uid != os.getuid():
        raise ValueError("native hooks configuration must be owned by this account")
    with path.open("rb") as stream:
        raw = stream.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("native hooks configuration is not a bounded regular file")
    return raw


def document(raw):
    result = json.loads(raw) if raw is not None else {}
    if not isinstance(result, dict) or not isinstance(result.get("hooks", {}), dict):
        raise ValueError("invalid Codex hooks configuration")
    if any(not isinstance(entries, list) for entries in result.get("hooks", {}).values()):
        raise ValueError("invalid Codex hook event entries")
    return result


def hook_command(root, home):
    return shlex.join(["/usr/bin/env", f"SCIRIC_STATE={root}", f"CODEX_HOME={home}",
                       sys.executable, "-I", "-B", str(root / "bin/sciric"),
                       "runtime", "lifecycle", "hook"])


def external_components(hooks, codex_home):
    agents = Path.home() / "Library/LaunchAgents"
    external = {name for name, label in STANDALONE_COLLECTORS.items()
                if codex_home == (Path.home() / ".codex").resolve() and (agents / f"{label}.plist").is_file()}
    settings = json.dumps(hooks)
    if "cro_runtime_hook.py" in settings or "cro-009-registration" in settings:
        external.add("cro")
    if "runtime_cee004.py" in settings or "cee004-registration" in settings:
        external.add("cee")
    return external


def prepare(root, release, components):
    scope = root / "lifecycle"
    scope.mkdir(mode=0o700, exist_ok=True)
    if "cro" in components:
        observe = root / "cro-observe"
        observe.mkdir(mode=0o700, exist_ok=True)
        config = scope / "cro.json"
        if not config.exists():
            put_json(config, {"profile": "global", "activation_signals": True,
                              "recovery_codex_home": str(scope / "cro-sources"),
                              "observe_state": str(observe), "salt": secrets.token_hex(32)})
        if not (observe / "deployment.json").exists():
            put_json(observe / "deployment.json",
                     {"version": "0.2.5", "phase": "active", "attempt": secrets.token_hex(16)})
        enabled = observe / "enabled"
        if not enabled.exists():
            fd = os.open(enabled, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        hooks = scope / "cro"
        hooks.mkdir(mode=0o700, exist_ok=True)
        (scope / "cro-sources").mkdir(mode=0o700, exist_ok=True)
        # The upstream CRO handler validates the exact configuration in its own state.
        target = hooks / "runtime.json"
        if not target.exists():
            put_json(target, load_json(config))
    if "cee" in components:
        hooks = scope / "cee"
        hooks.mkdir(mode=0o700, exist_ok=True)
        state = root / "cee"
        state.mkdir(mode=0o700, exist_ok=True)
        config = hooks / "runtime.json"
        if not config.exists():
            # Prepare using the pinned runtime's schema and private key handling.
            source = hooks / "scope.json"
            if not source.exists():
                put_json(source, {"schema": 1, "registry": str(state), "projects": {}})
            subprocess.run(cee_tick(release, state), capture_output=True, check=True, timeout=10)
            journal = hooks / "runtime.sqlite"
            # A failed preparation may have created an empty journal. Never
            # discard a prior prepared journal or production knowledge registry.
            if journal.is_file() and journal.stat().st_size == 0:
                journal.unlink()
            subprocess.run([*cee_hook(release, hooks), "prepare", str(source)],
                           capture_output=True, check=True, timeout=5)


def reconcile(root, home, release):
    path = home / "hooks.json"
    before = read_hooks(path)
    observed = document(before)
    scope = root / "lifecycle"
    saved = scope / "registration.json"
    old = load_json(saved) if saved.is_file() else {}
    command = hook_command(root, home)
    managed = {name for name in [command, old.get("command"), *old.get("superseded", [])] if name}
    for event, entries in tuple(observed.get("hooks", {}).items()):
        # This installation writes one command per entry. Preserve foreign entries,
        # even if the user later added another hook to an existing entry.
        filtered = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                filtered.append(entry)
                continue
            original = entry["hooks"]
            retained = [hook for hook in original if not isinstance(hook, dict)
                        or hook.get("type") != "command" or hook.get("command") not in managed]
            if retained or not original:
                filtered.append(entry | {"hooks": retained})
        if filtered:
            observed["hooks"][event] = filtered
        elif entries:
            del observed["hooks"][event]
    external = external_components(observed, home)
    bundled = release is not None and (release / "sciric/lifecycle.py").is_file()
    components = sorted(set(COMPONENTS) - external) if bundled else []
    if components:
        prepare(root, release, components)
        events = CEE_EVENTS if "cee" in components else START
        registered = observed.setdefault("hooks", {})
        for event in events:
            registered.setdefault(event, []).append({
                "hooks":[{"type":"command", "command":command, "timeout":15}],
            })
    if not components and not old:
        return {"managed": [], "preserved": sorted(external)}
    if read_hooks(path) != before:
        raise ValueError("Codex hooks changed during SciRIC registration")
    if components:
        registration = {
            "command": command, "components": components, "home": str(home),
            "created_hooks_file": old.get("created_hooks_file", before is None),
            "created_hooks_key": old.get("created_hooks_key", "hooks" not in document(before)),
        }
        # A recovered transition can clean both commands if Python moved.
        put_json(saved, registration | {"superseded": sorted(managed - {command})})
    if not observed.get("hooks") and old.get("created_hooks_key"):
        observed.pop("hooks", None)
    if not observed and old.get("created_hooks_file"):
        path.unlink(missing_ok=True)
    elif (observed or before is not None) and observed != document(before):
        put_json(path, observed)
    if components:
        put_json(saved, registration)
    else:
        saved.unlink(missing_ok=True)
    return {"managed": components, "preserved": sorted(external)}


def cee_tick(release, state):
    return [sys.executable, "-I", "-B", "-c",
            "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('cee',run_name='__main__')",
            str(release / "runtime/cee"), "--state", str(state), "tick"]


def cee_hook(release, state):
    handler = release / "runtime/cee/scripts/runtime_cee004.py"
    return [sys.executable, "-I", "-S", "-B", str(handler), "--state", str(state)]


def runtime_command(root, component):
    if component == "cro":
        path = ROOT / "runtime/cro-observe/tools/cro_observe.py"
        # The automatic tick consumes local runtime counters without sweeping
        # the host's raw sessions or archives.
        sources = root / "lifecycle/cro-sources"
        return [sys.executable, "-E", "-s", "-B", str(path), "--state", str(root / "cro-observe"),
                "--codex-home", str(sources), "tick", "--backfill", "0"]
    return cee_tick(ROOT, root / "cee")


def collect(root, components):
    folder = root / "lifecycle"
    stamp = folder / "collector.json"
    with (folder / "collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status":"busy"}
        previous = load_json(stamp) if stamp.is_file() else {}
        if (previous.get("release") == ROOT.name and previous.get("components") == components
                and 0 <= time.time() - previous.get("at", 0) < 60):
            return previous
        report = {}
        for component in components:
            try:
                tick = subprocess.run(runtime_command(root, component), cwd=root,
                                      capture_output=True, check=True, timeout=5)
                decoded = json.loads(tick.stdout)
                report[component] = {k: decoded[k] for k in (
                    "status", "collector_version", "files_read", "sources") if k in decoded}
            except (OSError, subprocess.SubprocessError, ValueError):
                report[component] = {"status":"unavailable"}
        result = {"at":int(time.time()), "release":ROOT.name, "components":components, "collectors":report}
        put_json(stamp, result)
        return result


def deliver(root, components, raw, event):
    result = {}
    for component in components:
        if component == "cro":
            if event not in START:
                continue
            state = root / "lifecycle/cro"
            handler = ROOT / "runtime/cro-observe/tools/cro_runtime_hook.py"
            args = [sys.executable, "-E", "-s", "-B", str(handler), str(state),
                    digest(state / "runtime.json"), "--global"]
        else:
            state = root / "lifecycle/cee"
            args = [*cee_hook(ROOT, state), "hook", digest(state / "runtime.json")]
        try:
            owned = subprocess.run(args, input=raw, capture_output=True, check=True, timeout=3)
            output = json.loads(owned.stdout)
            if not isinstance(output, dict):
                continue
            if component == "cee" and output.get("hookSpecificOutput"):
                context = output["hookSpecificOutput"].get("additionalContext")
                if isinstance(context, str):
                    output["hookSpecificOutput"]["additionalContext"] = context.replace(
                        "~/.local/share/cee/bin/cee", shlex.join([str(root / "bin/sciric"), "runtime", "cee"]))
            result.update(output)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return result


def dispatch(root, arguments):
    if arguments not in (["hook"], ["collect"], ["status"]):
        raise ValueError("use lifecycle hook, collect, or status")
    saved = root / "lifecycle/registration.json"
    if not saved.is_file():
        return {} if arguments == ["hook"] else {"status":"unmanaged"}
    record = load_json(saved)
    preferences = root / "settings.json"
    disabled = load_json(preferences).get("disabled", []) if preferences.is_file() else []
    components = [component for component in record["components"] if component not in disabled]
    if arguments == ["status"]:
        stamp = root / "lifecycle/collector.json"
        return {"managed":components, "last_tick":load_json(stamp) if stamp.is_file() else None}
    if arguments == ["collect"]:
        return collect(root, components)
    raw = sys.stdin.buffer.read(HOOK_LIMIT + 1)
    if len(raw) > HOOK_LIMIT:
        return {}
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    event = payload.get("hook_event_name") if isinstance(payload, dict) else None
    if event not in CEE_EVENTS or payload.get("cwd") != str(Path.cwd().resolve()):
        return {}
    if event in ("SessionStart", "UserPromptSubmit"):
        collect(root, components)
    return deliver(root, components, raw, event)
