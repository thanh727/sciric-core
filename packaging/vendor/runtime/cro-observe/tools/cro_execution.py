"""Bounded foreground CLI execution; authority is supplied by the caller."""

import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
from time import monotonic

from cro_routing import EFFORTS
from cro_release_profile import installed_restricted

MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", re.ASCII)
OUTPUT_LIMIT = 512 * 1024
INPUT_LIMIT = 32 * 1024


def validate_settings(model, reasoning):
    if not isinstance(model, str) or not MODEL.fullmatch(model) or reasoning not in EFFORTS:
        raise ValueError("unsupported worker settings")


def cli_request(binary, *, model, reasoning):
    validate_settings(model, reasoning)
    if not Path(binary).is_absolute():
        raise ValueError("runtime binary must be selected by absolute path")
    return [os.fspath(binary), "--ask-for-approval", "never", "exec", "--sandbox", "read-only",
            "--ephemeral", "--json", "--model", model, "-c",
            'model_provider="openai"', "-c", "model_reasoning_effort=" + json.dumps(reasoning), "-"]


def cli_result(data):
    """Project the JSON event stream without retaining command or reasoning traces."""
    usage, answer, completed = None, None, False
    for line in data.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError) as error:
            raise ValueError("invalid CLI event stream") from error
        if not isinstance(event, dict):
            raise ValueError("invalid CLI event")
        match event.get("type"):
            case "turn.completed":
                completed = True
                observed = event.get("usage")
                if isinstance(observed, dict):
                    usage = {key: count for key, count in observed.items()
                             if key in ("input_tokens", "cached_input_tokens", "output_tokens")
                             and type(count) is int and count >= 0}
            case "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    answer = item.get("text") if isinstance(item.get("text"), str) else None
    return {"usage": usage, "answer": answer, "completed": completed}


def run_cli(binary, *, workspace, prompt, model, reasoning, timeout, authorize, cancelled):
    """Run one bounded prompt under affirmative, out-of-band authorization."""
    if installed_restricted():
        return {"status": "BLOCKED", "reason": "observe_advisory_release"}
    command = cli_request(binary, model=model, reasoning=reasoning)
    cwd = Path(workspace).resolve(strict=True)
    if not cwd.is_dir() or not isinstance(prompt, str):
        raise ValueError("expected workspace and prompt")
    payload = prompt.encode()
    if not 0 < len(payload) <= INPUT_LIMIT or type(timeout) not in (int, float) or not 0 < timeout <= 3600:
        raise ValueError("invalid worker input or timeout")
    requested = {"model": model, "reasoning": reasoning}
    receipt = {"adapter": "codex_cli", "requested": requested, "effective": None,
               "quality": None, "answer": None, "usage": None}
    if authorize(cwd, requested, payload) is not True:
        return receipt | {"status": "BLOCKED"}
    if cancelled():
        return receipt | {"status": "CANCELLED"}
    try:
        process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return receipt | {"status": "UNAVAILABLE"}
    started = monotonic()
    data = bytearray()
    offset = 0
    state = "RECOVERY_REQUIRED"
    try:
        with selectors.DefaultSelector() as selector:
            for stream, mask in ((process.stdin, selectors.EVENT_WRITE), (process.stdout, selectors.EVENT_READ)):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, mask)
            while selector.get_map() or process.poll() is None:
                if cancelled():
                    state = "CANCELLED"
                    break
                remaining = timeout - (monotonic() - started)
                if remaining <= 0:
                    state = "TIMEOUT"
                    break
                for key, mask in selector.select(min(remaining, 0.05)):
                    if mask == selectors.EVENT_WRITE:
                        try:
                            offset += os.write(key.fd, payload[offset:offset + 4096])
                        except BrokenPipeError:
                            offset = len(payload)
                        if offset == len(payload):
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                    else:
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        data.extend(chunk)
                if len(data) > OUTPUT_LIMIT:
                    break
            else:
                if process.returncode == 0:
                    try:
                        result = cli_result(bytes(data))
                    except ValueError:
                        result = None
                    if result and result["completed"]:
                        receipt.update(answer=result["answer"], usage=result["usage"])
                        state = "COMPLETED"
    finally:
        if process.poll() is None or state != "COMPLETED":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        process.stdin.close()
        process.stdout.close()
    return receipt | {"status": state, "duration_ms": round((monotonic() - started) * 1000, 3)}
