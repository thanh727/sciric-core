"""Deterministic local learning and comparison from the existing Observe store."""

from bisect import bisect_left
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta
import json
import sqlite3

from cro_adaptive import ADOPTION_STATES, adoption_summary
from cro_evolution import evidence_summary
from cro_context import context_summary
from cro_invocations import classify, invocation_summary
from cro_knowledge import daily_knowledge, list_records
from cro_observe_report import backlog, bound_coverage, totals
from cro_observe_store import SCHEMA, ZONE, atomic_write, parse_time, private_directory, setting
from cro_retrieval import DEFAULT_THRESHOLD, account
from cro_version import BENCHMARK_VERSION, EVALUATION_SCHEMA, POLICY_REVISION, VERSION

BOUNDED = {"index", "lines", "projection", "summary"}
VERIFIED_MISSES = {"verified_miss", "verified_reuse", "verified_boundary_overlap"}
CANDIDATE_OUTCOMES = VERIFIED_MISSES | {
    "conditional", "full_evidence", "capability_limitation", "not_applicable", "insufficient_evidence", "unproven",
} | set(ADOPTION_STATES)


@contextmanager
def snapshot(home):
    path = home / "observe.sqlite3"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Observe database unavailable")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def day_bounds(day):
    left = datetime.combine(day, time.min, ZONE)
    return left, left + timedelta(days=1)


def _context(home):
    root = home / "cro-first-review"
    tracking = root / "tracking.json"
    config = json.loads(tracking.read_bytes()) if tracking.is_file() else {}
    activation = parse_time(config.get("activation"))
    smoke = config.get("verification_event")
    reviews = {}
    for path in sorted((root / "reviews").glob("*.json")):
        if path.is_symlink():
            continue
        for record in json.loads(path.read_bytes())["events"]:
            if (record.get("eligibility") in CANDIDATE_OUTCOMES
                    and parse_time(record.get("at")) is not None):
                reviews[record["observed_event_key"]] = record
    return activation, smoke, reviews


def _rows(db, query, parameters=()):
    for record in db.execute(query, parameters):
        yield dict(record) | {"at": parse_time(record["at"]), "data": json.loads(record["data"])}


def _sessions(rows):
    return {row["session"] for row in rows if row["session"]}


def _numeric_coverage(rows, name):
    values = [row["data"][name] for row in rows if row["data"].get(name) is not None]
    return dict(sum=sum(values) if values else None, with_value=len(values), eligible_records=len(rows))


def _review_summary(records, activation):
    statuses = Counter(record["eligibility"] for record in records)
    comparisons = []
    misses = 0
    for record in records:
        if record["eligibility"] not in VERIFIED_MISSES:
            continue
        comparison = record.get("equivalent_evidence_comparison")
        difference = comparison.get("byte_difference") if isinstance(comparison, dict) else None
        if type(difference) is not int or difference < 0:
            continue
        comparisons.append(difference)
        misses += (activation is not None and parse_time(record["at"]) >= activation
                   and record.get("policy_loaded_verified") is True and record.get("eligible_nonuse_verified") is True)
    return dict(reviewed_verdicts=dict(sorted(statuses.items())), verified_policy_misses=misses,
                evidence_equivalent_replays=len(comparisons),
                potential_replay_bytes=sum(comparisons) if comparisons else None)


def _version_counts(rows, field):
    return dict(sorted(Counter(row["data"].get(field) or "unknown" for row in rows).items()))


def _summarize(rows, left, right, context, complete_scopes, markers, threshold):
    activation, smoke, reviews = context
    cro = [r for r in rows if r["kind"] == "cro"]
    receipts = [r for r in cro if r["data"]["command"] == "read_receipt"]
    counts = invocation_summary(cro, smoke)
    purposes = {r["identity"]: classify(r["data"], r["identity"], smoke)[0] for r in cro}
    routine = [r for r in cro if purposes[r["identity"]] == "routine"]
    legacy = [r for r in cro if purposes[r["identity"]] == "unknown"]
    attribution = routine + legacy
    active = [r for r in attribution if r["data"]["exit"] == 0 and r["data"]["view"] in BOUNDED]
    active_sessions = _sessions(active)
    responses = [r for r in rows if r["kind"] == "response"]
    usage = [r for r in responses if r["data"].get("total_tokens") is not None]
    candidates = [r for r in rows if r["kind"] == "tool" and r["session"] and r["data"].get("operation")
                  and r["data"].get("status") == "success" and (r["data"].get("output_bytes") or 0) >= threshold]
    candidate_ids = {r["identity"] for r in candidates}
    reviewed = [r for r in reviews.values() if left <= parse_time(r["at"]) < right]
    sessions = _sessions(rows)
    coverage = {kind: {session for session in sessions if (kind, session) in markers
                       and markers[kind, session] < right} for kind in ("policy", "skill_listed", "skill_read")}
    policy_use = {r["session"] for r in active if ("policy", r["session"]) in markers
                  and markers["policy", r["session"]] <= r["at"]}
    reviewed_ids = {r["observed_event_key"] for r in reviewed}
    scoped = [r for r in attribution + receipts if r["data"].get("inspection") in complete_scopes]
    scoped.sort(key=lambda r: (r["at"], r["identity"]))
    return dict(
        observation_window=dict(start=left.isoformat(), end=right.isoformat()),
        observed_sessions=len(sessions), observed_workspace_groups=len({r["project"] for r in rows if r["project"]}),
        runtime_versions=_version_counts(responses, "runtime"),
        usage=totals([r["data"] for r in responses]),
        usage_coverage=dict(response_records=len(responses), sessions_with_usage=len(_sessions(usage)),
                            sessions_with_turns_without_usage=len(_sessions(r for r in rows if r["kind"] == "turn") - _sessions(usage)),
                            cumulative_only_sessions=len(_sessions(r for r in rows if r["kind"] == "cumulative_presence") - _sessions(usage))),
        adoption=dict(policy_present_sessions=len(coverage["policy"]),
                      policy_before_bounded_use_sessions=len(policy_use),
                      skill_listed_sessions=len(coverage["skill_listed"]),
                      skill_read_sessions=len(coverage["skill_read"]), skill_invoked=None,
                      routine_invocations=len(routine), routine_successes=sum(r["data"]["exit"] == 0 for r in routine),
                      routine_sessions=len(_sessions(routine)), bounded_success_sessions=len(active_sessions),
                      controlled_invocations=counts["controlled"], invocations_with_unknown_control_status=counts["unknown"],
                      eligible_opportunities=None, size_candidates=len(candidates),
                      necessary_full_inspections=sum(r["eligibility"] == "full_evidence" for r in reviewed),
                      candidate_denominator="captured successful read, list or search at or above configured byte threshold",
                      candidate_sessions=len(_sessions(candidates)),
                      candidates_without_bounded_use_in_window=sum(r["session"] not in active_sessions for r in candidates),
                      unreviewed_candidates=len(candidate_ids - reviewed_ids),
                      candidates_without_verified_eligibility=len(candidate_ids - {
                          r["observed_event_key"] for r in reviewed
                          if r["eligibility"] in VERIFIED_MISSES | {"full_evidence", "not_applicable"}}),
                      **_review_summary(reviewed, activation),
                      evidence_states=adoption_summary(reviewed,candidate_ids,counts["controlled"])),
        invocations=counts, context=context_summary(rows),
        orchestration={"advisory_recommendations":dict(Counter(r["data"].get("advisory_mode") or "unknown"
                                                               for r in routine if r["data"].get("command")=="route-advice")),
                       "effective_worker_settings":None,"accepted_or_rejected_requires_review":True},
        invocation_versions=_version_counts(attribution, "invocation_version"),
        collection_versions_for_invocations=_version_counts(attribution, "collector_version"),
        diagnostics=bound_coverage([r["data"] for r in attribution]),
        retrieval=dict(account(scoped), explicit_receipts=len(receipts),
                       scopes_crossing_window=len({r["data"]["inspection"] for r in routine + receipts
                                                   if r["data"].get("inspection") and r["data"]["inspection"] not in complete_scopes}),
                       token_savings=None, quota_savings=None),
        timing={name: _numeric_coverage(routine, name)
                for name in ("duration_ms", "shell_duration_ms", "observer_setup_ms")},
    )


def _deployment_at(history, bound):
    known = [entry for stamp, entry in history if stamp <= bound]
    return known[-1] if known else {"version": None, "at": None}


def evaluate(db, home, start, end):
    if not start < end or end - start > timedelta(days=366):
        raise ValueError("choose a positive observation window of at most 366 days")
    start, end = start.astimezone(ZONE), end.astimezone(ZONE)
    context = _context(home)
    activation = context[0]
    threshold = setting(db, "large_output_threshold", DEFAULT_THRESHOLD)
    history = sorted(((stamp, entry) for entry in setting(db, "deployment_history", [])
                      if (stamp := parse_time(entry.get("at"))) is not None), key=lambda pair: pair[0])
    selects = "SELECT identity,at,session,project,turn,kind,data FROM events"
    records = [r for r in _rows(db, selects + " WHERE day BETWEEN ? AND ? ORDER BY at,identity",
                                (start.date().isoformat(), end.date().isoformat()))
               if start <= r["at"] < end]
    record_times = [r["at"] for r in records]
    markers = {}
    for row in _rows(db, selects + " WHERE kind IN ('policy','skill_listed','skill_read') AND day<=? ORDER BY at,identity",
                     (end.date().isoformat(),)):
        markers.setdefault((row["kind"], row["session"]), row["at"])
    scopes = {}
    for row in _rows(db, selects + " WHERE kind='cro' AND json_extract(data,'$.inspection') IS NOT NULL ORDER BY at,identity"):
        scope = row["data"]["inspection"]
        first, _, controlled = scopes.get(scope, (row["at"], row["at"], False))
        scopes[scope] = (first, row["at"], controlled or classify(row["data"], row["identity"], context[1])[0] == "controlled")

    uncontrolled_scopes = {scope: (first, last) for scope, (first, last, test) in scopes.items() if not test}

    def section(left, right, subset):
        eligible = {scope for scope, (first, last) in uncontrolled_scopes.items() if left <= first <= last < right}
        return _summarize(subset, left, right, context, eligible, markers, threshold)

    deploy_cuts = {stamp for stamp, _ in history if start < stamp < end}
    attempts = [dict(at=row["at"], candidate=row["candidate"], phase=row["phase"])
                for row in setting(db,"deployment_attempts",[])
                if (stamp := parse_time(row.get("at"))) is not None and start <= stamp < end]
    policy_cuts = {activation} if activation is not None and start < activation < end else set()
    days = {day_bounds(start.date() + timedelta(days=n))[0] for n in range(1, (end.date() - start.date()).days + 1)}
    boundaries = sorted({start, end} | deploy_cuts | policy_cuts | {day for day in days if start < day < end})
    periods = []
    membership = Counter()
    boundary_membership = Counter()
    deployment_sessions = {}
    deployment_records = Counter()
    for left, right in zip(boundaries, boundaries[1:]):
        subset = records[bisect_left(record_times, left):bisect_left(record_times, right)]
        seen = _sessions(subset)
        membership.update(seen)
        deployment = _deployment_at(history, left)
        version = deployment["version"] or "unknown"
        deployment_sessions.setdefault(version, set()).update(seen)
        deployment_records[version] += len(subset)
        if activation is None:
            policy = deployment.get("policy_revision")
        else:
            policy = POLICY_REVISION if left >= activation else "pre_cro_first"
        periods.append(section(left, right, subset) | {"deployment_version": deployment["version"],
                        "deployment_timestamp": deployment["at"], "policy_revision": policy})
    changes = sorted({start, end} | deploy_cuts | policy_cuts)
    for left, right in zip(changes, changes[1:]):
        boundary_membership.update(_sessions(records[bisect_left(record_times, left):bisect_left(record_times, right)]))
    deployment_rollup = {version: dict(observed_sessions=len(deployment_sessions[version]), observed_records=number)
                         for version, number in sorted(deployment_records.items())}
    return dict(evaluation_schema=EVALUATION_SCHEMA, telemetry_schema=SCHEMA, benchmark_version=BENCHMARK_VERSION,
                report_processor_version=VERSION, report_basis="derived_from_retained_evidence",
                threshold_bytes=threshold, policy_activation=activation.isoformat() if activation else None,
                cumulative=section(start, end, records), periods=periods,
                deployment_rollup=deployment_rollup, deployment_attempts=attempts,
                evolution=evidence_summary(db,start,end),
                sessions_crossing_period_boundaries=sum(n > 1 for n in membership.values()),
                sessions_crossing_deployment_or_policy_boundaries=sum(n > 1 for n in boundary_membership.values()),
                historical_completeness=None,
                interpretation="Workload, coverage and cache differences affect comparisons. Bytes do not establish token or quota savings.")


def learning(db, home, day):
    start, end = day_bounds(day)
    evidence = evaluate(db, home, start, end)
    date_key = day.isoformat()
    triage = [r for r in backlog(db, date_key) if r["last_seen"] == date_key]
    knowledge = daily_knowledge(db, date_key)
    lessons = [r for r in list_records(db, day=date_key) if r.get("lesson")]
    priorities = sorted(
        (r for r in lessons if r["status"] in ("confirmed", "investigating", "owner_review")),
        key=lambda r: (r["verification"] != "owner_verified",
                       -r["lesson"]["priority"]["impact"], -r["recurrence"],
                       r["lesson"]["priority"]["risk"], r["lesson"]["priority"]["effort"], r["id"]))
    summary=evidence["cumulative"]
    opportunity=summary["adoption"]["evidence_states"]
    suggestions=[]
    if opportunity["unreviewed_candidates"]:
        suggestions.append(dict(evidence="unreviewed_size_candidates",capability="retrieval",
                                count=opportunity["unreviewed_candidates"],potential_benefit="unknown",
                                risk="reduced_required_evidence",validation="matched_complete_chain"))
    if summary["context"]["repeated_signatures_30min"]:
        suggestions.append(dict(evidence="post_compaction_reread_signatures",capability="context",
                                count=summary["context"]["repeated_signatures_30min"],potential_benefit="unknown",
                                risk="stale_or_inaccessible_checkpoint",validation="verify_source_and_recoverability"))
    return dict(evidence, day=date_key, native_findings=triage, knowledge=knowledge, suggestion_candidates=suggestions,
                durable_lessons=lessons, prioritized_lessons=[r["id"] for r in priorities],
                effectiveness=dict(comparable_inspections=evidence["cumulative"]["retrieval"]["comparable_inspections"],
                                   release_effect_attribution=None),
                regression_risks=[r["id"] for r in lessons if r["kind"] == "runtime_limitation"
                                  and r["status"] in ("confirmed", "investigating")],
                coverage_gaps=["unknown eligible-session universe", "instruction and skill evidence is partial",
                               "unrecorded fallback and host token effects are unknown"])


def publish_learning(home, result):
    scope = result["cumulative"]
    adoption, retrieval = scope["adoption"], scope["retrieval"]
    tally = result["knowledge"]
    states=adoption["evidence_states"]["states"]
    route=sum(scope["orchestration"]["advisory_recommendations"].values())
    proposals=result["suggestion_candidates"]
    day = result["day"]
    title = f"# CRO daily learning · {day} (Asia/Saigon)"
    lines = [title, "", f"{scope['observed_sessions']} observed sessions, "
             f"{adoption['routine_invocations']} recorded routine CRO calls and {adoption['controlled_invocations']} controlled.",
             f"{adoption['policy_before_bounded_use_sessions']} sessions had recorded policy before successful bounded use.",
             f"{adoption['size_candidates']} size candidates, {adoption['verified_policy_misses']} verified missed.",
             f"{states['verified_cro_adoption']} reviewed CRO optimizations, "
             f"{states['verified_equivalent_non_cro']} equivalent alternatives, {states['full_evidence']} required full evidence, "
             f"and {states['capability_limitation']} capability limitations.",
             f"{route} recorded routing recommendations. Effective worker settings remain unknown.",
             f"{retrieval['comparable_inspections']} comparable inspections. Retrieval-byte difference "
             f"{retrieval['byte_difference'] if retrieval['byte_difference'] is not None else 'unknown'}.",
             f"{len(tally['new'])} new and {len(tally['recurring'])} recurring knowledge records. "
             f"{len(tally['resolved'])} newly resolved.", "", *result["coverage_gaps"], ""]
    lines.extend(f"- Review {row['count']} {row['evidence'].replace('_',' ')} using "
                 f"{row['validation'].replace('_',' ')}." for row in proposals)
    folder = private_directory(home / "reports" / "learning")
    base = folder / f"{day}.json"
    if base.is_file() and json.loads(base.read_bytes()).get("report_processor_version") != VERSION:
        folder = private_directory(folder / VERSION)
    atomic_write(folder / f"{day}.json", (json.dumps(result, indent=2) + "\n").encode())
    atomic_write(folder / f"{day}.md", "\n".join(lines).encode())
