"""Bounded recovery for installations whose native hooks explicitly enroll a collector."""

import os
from pathlib import Path
import subprocess
import sys
import time
from threading import Thread

from cro_lifecycle_health import RECOVERABLE, inspect, read_local
from cro_observe_store import atomic_write
from cro_platform import exclusive_lock, private_directory

COOLDOWN_SECONDS = 5
WAIT_SECONDS = 1.5
POLL_SECONDS = 0.05


def start_refresh(state, codex_home):
    private_directory(codex_home)
    with exclusive_lock(state / "collector-refresh.lock"):
        evidence, reason = inspect(state)
        if evidence or reason not in RECOVERABLE:
            return "not_needed", None
        marker = state / "collector-refresh-at"
        try:
            age = time.time() - float(read_local(marker, 64))
        except FileNotFoundError:
            age = None
        if age is not None and 0 <= age < COOLDOWN_SECONDS:
            return "coalesced", None
        script = Path(__file__).resolve().with_name("cro_observe.py")
        # The command and argv derive from the enrolled installation. Hook input does
        # not select the interpreter, source tree, arguments or collector state.
        env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
               if key in os.environ}
        env["CRO_QUIET"] = "1"
        atomic_write(marker, str(time.time()).encode("ascii"))
        process = subprocess.Popen(
            [sys.executable, "-E", "-s", "-B", str(script), "--state", str(state),
             "--codex-home", str(codex_home), "tick"],
            cwd=state, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=os.name == "posix",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return "started", process


def recover(state, codex_home, reason):
    if reason not in RECOVERABLE:
        return None, reason, None
    deadline = time.monotonic() + WAIT_SECONDS
    try:
        refresh, process = start_refresh(state, codex_home)
    except BlockingIOError:
        refresh, process = "coalesced", None
    except OSError:
        return None, reason, "launch_failed"
    while True:
        evidence, reason = inspect(state)
        if evidence or reason not in RECOVERABLE or time.monotonic() >= deadline:
            if process is not None and process.poll() is None:
                Thread(target=process.wait, daemon=True).start()
            return evidence, reason, refresh
        if process is not None and process.poll() not in (None, 0):
            return evidence, reason, "collector_failed"
        time.sleep(POLL_SECONDS)
