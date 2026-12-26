"""Bounded stdio JSON-RPC for a single, privately launched Codex App Server."""

from collections import deque
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
from time import monotonic

from cro_release_profile import installed_restricted
from cro_version import VERSION

MAX_FRAME = 1024 * 1024
MAX_PENDING = 64
DEFAULT_TURN_BYTES = 32 * 1024


class WorkerCancelled(Exception):
    """The foreground caller cancelled an outstanding RPC."""


class AppTransport:
    """A one-worker transport. It never opens or resumes an existing thread."""

    turn_input_bytes = DEFAULT_TURN_BYTES

    def __init__(self, executable, workspace, *, deadline, activated_worker=False, cancelled=lambda: False):
        binary = Path(executable)
        if not binary.is_absolute():
            raise ValueError("App Server executable must be an absolute trusted path")
        self.workspace = Path(workspace).resolve(strict=True)
        if not self.workspace.is_dir():
            raise ValueError("expected an existing workspace")
        self.activated_worker = self._worker_enabled(activated_worker)
        self.cancelled = cancelled
        self.events = deque()
        self.buffer = bytearray()
        self.next_id = 0
        self.thread = None
        self.turn = None
        self.closed = False
        self.process = subprocess.Popen(
            self._command(binary), cwd=self.workspace,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            start_new_session=True, env=self._environment(),
        )
        try:
            for stream in (self.process.stdin, self.process.stdout):
                os.set_blocking(stream.fileno(), False)
            self.metadata = self._request("initialize", self._initialize(), deadline)
            self._send({"method": "initialized"}, deadline)
        except BaseException:
            self.close()
            raise

    def _worker_enabled(self, requested):
        return requested is True and not installed_restricted()

    def _initialize(self):
        return {"clientInfo": {"name": "cro-app-worker", "version": VERSION}}

    def _command(self, binary):
        return [str(binary), "app-server", "--listen", "stdio://"]

    def _environment(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _wait(self, stream, mode, deadline, *, check_cancel=True):
        with selectors.DefaultSelector() as selector:
            selector.register(stream, mode)
            while True:
                if check_cancel and self.cancelled():
                    raise WorkerCancelled()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError("App Server deadline expired")
                if selector.select(min(remaining, 0.05)):
                    return

    def _send(self, message, deadline, *, check_cancel=True):
        frame = json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        if len(frame) > MAX_FRAME:
            raise ValueError("App Server request exceeds frame limit")
        stream = self.process.stdin
        remaining = memoryview(frame)
        while remaining:
            self._wait(stream, selectors.EVENT_WRITE, deadline, check_cancel=check_cancel)
            remaining = remaining[os.write(stream.fileno(), remaining[:8192]):]

    def _read(self, deadline, *, check_cancel=True):
        stream = self.process.stdout
        while True:
            end = self.buffer.find(b"\n")
            if end >= 0:
                if end >= MAX_FRAME:
                    raise ValueError("App Server response exceeds frame limit")
                data = bytes(self.buffer[:end])
                del self.buffer[:end + 1]
                message = json.loads(data)
                if not isinstance(message, dict):
                    raise ValueError("App Server returned a non-object")
                return message
            if len(self.buffer) >= MAX_FRAME:
                raise ValueError("App Server response exceeds frame limit")
            self._wait(stream, selectors.EVENT_READ, deadline, check_cancel=check_cancel)
            chunk = os.read(stream.fileno(), 8192)
            if not chunk:
                raise OSError("App Server pipe closed")
            self.buffer.extend(chunk)

    def _request(self, method, params, deadline, *, check_cancel=True):
        self.next_id += 1
        identifier = self.next_id
        self._send({"id": identifier, "method": method, "params": params}, deadline, check_cancel=check_cancel)
        while True:
            message = self._read(deadline, check_cancel=check_cancel)
            if "method" not in message and type(message.get("id")) is int and message["id"] == identifier:
                result = message.get("result")
                if "error" in message or not isinstance(result, dict):
                    raise ValueError("App Server rejected the request")
                return result
            if "id" in message and "method" in message:
                # Never approve a server request or answer it with workspace data.
                self._send({"id": message["id"], "error": {"code": -32601, "message": "Unavailable"}},
                           deadline, check_cancel=check_cancel)
            elif "method" in message:
                if len(self.events) >= MAX_PENDING:
                    raise ValueError("App Server notification buffer exhausted")
                self.events.append(message)

    def request(self, method, params, deadline):
        if not self.activated_worker:
            raise ValueError("worker route is inactive")
        if method == "thread/start":
            if (self.thread is not None or params.get("cwd") != str(self.workspace)
                    or params.get("ephemeral") is not True or params.get("sandbox") != "read-only"
                    or params.get("approvalPolicy") != "never"
                    or set(params) != {"cwd", "ephemeral", "sandbox", "approvalPolicy", "model", "config"}
                    or not isinstance(params["config"], dict)
                    or set(params["config"]) != {"model_reasoning_effort"}):
                raise ValueError("thread request violates the worker boundary")
            result = self._request(method, params | {"modelProvider": "openai"}, deadline)
            if result.get("modelProvider") != "openai":
                raise ValueError("App Server did not confirm the native provider")
            thread = result["thread"]["id"]
            if not isinstance(thread, str) or not thread:
                raise ValueError("App Server did not bind an owned thread")
            self.thread = thread
            return result
        if self.thread is None or params.get("threadId") != self.thread:
            raise ValueError("App Server thread is outside this transport")
        if method == "turn/start" and self.turn is None and set(params) == {"threadId", "input", "model", "effort"}:
            inputs = params["input"]
            if (not isinstance(inputs, list) or len(inputs) != 1 or not isinstance(inputs[0], dict)
                    or set(inputs[0]) != {"type", "text", "text_elements"} or inputs[0]["type"] != "text"
                    or not isinstance(inputs[0]["text"], str) or not 0 < len(inputs[0]["text"].encode()) <= self.turn_input_bytes
                    or inputs[0]["text_elements"] != []):
                raise ValueError("owned worker permits a single bounded text input")
            result = self._request(method, params, deadline)
            turn = result["turn"]["id"]
            if not isinstance(turn, str) or not turn:
                raise ValueError("App Server did not bind an owned turn")
            self.turn = turn
            return result
        if method == "turn/interrupt" and self.turn is not None and params == {"threadId": self.thread, "turnId": self.turn}:
            return self._request(method, params, deadline, check_cancel=False)
        raise ValueError("App Server method is outside the worker boundary")

    def receive(self, deadline):
        if self.events:
            return self.events.popleft()
        message = self._read(deadline)
        if "id" in message and "method" in message:
            self._send({"id": message["id"], "error": {"code": -32601, "message": "Unavailable"}}, deadline)
        return message

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.process.poll() is None:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    self.process.kill()
            self.process.wait(timeout=4)
        finally:
            self.process.stdin.close()
            self.process.stdout.close()
