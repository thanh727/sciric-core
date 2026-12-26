"""Bounded health evidence for the existing local Observe collector."""

from hashlib import sha256
import json
import os
import time

from cro_manifest import private_dir
from cro_platform import open_regular, private_regular
from cro_version import VERSION


RECEIPT = "collector-health-v1.json"
MAX_AGE_SECONDS = 180
RECOVERABLE = frozenset({
    "receipt_missing", "receipt_stale", "clock_discontinuity", "prior_attempt",
    "data_rejected", "source_io_error", "collector_error", "collector_degraded",
})


def read_local(path, limit=8192):
    fd = open_regular(path)
    with os.fdopen(fd, "rb") as source:
        private_regular(path, source.fileno())
        raw = source.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("lifecycle state exceeds read bound")
        return raw


def deployment(state):
    manifest = json.loads(read_local(state / "deployment.json"))
    attempt = manifest.get("attempt") if isinstance(manifest, dict) else None
    version, phase = manifest["version"], manifest["phase"]
    if version == VERSION and (not isinstance(attempt, str) or not 0 < len(attempt) <= 128):
        raise ValueError("missing collector deployment binding")
    return version, phase, attempt


def inspect(state, *, now=None):
    """Return health evidence or a bounded diagnostic for one deployment."""
    try:
        state = private_dir(state)
        read_local(state / "enabled", 128)
    except FileNotFoundError:
        return None, "collector_disabled"
    try:
        version, phase, attempt = deployment(state)
    except FileNotFoundError:
        return None, "deployment_missing"
    if version != VERSION:
        return None, "deployment_incompatible"
    if phase != "active":
        return None, "deployment_inactive"
    try:
        raw = read_local(state / RECEIPT)
    except FileNotFoundError:
        return None, "receipt_missing"
    record = json.loads(raw)
    if (not isinstance(record, dict) or record.get("schema") != 1
            or record.get("version") != VERSION or type(record.get("completed_at")) is not int
            or type(record.get("healthy")) is not bool):
        raise ValueError("invalid Observe health receipt")
    if record.get("attempt") != attempt:
        return None, "prior_attempt"
    age = (time.time() if now is None else now) - record["completed_at"]
    if age < 0:
        return None, "clock_discontinuity"
    if age > MAX_AGE_SECONDS:
        return None, "receipt_stale"
    if not record["healthy"]:
        reason = record.get("reason")
        return None, reason if reason in ("data_rejected", "source_io_error", "collector_error") else "collector_degraded"
    if record.get("reason") not in (None, "clean_scan"):
        raise ValueError("inconsistent Observe health receipt")
    return {"collector_version": version, "collector_completed_at": record["completed_at"],
            "collector_receipt_sha256": sha256(raw).hexdigest()}, "clean_scan"


def check(state, *, now=None):
    """Compatibility view for callers which only consume positive evidence."""
    return inspect(state, now=now)[0]


def publish(state, attempt, completed_at, metrics, write):
    """Publish only for the deployment the locked collector started with."""
    version, phase, current = deployment(state)
    if version != VERSION or phase not in ("pending", "active") or current != attempt:
        return
    if metrics["status"] != "ok":
        reason = "collector_error"
    elif metrics["file_failures"]:
        reason = "source_io_error"
    elif metrics["rejected_lines"]:
        reason = "data_rejected"
    else:
        reason = "clean_scan"
    record = {"schema": 1, "version": VERSION, "attempt": attempt, "completed_at": int(completed_at),
              "healthy": reason == "clean_scan", "reason": reason}
    write(state / RECEIPT, json.dumps(record, separators=(",", ":")).encode())
