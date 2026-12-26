"""Validation-only contract for future owner-authorized matched live benchmarks."""

import math
import re

from cro_retrieval import SHA
from cro_telemetry import normalize, number

LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
METRICS = {
    "input_tokens", "cached_input_tokens", "uncached_input_tokens", "output_tokens", "reasoning_output_tokens",
    "total_tokens", "tool_operations", "elapsed_ms", "retries", "rework", "cro_overhead_ms",
    "completion_status", "quality_acceptance",
}
CONFIG = {"task", "input_sha256", "model", "reasoning", "quality_sha256", "cache_condition"}


def _keys(obj, required):
    if not isinstance(obj, dict) or set(obj) != required:
        raise ValueError("unexpected benchmark manifest fields")


def _measurement(row):
    if row is None:
        return dict.fromkeys(sorted(METRICS))
    _keys(row, METRICS)
    for name, value in row.items():
        if value is None:
            continue
        if name in ("elapsed_ms", "cro_overhead_ms"):
            valid = type(value) in (int, float) and 0 <= value <= 2**53-1 and math.isfinite(value)
        elif name == "completion_status":
            valid = value in ("completed", "failed", "interrupted", "incomplete")
        elif name == "quality_acceptance":
            valid = value in ("accepted", "rejected", "pending")
        else:
            valid = number(value) is not None
        if not valid:
            raise ValueError("invalid benchmark measurement")
    if normalize(row)[1]:
        raise ValueError("inconsistent benchmark token counters")
    return row


def validate_live_plan(obj):
    _keys(obj, {"schema", "pairs"})
    if obj["schema"] != "cro-live-benchmark-1" or not isinstance(obj["pairs"], list) or not 1 <= len(obj["pairs"]) <= 100:
        raise ValueError("expected 1..100 matched benchmark pairs")
    seen = set()
    result = []
    for pair in obj["pairs"]:
        _keys(pair, {"id", "A", "B"})
        ident = pair["id"]
        if not isinstance(ident, str) or not LABEL.fullmatch(ident) or ident in seen:
            raise ValueError("invalid or duplicate benchmark pair ID")
        seen.add(ident)
        for arm, method in (("A", "direct"), ("B", "cro_assisted")):
            item = pair[arm]
            _keys(item, {"method", "conditions", "measurements"})
            if item["method"] != method:
                raise ValueError("unexpected benchmark arm order")
            conditions = item["conditions"]
            _keys(conditions, CONFIG)
            for key, value in conditions.items():
                if not isinstance(value, str) or not (SHA if key.endswith("_sha256") else LABEL).fullmatch(value):
                    raise ValueError("invalid benchmark condition")
            if conditions["cache_condition"] not in ("cold", "warm", "unknown"):
                raise ValueError("invalid cache condition")
        if pair["A"]["conditions"] != pair["B"]["conditions"]:
            raise ValueError("A and B must have identical task, content, model, reasoning, quality and cache conditions")
        measurements = {arm: _measurement(pair[arm]["measurements"]) for arm in ("A", "B")}
        comparable = all(m["completion_status"] == "completed" and m["quality_acceptance"] == "accepted"
                         for m in measurements.values()) and pair["A"]["conditions"]["cache_condition"] != "unknown"
        result.append(dict(id=ident, comparable=comparable, measurements=measurements,
                           measured_total_token_difference=(measurements["A"]["total_tokens"] - measurements["B"]["total_tokens"]
                               if comparable and all(m["total_tokens"] is not None for m in measurements.values()) else None)))
    return dict(schema=obj["schema"], mode="validation_only", pairs=result, quota_difference=None)
