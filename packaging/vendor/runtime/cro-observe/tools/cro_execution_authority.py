"""Exact-scope authorization issued by the foreground governing mechanism."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from cro_checkpoint import _inside_digest
from cro_execution import MODEL, validate_settings
from cro_retrieval import SHA

OPERATIONS = {
    "local_verify_artifacts": "local_read",
    "in_place": "foreground",
    "codex_cli": "codex_worker",
    "codex_app_server": "codex_worker",
    "native_agent": "foreground",
    "native_imagegen": "foreground",
    "native_compaction": "native_compaction",
}
OWNER_MANUSCRIPT = "owner_authorized_manuscript"
FIELDS = {"schema", "workspace", "task", "execution", "adapter", "resource", "operation",
          "sensitivity", "input", "prompt_sha256", "settings", "budget_seconds"}


def intent_digest(intent):
    if not isinstance(intent, dict) or intent.get("schema") != "cro.execution.intent.v1":
        raise ValueError("invalid execution intent")
    adapter = intent.get("adapter")
    scope_digest = None
    if adapter == "native_compaction":
        scope_digest = "checkpoint_sha256"
    elif adapter in ("local_verify_artifacts", "in_place", "native_agent", "native_imagegen"):
        scope_digest = "handoff_sha256"
    if set(intent) != (FIELDS | {scope_digest} if scope_digest else FIELDS):
        raise ValueError("invalid execution intent fields")
    if scope_digest and (not isinstance(intent[scope_digest], str) or not SHA.fullmatch(intent[scope_digest])):
        raise ValueError("invalid scope digest")
    for field in ("task", "execution", "resource"):
        if not isinstance(intent[field], str) or not MODEL.fullmatch(intent[field]):
            raise ValueError("invalid execution scope identifier")
    return hashlib.sha256(json.dumps(intent, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def authorized(intent, *, workspace, governing_lookup, available, now, prompt=None):
    """Check trusted authority plus artifact integrity before a side effect.

    Lookup and availability are supplied by the host, never read from the task
    document. The grant is valid for one exact intent and explicitly binds
    whether the native Codex path may send the authorized prompt.
    """
    digest = intent_digest(intent)
    root = Path(workspace).resolve(strict=True)
    adapter = intent["adapter"]
    if (not isinstance(adapter, str) or adapter not in OPERATIONS
            or intent["operation"] != OPERATIONS[adapter] or str(root) != intent["workspace"]
            or intent["sensitivity"] not in ("public", "operational", "private", OWNER_MANUSCRIPT)
            or type(intent["budget_seconds"]) is not int or not 0 < intent["budget_seconds"] <= 3600):
        return False
    grant = governing_lookup(digest)
    if (not isinstance(grant, dict) or grant.get("intent_sha256") != digest
            or grant.get("revoked") is not False or not isinstance(now, datetime) or now.tzinfo is None):
        return False
    try:
        expires = datetime.fromisoformat(grant["expires_at"])
        if expires.tzinfo is None or expires <= now.astimezone(timezone.utc):
            return False
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    settings = intent["settings"]
    remote = adapter in ("codex_cli", "codex_app_server", "native_agent", "native_imagegen")
    if adapter in ("codex_cli", "codex_app_server") and settings is None:
        return False
    if settings is not None:
        if not isinstance(settings, dict) or set(settings) != {"model", "reasoning"}:
            return False
        try:
            validate_settings(settings["model"], settings["reasoning"])
        except ValueError:
            return False
    if available(adapter, intent["resource"], settings) is not True:
        return False
    if remote and (grant.get("allow_codex_transfer") is not True or intent["sensitivity"] == "private"):
        return False
    # The manuscript authorization applies only to the isolated App Server
    # transport. Legacy subprocess and native-agent permissions are unchanged.
    if intent["sensitivity"] == OWNER_MANUSCRIPT and (
            adapter != "codex_app_server"
            or grant.get("source_authority") != "seb_private_session"
            or not isinstance(grant.get("session_sha256"), str)
            or not SHA.fullmatch(grant["session_sha256"])):
        return False
    if adapter in ("codex_cli", "codex_app_server") and intent["sensitivity"] not in ("public", OWNER_MANUSCRIPT):
        return False
    if not remote and intent["prompt_sha256"] is not None:
        return False
    if prompt is not None:
        if not isinstance(prompt, str) or hashlib.sha256(prompt.encode()).hexdigest() != intent["prompt_sha256"]:
            return False
    elif adapter in ("codex_cli", "codex_app_server") or intent["prompt_sha256"] is not None:
        return False
    refs = intent["input"]
    if not isinstance(refs, list) or len(refs) > 16:
        return False
    for ref in refs:
        if (not isinstance(ref, dict) or set(ref) != {"path", "sha256"}
                or not isinstance(ref["path"], str) or not 0 < len(ref["path"]) <= 1024
                or not isinstance(ref["sha256"], str) or not SHA.fullmatch(ref["sha256"])):
            return False
        try:
            if _inside_digest(root, ref["path"]) != ref["sha256"]:
                return False
        except (OSError, ValueError):
            return False
    return True
