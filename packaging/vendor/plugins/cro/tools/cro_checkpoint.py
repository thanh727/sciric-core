"""Private, workspace-bound checkpoint validation and non-mutating recovery."""

import hashlib
import json
import os

from cro_platform import hold_windows_directories, open_regular
from pathlib import Path
import re
import stat

from cro_observe_store import parse_time
from cro_retrieval import SHA, SOURCE_LIMIT

KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
FIELDS = {"schema","workspace","created_at","max_age_seconds","policy_sha256","state_sha256","goal","scope",
          "phase","decisions","constraints","completed","references","acceptance","unresolved","approvals",
          "next_actions","provenance"}


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",",":")).encode()
    except (TypeError, ValueError, RecursionError, UnicodeError) as error:
        raise ValueError("invalid canonical checkpoint") from error


def workspace_binding(workspace):
    return hashlib.sha256(os.fsencode(workspace.resolve(strict=True))).hexdigest()


def _message(value):
    return isinstance(value,str) and 0 < len(value.strip()) <= 2048


def _digest(value):
    return isinstance(value,str) and SHA.fullmatch(value) is not None


def _inside_digest(workspace, relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("checkpoint reference escapes workspace")
    if os.name == "nt":
        target = workspace / path
        with hold_windows_directories(target.parent):
            return _hash_source(open_regular(target), path=target)
    descriptor = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in path.parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        source = os.open(path.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        return _hash_source(source)
    finally:
        os.close(descriptor)


def _hash_source(source, *, path=None):
    with os.fdopen(source,"rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > SOURCE_LIMIT:
            raise ValueError("checkpoint reference is not a bounded regular file")
        sha, size = hashlib.sha256(), 0
        while data := stream.read(131072):
            size += len(data)
            if size > SOURCE_LIMIT:
                raise ValueError("checkpoint reference exceeds source limit")
            sha.update(data)
        after = os.fstat(stream.fileno())
        if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise ValueError("checkpoint reference changed during verification")
        if path is not None:
            current = path.lstat()
            if (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_ctime_ns) != (
                    after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("checkpoint reference changed during verification")
        return sha.hexdigest()



def prepare(record, workspace):
    if not isinstance(record,dict) or record.keys() - (FIELDS - {"workspace","state_sha256"}) or (
        FIELDS - {"workspace","state_sha256"}) - record.keys():
        raise ValueError("invalid checkpoint preparation fields")
    result = record | {"workspace": workspace_binding(workspace)}
    result["state_sha256"] = hashlib.sha256(_canonical(result)).hexdigest()
    return result


def _approval_rows(entries, allowed, label):
    seen = set()
    for entry in entries:
        if (not isinstance(entry,dict) or set(entry)!={"key","status","reference"} or
                not isinstance(entry["key"],str) or not KEY.fullmatch(entry["key"])
                or entry["key"] in seen or entry["status"] not in allowed or not _message(entry["reference"])):
            raise ValueError(f"invalid or conflicting checkpoint {label}")
        seen.add(entry["key"])
    return seen


def restore(record, workspace, *, policy_sha256, as_of):
    """Return revalidated local state only. No action is executed or authorized."""
    if not isinstance(record,dict) or set(record)!=FIELDS or type(record["schema"]) is not int or record["schema"]!=2:
        raise ValueError("expected checkpoint schema 2")
    now, created = parse_time(as_of), parse_time(record["created_at"])
    ttl = record["max_age_seconds"]
    if not now or not created or type(ttl) is not int or not 1<=ttl<=31*86400:
        raise ValueError("checkpoint requires explicit freshness bounds")
    if any(not _message(record[key]) for key in ("goal","scope","phase")):
        raise ValueError("missing checkpoint goal, scope or phase")
    for key in ("constraints","completed","unresolved","next_actions","references","acceptance","decisions","approvals"):
        if not isinstance(record[key],list) or len(record[key])>64:
            raise ValueError("invalid checkpoint list")
        if key in ("constraints","completed","unresolved","next_actions") and not all(_message(x) for x in record[key]):
            raise ValueError("invalid checkpoint text")
    if not record["acceptance"] or not record["next_actions"] or not record["references"]:
        raise ValueError("checkpoint requires acceptance, next actions and evidence references")
    if not isinstance(record["provenance"],dict) or set(record["provenance"])!={"runtime","model","execution"} or any(
            v is not None and not _message(v) for v in record["provenance"].values()):
        raise ValueError("invalid execution provenance")
    decision_keys = _approval_rows(record["decisions"],("authorized","rejected"),"decision")
    approval_keys = _approval_rows(record["approvals"],("pending","granted","denied"),"approval")
    if decision_keys & approval_keys:
        raise ValueError("ambiguous checkpoint authorization identifiers")
    references, failed = set(), []
    workspace = workspace.resolve(strict=True)
    reasons = []
    if record["workspace"] != workspace_binding(workspace):
        reasons.append("wrong_workspace")
    if not _digest(policy_sha256) or record["policy_sha256"]!=policy_sha256:
        reasons.append("policy_changed_or_unverified")
    if not 0 <= (now-created).total_seconds() <= ttl:
        reasons.append("stale_or_future_checkpoint")
    payload = {key:value for key,value in record.items() if key != "state_sha256"}
    if hashlib.sha256(_canonical(payload)).hexdigest()!=record["state_sha256"]:
        reasons.append("checkpoint_digest_mismatch")
    for ref in record["references"]:
        if (not isinstance(ref,dict) or set(ref)!={"id","path","sha256"} or
                not isinstance(ref["id"],str) or not KEY.fullmatch(ref["id"]) or ref["id"] in references
                or not _message(ref["path"]) or not _digest(ref["sha256"])):
            raise ValueError("invalid checkpoint reference")
        references.add(ref["id"])
        if "wrong_workspace" not in reasons:
            try:
                actual = _inside_digest(workspace, ref["path"])
            except (OSError, ValueError):
                actual = None
            if actual != ref["sha256"]:
                failed.append(ref["id"])
    for check in record["acceptance"]:
        if (not isinstance(check,dict) or set(check)!={"criterion","status","evidence"}
                or not _message(check["criterion"]) or check["status"] not in ("passed","failed","pending")
                or not isinstance(check["evidence"],str) or check["evidence"] not in references):
            raise ValueError("checkpoint acceptance evidence is invalid")
    if failed:
        reasons.append("missing_or_changed_evidence")
    return dict(schema=2, recoverable=not reasons, reasons=reasons, failed_reference_ids=failed,
                restored_state=record if not reasons else None, execution_permitted=False)
