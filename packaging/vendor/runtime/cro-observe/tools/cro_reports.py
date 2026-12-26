"""Bounded, opt-in reporting for CRO. No model calls or external dependencies."""

from dataclasses import dataclass
from collections import Counter
import hashlib

import json
from pathlib import Path, PurePosixPath
import re

from cro_version import RetrievalLimit
from cro_receipts import EMPTY_STREAM_SHA256, parse_receipt, worker_exit

MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_STREAM_BYTES = 64 * 1024 * 1024
MAX_RUNS = 200
MAX_GROUPS = 50
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z")
METRICS = ("input_tokens", "output_tokens", "cached_input_tokens",
           "reasoning_output_tokens", "uncached_input_tokens", "total_tokens")


def _unique_pairs(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = val
    return obj


def _invalid_constant(_value):
    raise ValueError("non-finite JSON number")


def read_json(path, **options):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular JSON file")
    with path.open("rb") as src:
        raw = src.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("JSON input exceeds 16 MiB")
    return decode_json(raw, **options), raw


def decode_json(raw, **options):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                          parse_constant=_invalid_constant, **options)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid UTF-8 JSON") from None


def _safe_relative(root, name):
    if not isinstance(name, str) or "\\" in name or ":" in name:
        raise ValueError("stream path must be POSIX relative to manifest")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts) or PurePosixPath(name).is_absolute():
        raise ValueError("stream path must stay below the manifest directory")
    candidate = root
    for part in parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("symlink stream paths are not allowed")
    return candidate


def _label(record, field):
    value = record.get(field)
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise ValueError(f"invalid {field} label")
    return value


def _measure(path, parse_usage, *, with_identity=False):
    if not path.is_file():
        return "missing", None, None
    if path.stat().st_size > MAX_STREAM_BYTES:
        return "too_large", None, None
    digest = hashlib.sha256()
    nbytes = 0
    with path.open("rb") as source:
        def chunks():
            nonlocal nbytes
            for line in source:
                nbytes += len(line)
                if nbytes > MAX_STREAM_BYTES:
                    raise ValueError("stream too large")
                digest.update(line)
                yield line
        sequence = chunks()
        try:
            data = parse_usage(sequence, include_thread=with_identity, allow_incomplete=True)
            return ("incomplete" if data.get("status") == "incomplete" else "reported"), data, digest.hexdigest()
        except (ValueError, UnicodeError, RecursionError):
            # An invalid/failed stream cannot be interpreted as zero usage.
            # Consume the remainder for duplicate detection when bounded.
            try:
                for _ in sequence:
                    pass
            except ValueError:
                pass
            return "unavailable", None, digest.hexdigest() if nbytes <= MAX_STREAM_BYTES else None


def _measured(run):
    data = run["usage"]
    return (data is not None and data["total_tokens"] is not None
            or run.get("legacy_aggregate_tokens") is not None)


def summarize(runs, *, mixed=False):
    structured = [r for r in runs if r.get("source", {}).get("kind") != "legacy-cli"]
    readings = [r["usage"] for r in structured if r["usage"] is not None]
    totals = {}
    for key in METRICS:
        values = [r[key] for r in readings]
        totals[key] = _complete_sum(values, len(structured))
    known = [r["total_tokens"] for r in readings if r["total_tokens"] is not None]
    measured = sum(_measured(r) for r in runs)
    result = dict(runs=len(runs), measured_runs=measured, unknown_usage_runs=len(runs) - measured,
                  failed_worker_runs=sum(r["exit_code"] not in (None, 0) for r in runs),
                  turns=_complete_sum([r["turns"] for r in readings], len(structured)),
                  known_total_tokens=sum(known) if known or not mixed else None,
                  **totals)
    if mixed:
        legacy = [r["legacy_aggregate_tokens"] for r in runs if r["source"]["kind"] == "legacy-cli"]
        known_legacy = [value for value in legacy if value is not None]
        result.update(legacy_aggregate_tokens=_complete_sum(legacy, len(legacy)),
                      known_legacy_aggregate_tokens=sum(known_legacy) if known_legacy else None,
                      incomplete_execution_runs=sum(not r["execution_complete"] for r in runs))
    return result


def _complete_sum(values, expected):
    return sum(values) if values and len(values) == expected and all(v is not None for v in values) else None


def _source(record, version):
    labels = {"run_id", "project", "workflow", "stage"}
    if not isinstance(record, dict):
        raise ValueError("invalid run fields")
    if version == 1:
        if set(record) != labels | {"stream", "exit_code"}:
            raise ValueError("invalid run fields")
        return "codex-jsonl", record["stream"], worker_exit(record["exit_code"])
    source = record.get("source")
    if not isinstance(source, dict) or set(source) != {"kind", "path"}:
        raise ValueError("expected source kind and path")
    kind = source["kind"]
    if kind not in ("codex-jsonl", "seb-receipt", "legacy-cli"):
        raise ValueError("unsupported telemetry source kind")
    fields = labels | {"source"}
    if kind == "codex-jsonl":
        fields.add("exit_code")
    if set(record) != fields:
        raise ValueError("invalid run fields for source kind")
    code = worker_exit(record["exit_code"]) if kind == "codex-jsonl" else None
    return kind, source["path"], code


def _measure_source(path, kind, code, parse_usage, mixed):
    try:
        if kind == "codex-jsonl":
            status, data, sha = _measure(path, parse_usage, with_identity=mixed)
            thread = data.pop("thread_sha256") if mixed and data is not None else None
            if not mixed:
                return dict(exit_code=code, telemetry=status, stream_sha256=sha, usage=data)
            return dict(exit_code=code, telemetry="verified_jsonl" if status == "reported" else status,
                        usage=data, source_sha256=sha, hashes={"thread_sha256": thread} if thread else {},
                        execution_complete=code == 0 and status == "reported", legacy_aggregate_tokens=None)
        if path.is_file():
            obj, raw = read_json(path)
            result = parse_receipt(obj, kind)
            result["source_sha256"] = hashlib.sha256(raw).hexdigest()
            result["telemetry"] = "receipt_reported" if kind == "seb-receipt" else "aggregate_reported"
            if result["usage"] is None and result["legacy_aggregate_tokens"] is None:
                result["telemetry"] = "unavailable"
            return result
        status = "missing"
    except OSError:
        status = "unreadable"
    if not mixed:
        return dict(exit_code=code, telemetry=status, stream_sha256=None, usage=None)
    return dict(exit_code=code, telemetry=status, usage=None, source_sha256=None, hashes={},
                execution_complete=False, legacy_aggregate_tokens=None)


def profile(manifest, parse_usage, budget=None, details=False, *, summary=False):
    """Aggregate explicitly listed, distinct local execution artifacts."""
    if budget is not None and budget < 0:
        raise ValueError("budget must be nonnegative")
    if details and summary:
        raise ValueError("choose either summary or details")
    obj, _ = read_json(manifest)
    if (not isinstance(obj, dict) or set(obj) != {"schema_version", "runs"}
            or type(obj["schema_version"]) is not int or obj["schema_version"] not in (1, 2)):
        raise ValueError("expected schema_version 1 or 2 and runs")
    version = obj["schema_version"]
    mixed = version == 2
    records = obj["runs"]
    if not isinstance(records, list) or not (1 <= len(records) <= MAX_RUNS):
        raise ValueError(f"manifest needs 1..{MAX_RUNS} runs")
    root = manifest.parent.resolve()
    ids, paths, hashes, groups = set(), set(), set(), {}
    threads, sources = {}, {}
    runs = []
    for record in records:
        kind, name, code = _source(record, version)
        rid, project, workflow, stage = [_label(record, k) for k in ("run_id", "project", "workflow", "stage")]
        path = _safe_relative(root, name)
        if rid in ids or path in paths:
            raise ValueError("duplicate run id or source path")
        ids.add(rid)
        paths.add(path)
        key = (project, workflow, stage)
        if key not in groups and len(groups) >= MAX_GROUPS:
            raise ValueError("too many groups; split manifest")
        reading = _measure_source(path, kind, code, parse_usage, mixed)
        digests = {reading.get("stream_sha256"), reading.get("source_sha256")}
        if mixed:
            digests.add(reading["hashes"].get("event_stream_sha256"))
            # Distinct worker starts can all fail before producing any bytes.
            # Keep their empty capture hashes as provenance only.
            digests.discard(EMPTY_STREAM_SHA256)
            thread = reading["hashes"].get("thread_sha256")
            if thread is not None:
                if thread in threads and "seb-receipt" in (threads[thread], kind):
                    raise ValueError("duplicate or conflicting receipt thread")
                threads[thread] = kind
            reading["source"] = dict(kind=kind, path=name)
        digests.discard(None)
        if hashes.intersection(digests):
            raise ValueError("duplicate source content or execution stream hash")
        hashes.update(digests)
        sources[kind] = sources.get(kind, 0) + 1
        entry = dict(run_id=rid, project=project, workflow=workflow, stage=stage, **reading)
        code = entry["exit_code"]
        entry["process_status"] = "unknown" if code is None else ("exited_zero" if code == 0 else "exited_nonzero")
        entry["application_status"] = {"ACCEPTED": "accepted", "FAILED": "rejected" if code == 0 else "unknown",
                                       "RESERVED": "pending"}.get(entry.get("receipt_status"), "unknown")
        entry["telemetry_status"] = _telemetry_status(entry)
        runs.append(entry)
        groups.setdefault(key, []).append(entry)
    totals = summarize(runs, mixed=mixed)
    complete = totals["unknown_usage_runs"] == 0
    incomplete_usage = any(r["telemetry"] == "incomplete" for r in runs)
    failed = totals.get("incomplete_execution_runs", totals["failed_worker_runs"]) > 0 or incomplete_usage
    over = None
    if budget is not None:
        known = totals["known_total_tokens"]
        over = True if known is not None and known > budget else (
            False if totals["total_tokens"] is not None and not incomplete_usage else None)
    result = dict(status="incomplete" if not complete or failed else "complete",
                  budget=budget, over_budget=over, totals=totals)
    if mixed or summary:
        result["telemetry_sources"] = sources
        result["provenance"] = {"codex-jsonl": "exec_turn_usage", "seb-receipt": "reported_execution",
                                "legacy-cli": "reported_aggregate"}
        result["coverage"] = {field: dict(Counter(run[field] for run in runs))
                              for field in ("process_status", "application_status", "telemetry_status")}
    if mixed and budget is not None:
        result["budget_scope"] = "structured"
    if summary:
        totals.pop("turns")
        if not totals["measured_runs"]:
            totals["known_total_tokens"] = None
        if budget is None:
            result.pop("budget")
            result.pop("over_budget")
        return result
    result["groups"] = [dict(project=k[0], workflow=k[1], stage=k[2], **summarize(v, mixed=mixed))
                        for k, v in sorted(groups.items())]
    if details:
        result["runs"] = runs
    else:
        result["unavailable_run_ids"] = [r["run_id"] for r in runs if not _measured(r)]
    return result


def _telemetry_status(run):
    if run["telemetry"] in ("missing", "unreadable", "too_large", "unavailable", "incomplete"):
        return run["telemetry"]
    if run.get("legacy_aggregate_tokens") is not None:
        return "aggregate_only"
    usage = run["usage"]
    return "measured" if usage and all(usage[k] is not None for k in METRICS) else "partial"


@dataclass(frozen=True)
class _Number:
    # Preserve the exact JSON number spelling without conversion to float.
    raw: str


def _pointer(obj, path, index):
    if not path.startswith("/") or len(path) > 512:
        raise ValueError(f"pointer {index} must be a non-root JSON pointer")
    for segment in path[1:].split("/"):
        if re.search(r"~(?![01])", segment):
            raise ValueError(f"invalid escape in pointer {index}")
        key = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(obj, dict) and key in obj:
            obj = obj[key]
        elif isinstance(obj, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", key) and int(key) < len(obj):
            obj = obj[int(key)]
        else:
            raise ValueError(f"pointer {index} not found")
    return obj


def _render(obj):
    if isinstance(obj, _Number):
        return obj.raw
    if isinstance(obj, dict):
        return "{" + ",".join(json.dumps(k)+":"+_render(v) for k, v in obj.items()) + "}"
    if isinstance(obj, list):
        return "[" + ",".join(_render(v) for v in obj) + "]"
    return json.dumps(obj, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def json_select(path, pointers, max_bytes=4096):
    """Project only explicitly requested fields. Oversize results fail closed."""
    obj, raw = read_json(path, parse_int=_Number, parse_float=_Number)
    return project_json(obj, raw, pointers, max_bytes)


def project_json(obj, raw, pointers, max_bytes):
    if not (128 <= max_bytes <= 32768):
        raise ValueError("max bytes must be 128..32768")
    if not (1 <= len(pointers) <= 20) or len(set(pointers)) != len(pointers):
        raise ValueError("provide 1..20 distinct pointers")
    selected = {p: _pointer(obj, p, i) for i, p in enumerate(pointers, 1)}
    report = dict(input_bytes=len(raw), source_sha256=hashlib.sha256(raw).hexdigest(), selected=selected)
    rendered = _render(report)
    if len(rendered.encode("ascii")) + 1 > max_bytes:
        raise RetrievalLimit("selected output exceeds byte limit; select narrower fields")
    return rendered
