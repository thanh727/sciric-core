"""Passive native context observations from allowlisted runtime metadata."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

CAPTURE_BOUND = 65536


def nonnegative(value):
    return value if type(value) is int and 0 <= value <= 2**50 else None


def reported_snapshot(payload):
    info = payload.get("info")
    if not isinstance(info, dict):
        return None
    limit = nonnegative(info.get("model_context_window"))
    if not limit:
        return None
    # This native record is an envelope around cumulative and last-response
    # counters. Neither measures the live model-visible context.
    return {"reported_limit": limit, "measurement_basis": "native_token_count_window"}


def context_summary(rows):
    rows = [row | {"at": datetime.fromisoformat(row["at"])} if isinstance(row["at"], str) else row
            for row in rows]
    markers = [row for row in rows if row["kind"] == "compaction"]
    corroboration = [row for row in rows if row["kind"] == "compaction_item"]
    windows = [row for row in rows if row["kind"] == "cumulative_presence" and row["data"].get("reported_limit")]
    unique = {}
    for row in markers:
        marker = row.get("identity") or (row["session"], row["at"])
        unique.setdefault(marker, row)
    markers = list(unique.values())
    scopes = {(r["session"], r.get("turn"), r["data"].get("native_item"))
              for r in markers if r.get("turn") and r["data"].get("native_item")}
    corroborated = {(r["session"], r.get("turn"), r["data"].get("native_item")) for r in corroboration
                    if r.get("turn") and r["data"].get("native_item")} & scopes
    sessions = {row["session"] for row in markers if row["session"]}
    histories = defaultdict(list)
    for row in rows:
        if row["session"] in sessions:
            histories[row["session"]].append(row)
    repeats = Counter()
    following = []
    for history in histories.values():
        seen, last, before, next_response = {}, None, None, False
        for row in sorted(history, key=lambda r: r["at"]):
            if row["kind"] == "compaction":
                last, next_response = row["at"], True
                before = seen.copy()
            elif row["kind"] == "response" and next_response and row["at"] > last:
                following.append(row["data"])
                next_response = False
            elif row["kind"] == "tool":
                data = row["data"]
                operation = data.get("operation")
                if not operation or data.get("status") != "success":
                    continue
                if last is not None and row["at"] - last <= timedelta(minutes=30) and operation in before:
                    repeats["candidate"] += 1
                    repeats["capture_bound"] += (data.get("output_bytes") or 0) >= CAPTURE_BOUND
                    del before[operation]
                seen[operation] = row["at"]
    usage = {}
    for field in ("input_tokens", "cached_input_tokens", "uncached_input_tokens", "output_tokens"):
        present = [row[field] for row in following if row.get(field) is not None]
        usage[field] = {"known": sum(present) if present else None, "responses_with_counter": len(present)}
    return dict(markers=len(markers), sessions=len(sessions),
                marker_sources=dict(Counter(r["data"].get("marker_source","legacy_compacted") for r in markers)),
                runtime_versions=dict(Counter(r["data"].get("runtime") or "unknown" for r in markers)),
                models=dict(Counter(r["data"].get("model") or "unknown" for r in markers)),
                completed_items=len(corroboration), joined_items=len(corroborated),
                unjoined_completed_items=len(corroboration)-len(corroborated),
                trigger=None, active_context_tokens=None, effective_limit=None, utilization=None,
                before_tokens=None, after_tokens=None, compaction_usage=None,
                reported_window_observations=len(windows), reported_window_limits=sorted(
                    {r["data"]["reported_limit"] for r in windows if r["data"].get("reported_limit")}),
                post_compaction_next_responses=len(following), next_response_usage=usage,
                repeated_signatures_30min=repeats["candidate"], repeated_signatures_capture_bound=repeats["capture_bound"],
                reread_causality=None, rework=None,
                interpretation="Recorded markers only. Candidate rereads and following usage cannot establish compaction effects.")
