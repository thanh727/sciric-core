"""Bind domain-approved component repairs to a failed result without redoing valid work."""

from cro_workflow import digest, encode


def plan_retry(result, rejected, *, resolve_component, authorize):
    """The plugin supplies rejected component IDs and the resolved input references."""
    ids = list(rejected)
    if (not isinstance(result, dict) or not ids or len(ids) != len(set(ids))
            or any(key not in result for key in ids) or authorize(ids) is not True):
        raise ValueError("Targeted retry is outside the plugin's authorized decision")
    return {"base_sha256": digest(encode(result)), "targets": {
        key: {"original": result[key], "context": resolve_component(key)} for key in ids
    }, "preserved": [key for key in result if key not in ids]}


def apply_retry(result, plan, corrections, *, validate):
    if plan["base_sha256"] != digest(encode(result)) or corrections.keys() != plan["targets"].keys():
        raise ValueError("Retry changed valid components or references a stale result")
    merged = result | corrections
    if validate(merged) is not True:
        raise ValueError("Domain validation has not accepted the repaired response")
    return merged
