"""Daily local aggregation and a deterministic learning backlog."""

from collections import Counter, defaultdict
from datetime import date, timedelta
import json
import re

from cro_context import CAPTURE_BOUND, context_summary
from cro_invocations import invocation_summary
from cro_version import VERSION
from cro_observe_store import SCHEMA, atomic_write, encode, private_directory, setting
from cro_knowledge import daily_knowledge, observations
from cro_retrieval import DEFAULT_THRESHOLD, account
from cro_telemetry import metric_status

TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "uncached_input_tokens", "output_tokens",
                "reasoning_output_tokens", "total_tokens")
LARGE_OUTPUT = DEFAULT_THRESHOLD
CATEGORIES = ("confirmed_cro_defect", "potential_inefficiency", "runtime_limitation",
              "project_specific_problem", "capability_opportunity", "telemetry_opportunity")
FINDING_STATUSES = ("owner_review", "investigating", "confirmed", "resolved", "dismissed")

# Stable finding IDs consolidate recurrences. Rules never mark defects or
# root causes confirmed from observations alone.
RULES = {
    "usage-gap": {
        "category": "telemetry_opportunity", "description": "Sessions with turns but no measured response usage",
        "suspected_cause": "Some runtime paths omit comparable response-level counters",
        "confidence": "low", "potential_solution": "Inspect source coverage for a consented small sample",
        "experiment": "Compare saved response IDs and turn receipts for the same executions", "effort": 2, "risk": 1,
    },
    "large-tool-output": {
        "category": "potential_inefficiency", "description": "Recorded tool text reached the configured threshold",
        "suspected_cause": "Large tool results may expand inspection context",
        "confidence": "medium", "potential_solution": "Offer bounded retrieval for comparable operational logs",
        "experiment": "Replay full and selective inspection with identical required evidence", "effort": 2, "risk": 1,
    },
    "repeated-read": {
        "category": "potential_inefficiency", "description": "An explicit read signature recurred within a session",
        "suspected_cause": "Later turns may revisit previously inspected artifacts",
        "confidence": "low", "potential_solution": "Test reuse of unchanged excerpts where workflow permits it",
        "experiment": "Check source identity and intervening edits on an authorized sample", "effort": 2, "risk": 2,
    },
    "open-turn": {
        "category": "runtime_limitation", "description": "A turn started without a recorded terminal event",
        "suspected_cause": "The turn may be active or history capture may be incomplete",
        "confidence": "low", "potential_solution": "Compare late-arriving terminal events after another scan",
        "experiment": "Track pending turns through ordinary continuation and explicit interruption", "effort": 1, "risk": 1,
    },
    "cro-diagnostic": {
        "category": "telemetry_opportunity", "description": "A CRO command reported a diagnostic exit",
        "suspected_cause": "Expected invalid input, incomplete evidence, or an implementation issue",
        "confidence": "low", "potential_solution": "Reproduce with minimized authorized inputs before classifying",
        "experiment": "Replay the command with a synthetic fixture and verify its documented exit semantics", "effort": 2, "risk": 1,
    },
    "large-retrieval": {
        "category": "capability_opportunity", "description": "CRO retrieval approached its default output budget",
        "suspected_cause": "The requested range or selection may be broad",
        "confidence": "low", "potential_solution": "Evaluate clearer line and field selection guidance",
        "experiment": "Replay narrow and broad selectors with the same evidence checklist", "effort": 1, "risk": 1,
    },
}


def totals(rows):
    sums = {}
    for field in TOKEN_FIELDS:
        known = [r[field] for r in rows if r.get(field) is not None]
        sums[field] = dict(known=sum(known) if known else None,
                           complete=sum(known) if known and len(known) == len(rows) else None,
                           measured_responses=len(known))
    return sums


def summarize_groups(events, group_key):
    groups = defaultdict(list)
    for row in events:
        groups[row[group_key] or "UNKNOWN"].append(row)
    result = []
    for label, entries in groups.items():
        responses = [r["data"] for r in entries if r["kind"] == "response"]
        entry = dict(id=label, sessions=len({r["session"] for r in entries if r["session"]}),
                     observed_responses=len(responses), tokens=totals(responses)["total_tokens"])
        if group_key == "session":
            settings = [r["data"] for r in entries if r["kind"] == "settings"]
            entry.update(first_observed_at=entries[0]["at"], last_observed_at=entries[-1]["at"],
                         observed_session_start=next((r["at"] for r in entries if r["kind"] == "session_start"), None),
                         session_end=None, models=sorted({s["model"] for s in settings if s["model"]}),
                         reasoning=sorted({s["reasoning"] for s in settings if s["reasoning"]}))
        result.append(entry)
    return sorted(result, key=lambda r: (-(r["tokens"]["known"] or 0), r["id"]))


def rows_for(db, day):
    return [dict(row) | {"data": json.loads(row["data"])}
            for row in db.execute("""SELECT * FROM events WHERE day=?
                                     ORDER BY at, json_extract(data,'$.position'), identity""", (day,))]


def flow(events):
    states = {}
    interrupted, recovered = {}, set()
    for row in events:
        if row["kind"] != "turn":
            continue
        status = row["data"]["status"]
        session = row["session"]
        if status == "interrupted":
            interrupted[session] = row["turn"]
        if status == "running" and session in interrupted and interrupted[session] != row["turn"]:
            recovered.add(session)
            interrupted.pop(session)
        identity = (session, row["turn"])
        if status != "running" or identity not in states:
            states[identity] = status
    return Counter(states.values()), recovered


def tool_metrics(events, threshold=LARGE_OUTPUT):
    tools = defaultdict(list)
    signatures = Counter()
    for row in events:
        data = row["data"]
        tools[(data["category"], data["tool"])].append(data)
        if data["operation"] and row["session"]:
            signatures[(row["session"], data["operation"])] += 1
    result = []
    for (category, tool), records in sorted(tools.items()):
        sizes = [data["output_bytes"] for data in records if data["output_bytes"] is not None]
        durations = [data["duration_ms"] for data in records if data["duration_ms"] is not None]
        error = sum(data["status"] == "error" for data in records)
        statuses = sum(data["status"] is not None for data in records)
        result.append(dict(category=category, tool=tool, invocations=len(records), failed=error,
                           outcome_observations=statuses, known_output_bytes=sum(sizes) if sizes else None,
                           output_observations=len(sizes), large_outputs=sum(size >= threshold for size in sizes),
                           large_output_bytes=sum(size for size in sizes if size >= threshold),
                           known_duration_ms=sum(durations) if durations else None, duration_observations=len(durations)))
    return result, sum(count - 1 for count in signatures.values())


def bound_coverage(calls):
    selected = [call for call in calls if call["exit"] == 0 and call["view"] in ("lines", "projection")]
    measured = [call for call in selected if type(call.get("output_cap")) is int
                and call["output_cap"] > 0 and type(call.get("output_bytes")) is int]
    near = [call for call in measured if call["output_bytes"] * 5 >= call["output_cap"] * 4]
    return dict(near_output_bound=len(near), near_default_bound=sum(call["output_cap"] == 4096 for call in near),
                output_cap_observations=len(measured), unknown_output_cap=len(selected) - len(measured),
                bound_diagnostic_exits=sum(call.get("diagnostic") == "output_limit" for call in calls))


def cro_metrics(rows, inspection_rows=None, day=None, control=None):
    calls = [r["data"] for r in rows]
    scoped = account(rows if inspection_rows is None else inspection_rows, day=day)
    return dict(invocations=len(calls), commands=dict(Counter(call["command"] for call in calls)),
                measured_output_bytes=_measured_sum(calls, "output_bytes"),
                measured_output_source_pairs=scoped["comparable_inspections"], original_bytes=scoped["original_bytes"],
                combined_selected_bytes=scoped["combined_bytes"],
                source_minus_output_bytes=scoped["byte_difference"],
                inspections=scoped,
                observed_line_retrievals=sum(call["view"] == "lines" for call in calls),
                full_source_fallback=None, token_reduction=None,
                processing_ms=_measured_sum(calls, "duration_ms"),
                observer_setup_ms=_measured_sum(calls, "observer_setup_ms"),
                observed_shell_ms=_measured_sum(calls, "shell_duration_ms"),
                invocation_sources=dict(Counter(call.get("evidence", "direct") for call in calls)),
                diagnostic_exits=sum(call["exit"] == 2 for call in calls),
                unbound_invocations=sum(row["session"] is None for row in rows),
                classification=invocation_summary(rows, control)) | bound_coverage(calls)


def _measured_sum(rows, field):
    values = [row[field] for row in rows if row.get(field) is not None]
    return sum(values) if values else None


def _findings(db, day, counts):
    db.execute("DELETE FROM findings WHERE day=?", (day,))
    for finding_id, (count, evidence) in counts.items():
        if count:
            db.execute("INSERT INTO findings VALUES (?,?,?,?)", (finding_id, day, count, encode(evidence)))
    history = setting(db, "deployment_history", [])
    # Only a known full-day deployment is eligible for an affected-version tag.
    day_start = day + "T00:00:00+07:00"
    versions = [entry["version"] for entry in history if entry["at"] <= day_start]
    mixed = any(entry["at"][:10] == day and entry["at"] > day_start for entry in history)
    observations(db, day, counts, version=versions[-1] if versions and not mixed else None)


def _inspection_history(db, day, current):
    paths = {r["data"]["source_path"] for r in current if r["data"].get("inspection") and r["data"].get("source_path")}
    if not paths:
        return current
    # A single JSON bind avoids SQL variable count limits on busy days.
    rows = db.execute("""SELECT day, session, project, data FROM events WHERE day<? AND kind='cro'
                         AND json_extract(data,'$.source_path') IN (SELECT value FROM json_each(?))
                         ORDER BY at,identity""", (day, encode(sorted(paths))))
    return [dict(row) | {"data": json.loads(row["data"])} for row in rows] + current


def _response_coverage(events):
    rows = [r for r in events if r["kind"] == "response"]
    dimensions = {}
    for key in ("project", "session", "runtime", "model", "reasoning"):
        groups = defaultdict(Counter)
        for r in rows:
            data = r["data"]
            group = r[key] if key in ("project", "session") else data.get(key)
            label = group or "unknown"
            groups[label][data.get("telemetry_status") or metric_status(data)] += 1
        dimensions[key] = {k: dict(counts) for k, counts in sorted(groups.items())}
    responses = [r["data"] for r in rows]
    conflicts = [dict(response=r["identity"], fields=r["data"]["conflicted_fields"])
                 for r in rows if r["data"].get("conflicted_fields")]
    return dict(per_response=dict(Counter(r.get("telemetry_status") or metric_status(r) for r in responses)),
                sources=dict(Counter(source for r in responses for source in r.get("sources", [r.get("source", "unknown")]))),
                conflicted_fields=dict(Counter(field for r in responses for field in r.get("conflicted_fields", []))),
                conflict_examples=conflicts[:20], conflict_examples_omitted=max(0,len(conflicts)-20),
                cumulative_snapshot_sessions=sum(r["kind"] == "cumulative_presence" for r in events),
                dimensions=dimensions, scope="recorded_responses_only")


def backlog(db, day):
    result = []
    for finding_id, rule in RULES.items():
        evidence = db.execute("""SELECT day,frequency,evidence FROM findings
                                  WHERE finding_id=? AND day<=? ORDER BY day""", (finding_id, day)).fetchall()
        if not evidence:
            continue
        frequency = sum(row["frequency"] for row in evidence)
        days = len(evidence)
        verified = json.loads(evidence[-1]["evidence"])
        measured = max(verified.values(), default=0, key=lambda value: value if type(value) is int else -1)
        impact = min(2, measured.bit_length() // 4) if type(measured) is int else 0
        score = min(3, days) * 2 + min(3, frequency.bit_length()) + impact - rule["effort"] - rule["risk"]
        triage = setting(db, "triage:" + finding_id, {})
        result.append(dict(finding_id=finding_id, first_seen=evidence[0]["day"], last_seen=evidence[-1]["day"],
                           project=None, affected_projects=verified.get("projects", []),
                           frequency=frequency, days_observed=days, reproducibility="recurring" if days > 1 else "single_day",
                           verified_impact=verified, estimated_impact=None,
                           supporting_evidence={"day": evidence[-1]["day"], "metric": rule["description"]},
                           priority="high" if score >= 6 else "medium" if score >= 3 else "low",
                           priority_score=score, status="owner_review", **rule) | triage)
    return sorted(result, key=lambda r: (-r["priority_score"], r["finding_id"]))


def daily(db, day, *, update=False, control=None):
    events = rows_for(db, day)
    session_ids = {r["session"] for r in events if r["session"]}
    turns = [r for r in events if r["kind"] == "turn"]
    responses = [r["data"] for r in events if r["kind"] == "response"]
    with_usage = {r["session"] for r in events if r["kind"] == "response" and r["data"]["total_tokens"] is not None}
    turn_statuses, recovered = flow(turns)
    threshold = setting(db, "large_output_threshold", LARGE_OUTPUT)
    tool, repetition = tool_metrics([r for r in events if r["kind"] == "tool"], threshold)
    cro_rows = [r for r in events if r["kind"] == "cro"]
    cro = cro_metrics(cro_rows, _inspection_history(db, day, cro_rows), day, control)
    old = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    prior_responses = [r["data"] for r in rows_for(db, old) if r["kind"] == "response"]
    usage = totals(responses)
    prior = totals(prior_responses)["total_tokens"]["known"]
    known = usage["total_tokens"]["known"]
    gap = {r["session"] for r in turns} - with_usage
    compact = sum(r["kind"] == "compaction" for r in events)
    large = sum(x["large_outputs"] for x in tool)
    evidence = {
        "usage-gap": (len(gap), {"sessions": len(gap), "projects": sorted({r["project"] for r in turns if r["session"] in gap and r["project"]})}),
        "large-tool-output": (large, {"outputs": large, "threshold_bytes": threshold,
                                      "large_output_bytes": sum(t["large_output_bytes"] for t in tool)}),
        "repeated-read": (repetition, {"repeated_read_signatures": repetition}),
        "open-turn": (turn_statuses["running"], {"nonterminal_turns_at_day_end": turn_statuses["running"]}),
        "cro-diagnostic": (cro["diagnostic_exits"], {"diagnostic_exits": cro["diagnostic_exits"]}),
        "large-retrieval": (cro["near_output_bound"], {"near_output_bound": cro["near_output_bound"]}),
    }
    if update:
        _findings(db, day, evidence)
    return dict(schema_version=SCHEMA, report_processor_version=VERSION, day=day, timezone="Asia/Saigon", scope="observed_local_rollouts",
                provenance={"recorded": ["response_counters", "turn_status", "tool_payload_size", "cro_invocation"],
                            "derived": ["pseudonyms", "daily_totals", "repetition", "continuation_after_interrupt"],
                            "estimates": []},
                sessions=len(session_ids), coverage=dict(
                    sessions_with_measured_usage=len(with_usage), sessions_with_turns=len({r["session"] for r in turns}),
                    start_records=sum(r["kind"] == "session_start" for r in events),
                    sessions_with_project=len({r["session"] for r in events if r["session"] and r["project"]}),
                    globally_complete=None, terminal_session_events=None, settings_observations=sum(r["kind"] == "settings" for r in events)),
                projects=summarize_groups(events, "project"),
                workflows=None, phases=None, model_requests=dict(observed_responses=len(responses), attempts=None, retries=None,
                    recorded_incomplete_responses=sum(r["outcome"] == "incomplete" for r in responses)),
                usage=usage, trends=dict(previous_day=old, previous_known_tokens=prior,
                    known_token_delta=known - prior if known is not None and prior is not None else None,
                    scope="known_subtotals"),
                high_usage_sessions=summarize_groups([r for r in events if r["session"]], "session")[:8],
                turns=dict(turn_statuses), continued_after_interrupt=len(recovered), compactions=compact,
                worker_events=sum(r["kind"] == "worker" for r in events),
                worker_session_starts=sum(r["kind"] == "session_start" and r["data"]["parent"] is not None for r in events),
                tools=tool, repeated_operations=repetition, cro=cro, telemetry_integrity=_response_coverage(events),
                context={"large_tool_outputs": large, "large_output_threshold_bytes": threshold,
                         "repeated_read_signatures_are_suspected": True,
                         "capture_bound_outputs": sum((r["data"].get("output_bytes") or 0) >= CAPTURE_BOUND
                                                      for r in events if r["kind"] == "tool"
                                                      and r["data"].get("category") == "command"), "redundant_context_tokens": None},
                missing=["session_end", "explicit_resume", "provider_attempts_and_retries", "workflow_and_phase",
                         "full_source_fallback", "measured_host_token_reduction", "unpersisted_sessions",
                         "legacy_cumulative_usage", "unrecorded_tool_output_and_timing"],
                learning=backlog(db, day), knowledge=daily_knowledge(db, day), context_observe=context_summary(events))


def markdown(r):
    usage = r["usage"]["total_tokens"]["known"]
    c = r["cro"]
    current = [item for item in r["learning"] if item["last_seen"] == r["day"]]
    new = [item for item in current if item["first_seen"] == r["day"]]
    recurrent = [item for item in current if item["first_seen"] < r["day"]]
    unknown = "unavailable"
    highest = next((row for row in r["projects"] if row["tokens"]["known"] is not None), None)
    coverage = r["coverage"]
    lines = [
        f"# CRO daily learning · {r['day']} (Asia/Saigon)", "",
        "## Observed activity", "",
        f"- {r['sessions']} observed sessions · {coverage['sessions_with_measured_usage']} with measured response usage.",
        f"- {usage if usage is not None else unknown} known structured tokens across {r['model_requests']['observed_responses']} response records.",
        f"- {r['turns'].get('failed', 0)} failed turns, {r['turns'].get('interrupted', 0)} interrupted turns, "
        f"{r['compactions']} compactions and {r['worker_events']} worker activity records.",
        "", "## Resource concentration and reduction", "",
        f"- Largest known project subtotal: {highest['id']} ({highest['tokens']['known']} tokens)." if highest else "- Project token subtotals are unavailable.",
        f"- CRO invocations: {c['invocations']}. Recorded processing time: {c['processing_ms'] if c['processing_ms'] is not None else unknown} ms.",
        f"- Comparable source minus combined CRO output: {c['source_minus_output_bytes'] if c['source_minus_output_bytes'] is not None else unknown} bytes.",
        f"- Repeated explicit read signatures: {r['repeated_operations']}.",
        "", "## Learning backlog", "",
    ]
    lines.extend(f"- New · {entry['description']} ({entry['frequency']})." for entry in new[:3])
    lines.extend(f"- Recurring · {entry['description']} ({entry['days_observed']} days)." for entry in recurrent[:3])
    if not current:
        lines.append("- No configured finding rule fired.")
    pending = next((item for item in r["learning"] if item["status"] not in ("resolved", "dismissed")), None)
    if pending:
        lines.append(f"- Next investigation · {pending['experiment']}.")
    knowledge = r.get("knowledge", {})
    lines.append(f"- Durable knowledge · {len(knowledge.get('confirmed', []))} confirmed, "
                 f"{len(knowledge.get('resolved', []))} newly resolved. Local JSON lists record IDs.")
    lines.extend(["", "## Evidence gaps", "",
                  "- Session-end and resume markers, failed provider attempts, full-source fallbacks and host token reduction are unavailable.",
                  "- Local source coverage is partial. Repetition and large outputs need review before attributing avoidable work.", ""])
    window = r.get("orchestration", {}).get("windowed")
    if window is not None:
        from cro_orchestration_report import window_markdown
        lines.extend(window_markdown(window))
    return "\n".join(lines)


def publish(home, report):
    folder = private_directory(home / "reports")
    day = report["day"]
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
        raise ValueError("invalid report day")
    base = folder / f"{day}.json"
    if base.is_file() and json.loads(base.read_bytes()).get("report_processor_version") != VERSION:
        folder = private_directory(folder / VERSION)
    atomic_write(folder / f"{day}.json", (json.dumps(report, indent=2) + "\n").encode())
    atomic_write(folder / f"{day}.md", markdown(report).encode())


def export(report):
    """Summary safe to review for sharing. Excludes identifiers and local paths."""
    return {key: report[key] for key in (
        "schema_version", "day", "timezone", "scope", "sessions", "coverage", "model_requests", "usage",
        "trends", "turns", "continued_after_interrupt", "compactions", "worker_events", "repeated_operations",
        "cro", "context", "missing",
    )} | {"project_count": sum(r["id"] != "UNKNOWN" for r in report["projects"]),
         "tool_invocations": sum(r["invocations"] for r in report["tools"]),
         "telemetry_integrity": {key: value for key, value in report.get("telemetry_integrity", {}).items()
                                 if key not in ("dimensions", "conflict_examples")},
         "knowledge_counts": {key: len(value) for key, value in report.get("knowledge", {}).items()}} | (
             {"orchestration": report["orchestration"].get("windowed")} if "orchestration" in report else {}
         )
