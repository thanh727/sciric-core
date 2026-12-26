"""Telemetry fields from SEB-EB RC8 receipts and legacy CLI receipts."""

import hashlib
import re

SHA256 = re.compile(r"[0-9a-fA-F]{64}\Z")
EMPTY_STREAM_SHA256 = hashlib.sha256(b"").hexdigest()
HASH_FIELDS = (
    "event_stream_sha256", "thread_sha256", "event_sha256", "output_sha256",
    "prompt_sha256", "packet_sha256", "seed_sha256", "source_sha256", "brief_sha256",
)
TOKEN_FIELDS = {
    "input_tokens": "input_tokens",
    "cached_input_tokens": "cached_input_tokens",
    "output_tokens": "output_tokens",
    "reasoning_tokens": "reasoning_output_tokens",
}
MAX_COUNTER = 2**53 - 1


def worker_exit(value, *, optional=False):
    if optional and (value is None or value == "UNAVAILABLE"):
        return None
    if type(value) is not int or not -255 <= value <= 255:
        raise ValueError("invalid worker exit code")
    return value


def _counter(value):
    if value is None or value == "UNAVAILABLE":
        return None
    if type(value) is not int or not 0 <= value <= MAX_COUNTER:
        raise ValueError("invalid receipt token counter")
    return value


def _digest(value):
    if value is None or value == "UNAVAILABLE":
        return None
    if not isinstance(value, str) or not SHA256.fullmatch(value):
        raise ValueError("invalid receipt SHA-256")
    return value.lower()


def _hashes(obj):
    hashes = {}
    for field in HASH_FIELDS:
        value = _digest(obj.get(field))
        if value is not None:
            hashes[field] = value
    inputs = obj.get("input_sha256")
    if inputs is not None and inputs != "UNAVAILABLE":
        if not isinstance(inputs, dict) or len(inputs) > 32:
            raise ValueError("invalid receipt input hash map")
        if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name) for name in inputs):
            raise ValueError("invalid receipt input hash label")
        hashes["input_sha256"] = {name: _digest(value) for name, value in inputs.items()}
    return hashes


def _structured_usage(obj):
    values = obj.get("reported_tokens")
    if values is None or values == "UNAVAILABLE":
        return None
    if not isinstance(values, dict) or values.keys() - TOKEN_FIELDS.keys():
        raise ValueError("invalid SEB reported_tokens fields")
    usage = {dest: _counter(values.get(src)) for src, dest in TOKEN_FIELDS.items()}
    if all(value is None for value in usage.values()):
        return None
    inp = usage["input_tokens"]
    cached = usage["cached_input_tokens"]
    out = usage["output_tokens"]
    reasoning = usage["reasoning_output_tokens"]
    for part, whole in ((cached, inp), (reasoning, out)):
        if part is not None and whole is not None and part > whole:
            raise ValueError("receipt token subset exceeds its parent counter")
    return dict(usage, turns=None,
                total_tokens=inp + out if inp is not None and out is not None else None,
                uncached_input_tokens=inp - cached if inp is not None and cached is not None else None)


def parse_receipt(obj, kind):
    if not isinstance(obj, dict):
        raise ValueError("expected a receipt object")
    exit_code = worker_exit(obj.get("exit_code"), optional=True)
    hashes = _hashes(obj)
    status = obj.get("status")
    if kind == "seb-receipt":
        if status not in ("ACCEPTED", "FAILED", "RESERVED"):
            raise ValueError("invalid SEB receipt status")
        flags = [obj.get(key) for key in ("capture_timed_out", "capture_limit")]
        if any(type(flag) is not bool and flag not in (None, "UNAVAILABLE") for flag in flags):
            raise ValueError("invalid SEB capture flag")
        usage = _structured_usage(obj)
        if usage is not None and not hashes.keys() & {"event_stream_sha256", "thread_sha256"}:
            raise ValueError("measured SEB receipt needs a stream or thread hash")
        if usage is not None and hashes.get("event_stream_sha256") == EMPTY_STREAM_SHA256:
            raise ValueError("empty capture contradicts receipt token counters")
        return dict(exit_code=exit_code, receipt_status=status, hashes=hashes,
                    execution_complete=status == "ACCEPTED" and exit_code == 0 and not any(flag is True for flag in flags),
                    capture_timed_out=flags[0], capture_limit=flags[1],
                    usage=usage, legacy_aggregate_tokens=None)

    if ("exit_code" not in obj or status not in (None, "COMPLETED", "FAILED", "RESERVED")
            or obj.keys() & {"reported_tokens", "event_stream_sha256", "thread_sha256"}):
        raise ValueError("invalid legacy CLI receipt")
    return dict(exit_code=exit_code, receipt_status=status, hashes=hashes,
                execution_complete=exit_code == 0 and status in (None, "COMPLETED"),
                usage=None, legacy_aggregate_tokens=_counter(obj.get("tokens_used_reported")))
