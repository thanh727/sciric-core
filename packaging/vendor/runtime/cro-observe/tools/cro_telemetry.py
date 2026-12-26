"""Shared arithmetic and reconciliation for recorded model response counters."""

METRICS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
DERIVED = ("uncached_input_tokens", "total_tokens")


def number(value, maximum=2**53 - 1):
    return value if type(value) is int and 0 <= value <= maximum else None


def derive(counters):
    inp, cache, out, reason = (counters.get(field) for field in METRICS)
    cache = cache if inp is not None and cache is not None and cache <= inp else None
    reason = reason if out is not None and reason is not None and reason <= out else None
    return dict(input_tokens=inp, cached_input_tokens=cache, output_tokens=out,
                reasoning_output_tokens=reason, uncached_input_tokens=inp-cache if cache is not None else None,
                total_tokens=inp+out if inp is not None and out is not None else None)


def normalize(raw):
    raw = raw if isinstance(raw, dict) else {}
    checked = {name: number(raw.get(name)) for name in METRICS}
    result = derive(checked)
    issues = {name for name in METRICS if raw.get(name) not in (None, "UNAVAILABLE") and checked[name] is None}
    for child, parent in (("cached_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens")):
        if checked[child] is not None and checked[parent] is not None and checked[child] > checked[parent]:
            issues.add(child)
    for field in DERIVED:
        reported = raw.get(field)
        if reported not in (None, "UNAVAILABLE") and (
                number(reported) is None or result[field] is not None and result[field] != reported):
            issues.add(field)
            if field == "total_tokens":
                result = dict.fromkeys(result)
            else:
                result["uncached_input_tokens"] = result["cached_input_tokens"] = None
    return result, sorted(issues)


def metric_status(data):
    if data.get("conflicted_fields"):
        return "conflict"
    if not any(data.get(field) is not None for field in METRICS):
        return "invalid" if data.get("counter_issues") else "missing"
    if data.get("counter_issues") or any(data.get(field) is None for field in METRICS):
        return "incomplete"
    return "measured"


def merge_response(old, new):
    """Agree, supplement missing fields, or quarantine conflicting claims."""
    conflicts = set(old.get("conflicted_fields", ())) | set(new.get("conflicted_fields", ()))
    canonical = {}
    for field in METRICS:
        a, b = old.get(field), new.get(field)
        if a is not None and b is not None and a != b:
            conflicts.add(field)
        canonical[field] = None if field in conflicts else (a if a is not None else b)
    merged = derive(canonical)
    for child, parent in (("cached_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens")):
        if (canonical[child] is not None and canonical[parent] is not None
                and canonical[child] > canonical[parent]):
            conflicts.add(child)
    issues = set(old.get("counter_issues", ())) | set(new.get("counter_issues", ()))
    sources = set(old.get("sources", (old.get("source", "legacy_response"),)))
    sources.update(new.get("sources", (new.get("source", "legacy_response"),)))
    result = old | merged | dict(metric_basis="per_response", conflicted_fields=sorted(conflicts),
                                 counter_issues=sorted(issues), sources=sorted(sources))
    for key in ("runtime", "model", "reasoning"):
        result[key] = old.get(key) or new.get(key)
    if new.get("outcome") == "incomplete":
        result["outcome"] = "incomplete"
    result["telemetry_status"] = metric_status(result)
    return result
