"""Read-only, metadata-only reporting for dedicated CRO orchestration stores."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import json
from pathlib import Path
import sqlite3

from cro_cee_outbox import KEY


def _read(directory, filename, sql, params=()):
    path = Path(directory) / filename
    if path.is_symlink() or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        return dict(db.execute(sql, params).fetchall())


def report(execution_store, outbox, workspace, *, cohort):
    if not isinstance(workspace, str) or not KEY.fullmatch(workspace) or cohort != "controlled":
        raise ValueError("controlled report requires one workspace identifier")
    executions = _read(execution_store, "execution.sqlite", """
        SELECT state, count(*) FROM execution_events AS event
        JOIN (SELECT max(seq) AS latest FROM execution_events GROUP BY execution) AS current
          ON event.seq = current.latest GROUP BY state
    """)
    delivery = _read(outbox, "outbox.sqlite", """
        SELECT coalesce(receipt.status, 'pending'), count(*)
        FROM pending_evidence AS evidence
        LEFT JOIN delivery_receipts AS receipt USING (digest)
        WHERE evidence.workspace=? GROUP BY coalesce(receipt.status, 'pending')
    """, (workspace,))
    return {"schema": 1, "cohort": cohort, "execution_latest_states_in_store": executions,
            "workspace": workspace, "cee_delivery": delivery,
            "live_activation": None, "execution_chain_resources": None}


def production_snapshot(home, *, day=None):
    """Collect point-in-time aggregates only from the reserved production directory."""
    directory = Path(home) / "orchestration-production"
    if directory.is_symlink():
        return {"schema": 1, "coverage": "unavailable", "reason": "unsafe_source"}
    queries = {
        "lifecycle": ("lifecycle.sqlite", "SELECT event,count(*) FROM lifecycle_events GROUP BY event"),
        "execution_attempts": ("execution.sqlite", """
            SELECT state,count(*) FROM execution_events AS event
            JOIN (SELECT max(seq) AS latest FROM execution_events GROUP BY execution) selected
              ON event.seq=selected.latest GROUP BY state
        """),
        "cee_delivery": ("outbox.sqlite", """
            SELECT coalesce(receipt.status,'pending'),count(*) FROM pending_evidence AS evidence
            LEFT JOIN delivery_receipts AS receipt USING(digest) GROUP BY coalesce(receipt.status,'pending')
        """),
    }
    aggregates = {}
    for key, (filename, query) in queries.items():
        try:
            aggregates[key] = _read(directory, filename, query)
        except (OSError, sqlite3.Error):
            aggregates[key] = None
    activity = None
    if day is not None:
        zone = ZoneInfo("Asia/Saigon")
        start = datetime.combine(date.fromisoformat(day), time.min, zone)
        bounds = tuple(value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                       for value in (start, start + timedelta(days=1)))
        try:
            activity = _read(directory, "lifecycle.sqlite", """
                SELECT event,count(*) FROM lifecycle_events
                WHERE recorded_at>=? AND recorded_at<? GROUP BY event
            """, bounds)
        except (OSError, sqlite3.Error):
            pass
    return {"schema": 2, "cohort": "production", "period": "cumulative_as_of_generation",
            "coverage": "available_sources_only" if any(v is not None for v in aggregates.values()) else "unavailable",
            **aggregates, "daily_activity": {"day": day, "basis": "local_intake_time",
                                            "lifecycle": activity, "execution_attempts": None, "cee_delivery": None},
            "execution_chain_resources": None, "feature_activation": None}


def observation_window(day):
    start = datetime.combine(date.fromisoformat(day), time.min, ZoneInfo("Asia/Saigon"))
    return start, start + timedelta(days=1)


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("report bound needs an explicit timezone")
    instant = value.astimezone(timezone.utc)
    if instant.microsecond:
        instant = instant.replace(microsecond=0) + timedelta(seconds=1)
    return instant.strftime("%Y-%m-%d %H:%M:%S")


def _table_columns(db, table):
    # All names come from the report's fixed internal source map.
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _activity(db, table, column, bounds):
    if "recorded_at" not in _table_columns(db, table):
        return None
    return dict(db.execute(
        f"""SELECT {column}, count(*) FROM {table}
            WHERE recorded_at>=? AND recorded_at<? GROUP BY {column}""", bounds,
    ))


def _untimed(db, table):
    columns = _table_columns(db, table)
    if not columns:
        return None
    where = "WHERE recorded_at IS NULL" if "recorded_at" in columns else ""
    return db.execute(f"SELECT count(*) FROM {table} {where}").fetchone()[0]


def _window_execution(db, bounds):
    states = _activity(db, "execution_events", "state", bounds)
    if states is None:
        return None
    result = {"stages": states, "legacy_untimed_rows": _untimed(db, "execution_events"),
              "attempts": {}, "adapters": {}, "attribution_coverage": {}, "usage": {},
              "followups": None, "compaction_stages_by_basis": None, "complete_chain_usage": None,
              "safe_deferred_by_reason": _activity(db, "compaction_advice", "reason", bounds)}
    result["attempts"] = dict(db.execute("""
        SELECT current.state,count(*) FROM execution_events current
        JOIN (SELECT execution,max(seq) AS seq FROM execution_events
              WHERE recorded_at>=? AND recorded_at<? GROUP BY execution) selected USING(seq)
        GROUP BY current.state
    """, bounds))
    # Usage is emitted on one dispatch-result transition. Keep worker amounts
    # disjoint from Observe responses and leave incomplete chain totals unknown.
    rows = db.execute("""
        SELECT metadata FROM execution_events
        WHERE recorded_at>=? AND recorded_at<? AND json_valid(metadata)
          AND json_type(metadata,'$.adapter') IS NOT NULL
    """, bounds)
    aliases = {"input_tokens": ("input_tokens", "inputTokens"),
               "cached_input_tokens": ("cached_input_tokens", "cachedInputTokens"),
               "output_tokens": ("output_tokens", "outputTokens")}
    stats = {key: {"known": None, "measured": 0, "missing": 0, "conflicting": 0}
             for key in (*aliases, "uncached_input_tokens", "duration_ms")}
    adapters, attribution = Counter(), Counter()
    setting_counts = defaultdict(Counter)

    def measure(key, values):
        metric = stats[key]
        if not values:
            metric["missing"] += 1
        elif len(set(values)) != 1:
            metric["conflicting"] += 1
        else:
            metric["known"] = (metric["known"] or 0) + values[0]
            metric["measured"] += 1

    for (encoded,) in rows:
        data = json.loads(encoded)
        adapters[data.get("adapter") or "unknown"] += 1
        for field in ("requested", "configured", "effective"):
            settings = data.get(field)
            for field_name in ("model", "reasoning"):
                value = settings.get(field_name) if isinstance(settings, dict) else None
                if isinstance(value, str) and KEY.fullmatch(value):
                    key = f"{field}_{field_name}"
                    attribution[key] += 1
                    setting_counts[key][value] += 1
        usage = data.get("usage") or {}
        counters = {}
        for key, variants in aliases.items():
            values = [usage[name] for name in variants if type(usage.get(name)) is int and usage[name] >= 0]
            measure(key, values)
            if values and len(set(values)) == 1:
                counters[key] = values[0]
        cached, input_tokens = counters.get("cached_input_tokens"), counters.get("input_tokens")
        measure("uncached_input_tokens", [input_tokens - cached]
                if input_tokens is not None and cached is not None and input_tokens >= cached else [])
        duration = data.get("duration_ms")
        measure("duration_ms", [duration] if type(duration) in (int, float) and 0 <= duration < float("inf") else [])
    result["attribution_coverage"] = {
        "result_records": sum(adapters.values()),
        **{f"{field}_{setting}": attribution[f"{field}_{setting}"]
           for field in ("requested", "configured", "effective") for setting in ("model", "reasoning")},
    }
    result["settings_counts"] = {key: dict(counts) for key, counts in setting_counts.items()}
    result["adapters"] = dict(adapters)
    result["usage"] = stats
    if "recorded_at" in _table_columns(db, "execution_chains"):
        result["followups"] = dict(db.execute("""
            SELECT CASE WHEN json_valid(settings) AND json_extract(settings,'$.kind') IN ('fallback','escalation')
                        THEN json_extract(settings,'$.kind') ELSE 'unknown' END, count(*)
            FROM execution_chains WHERE recorded_at>=? AND recorded_at<? GROUP BY 1
        """, bounds))
    if "recorded_at" in _table_columns(db, "compaction_events"):
        result["compaction_stages_by_basis"] = {}
        for basis, state, count in db.execute("""
            SELECT CASE WHEN json_valid(metadata) AND json_extract(metadata,'$.basis') IN ('controlled','observed')
                        THEN json_extract(metadata,'$.basis') ELSE 'unknown' END,state,count(*)
            FROM compaction_events WHERE recorded_at>=? AND recorded_at<? GROUP BY 1,2
        """, bounds):
            result["compaction_stages_by_basis"].setdefault(basis, {})[state] = count
    result["complete_chain_usage"] = _chain_resources(db, bounds)
    return result



def _chain_resources(db, bounds):
    """Sum disjoint measured attempts for chains wholly contained in the window."""
    if "recorded_at" not in _table_columns(db, "execution_chains"):
        return None
    rows = db.execute("""
        WITH links AS (
            SELECT execution,chain FROM execution_chains
            UNION SELECT chain,chain FROM execution_chains
        ), in_scope AS (
            SELECT DISTINCT chain FROM links JOIN execution_events USING(execution)
            WHERE recorded_at>=? AND recorded_at<?
            UNION SELECT DISTINCT chain FROM execution_chains WHERE recorded_at>=? AND recorded_at<?
        )
        SELECT links.chain,links.execution,event.state,event.metadata,event.recorded_at
        FROM in_scope JOIN links USING(chain) LEFT JOIN execution_events event USING(execution)
        ORDER BY links.chain,links.execution,event.seq
    """, (*bounds, *bounds))
    known = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    measured = 0
    chains = defaultdict(dict)
    for chain, attempt, state, metadata, at in rows:
        member = chains[chain].setdefault(attempt, {"contained": True, "usage": None, "state": None})
        member["contained"] &= at is not None and bounds[0] <= at < bounds[1]
        member["state"] = state
        data = json.loads(metadata or "{}")
        if isinstance(data.get("usage"), dict):
            member["usage"] = data["usage"]
    counters = (("input_tokens", "inputTokens"), ("cached_input_tokens", "cachedInputTokens"),
                ("output_tokens", "outputTokens"))

    def usage_counts(usage):
        result = {}
        for key, alternative in counters:
            values = [usage[name] for name in (key, alternative) if name in usage]
            if (not values or any(type(value) is not int or value < 0 for value in values)
                    or len(set(values)) != 1):
                return None
            result[key] = values[0]
        return result if result["cached_input_tokens"] <= result["input_tokens"] else None

    terminal = {"VERIFIED", "QUALITY_REJECTED", "SETTINGS_UNVERIFIED", "SETTINGS_MISMATCH"}
    for attempts in chains.values():
        if not all(row["contained"] and row["state"] in terminal and row["usage"] is not None
                   for row in attempts.values()):
            continue
        subtotals = [usage_counts(row["usage"]) for row in attempts.values()]
        if any(total is None for total in subtotals):
            continue
        measured += 1
        for key in known:
            known[key] += sum(total[key] for total in subtotals)
    return {"explicit_chains_with_activity": len(chains), "fully_measured_contained_chains": measured,
            "incomplete_or_cross_window_chains": len(chains) - measured,
            "known_worker_subtotal": known | {"uncached_input_tokens": known["input_tokens"] - known["cached_input_tokens"]}
            if measured else None}

def _window_exchange(db, bounds):
    def grouped(table, cohort_column, join=""):
        if "recorded_at" not in _table_columns(db, table):
            return None
        return dict(db.execute(f"""
            SELECT {cohort_column},count(*) FROM {table} item {join}
            WHERE item.recorded_at>=? AND item.recorded_at<? GROUP BY 1
        """, bounds))

    cohort = """CASE WHEN json_valid(e.payload) AND json_extract(e.payload,'$.basis')
                      IN ('observed','controlled','historical','synthetic')
                     THEN json_extract(e.payload,'$.basis') ELSE 'unknown' END"""
    # Each result is a single local outbox decision, not a counted network send.
    queued = cohort.replace("e.payload", "item.payload")
    result = {"queued_by_cohort": grouped("pending_evidence", queued),
              "decisions_by_cohort": None,
              "retry_records_last_updated": None, "total_send_attempts": None,
              "duplicate_delivery_count": None, "independently_authenticated_portable_acks": None,
              "available_lessons": None, "confirmed_adoption": None,
              "advisory_checks_by_cohort": None,
              "unrepresented_cee_fields": ["requested_settings", "configured_settings",
                                             "verified_reasoning", "escalation_and_fallback_lineage"]}
    if "recorded_at" in _table_columns(db, "delivery_receipts"):
        result["decisions_by_cohort"] = {}
        for basis, status, count in db.execute(f"""
            SELECT {cohort},r.status,count(*) FROM delivery_receipts r
            LEFT JOIN pending_evidence e USING(digest)
            WHERE r.recorded_at>=? AND r.recorded_at<? GROUP BY 1,2
        """, bounds):
            result["decisions_by_cohort"].setdefault(basis, {})[status] = count
    if "recorded_at" in _table_columns(db, "delivery_retry"):
        result["retry_records_last_updated"] = db.execute(
            "SELECT count(*) FROM delivery_retry WHERE recorded_at>=? AND recorded_at<?", bounds,
        ).fetchone()[0]
    if "recorded_at" in _table_columns(db, "advisory_observations"):
        result["advisory_checks_by_cohort"] = {}
        for cohort, status, count in db.execute("""
            SELECT basis,status,count(*) FROM advisory_observations
            WHERE recorded_at>=? AND recorded_at<? GROUP BY basis,status
        """, bounds):
            result["advisory_checks_by_cohort"].setdefault(cohort, {})[status] = count
    result["complete_local_days_activity"] = None
    if _table_columns(db, "exchange_activity"):
        zone = ZoneInfo("Asia/Saigon")
        left, right = (datetime.fromisoformat(bound).replace(tzinfo=timezone.utc).astimezone(zone)
                       for bound in bounds)
        first = left.date() + timedelta(days=left.time() != time.min)
        last = right.date()
        result["complete_local_days_activity"] = {"from": first.isoformat(), "to_exclusive": last.isoformat(),
                                                  "by_cohort": None}
        if first < last:
            grouped = {}
            for cohort, event, count in db.execute("""
                SELECT basis,event,sum(count) FROM exchange_activity WHERE day>=? AND day<? GROUP BY basis,event
            """, (first.isoformat(), last.isoformat())):
                grouped.setdefault(cohort, {})[event] = count
            result["complete_local_days_activity"]["by_cohort"] = grouped
    return result


def window_snapshot(home, start, end):
    """Use local intake time and stable tables, with source loss isolated."""
    left, right = _utc(start), _utc(end)
    if end <= start or end - start > timedelta(days=366):
        raise ValueError("expected a positive reporting window up to 366 days")
    root = Path(home) / "orchestration-production"
    output = {"schema": 1, "basis": "local_intake_time", "start": start.isoformat(),
              "end_exclusive": end.isoformat(), "sources": {},
              "execution": None, "cee": None, "safe_deferred_decisions": None,
              "activation_states": {"adaptive_compaction": "SAFE_DEFERRED",
                                    "worker_dispatch": "unknown", "cee_adoption": "unknown"}}
    for name, file, read in (("execution", "execution.sqlite", _window_execution),
                             ("cee", "outbox.sqlite", _window_exchange)):
        path = root / file
        if root.is_symlink() or path.is_symlink():
            output["sources"][name] = "unsafe_source"
            continue
        if not path.is_file():
            output["sources"][name] = "unavailable"
            continue
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                output[name] = read(db, (left, right))
            output["sources"][name] = "available" if output[name] is not None else "legacy_untimed"
            if name == "execution" and output[name] is not None:
                output["safe_deferred_decisions"] = output[name]["safe_deferred_by_reason"]
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            output["sources"][name] = "unavailable"
    return output



def window_markdown(window):
    """Render the same counts carried by the JSON window, using no local identifiers."""
    def counts(value):
        if value is None:
            return "unavailable"
        return ", ".join(f"{key} {count}" for key, count in sorted(value.items())) or "none recorded"

    execution, cee = window.get("execution") or {}, window.get("cee") or {}
    delivery = cee.get("decisions_by_cohort")
    delivery_display = ("unavailable" if delivery is None else
                        "; ".join(f"{key} ({counts(value)})" for key, value in sorted(delivery.items())) or "none recorded")
    return [
        "## Orchestration and exchange", "",
        f"- Time window: {window['start']} through {window['end_exclusive']} (exclusive).",
        f"- Latest attempt states in window: {counts(execution.get('attempts'))}.",
        f"- Follow-up reservations: {counts(execution.get('followups'))}.",
        f"- SAFE_DEFERRED decisions: {counts(window.get('safe_deferred_decisions'))}.",
        f"- CEE evidence queued: {counts(cee.get('queued_by_cohort'))}.",
        f"- Local CEE delivery decisions by cohort: {delivery_display}.",
        f"- Fully measured execution chains: {(execution.get('complete_chain_usage') or {}).get('fully_measured_contained_chains', 'unavailable')}.",
        "- Worker usage is a separate subtotal from observed response usage. Lesson adoption requires separate evidence.",
        "",
    ]

def inspect_chain(home, chain, *, limit=40):
    """Bounded, read-only transition diagnostic for one opaque execution chain."""
    if not isinstance(chain, str) or not KEY.fullmatch(chain) or type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("choose an opaque execution ID and a limit between 1 and 128")
    root = Path(home) / "orchestration-production"
    path = root / "execution.sqlite"
    if root.is_symlink() or path.is_symlink() or not path.is_file():
        return {"status": "unavailable", "transitions": None}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        columns = _table_columns(db, "execution_events")
        if not columns:
            return {"status": "unavailable", "transitions": None}
        timestamp = "recorded_at" if "recorded_at" in columns else "NULL"
        linked = "OR execution IN (SELECT execution FROM execution_chains WHERE chain=?)" \
            if _table_columns(db, "execution_chains") else ""
        parameters = (chain, chain, limit + 1) if linked else (chain, limit + 1)
        rows = db.execute(f"""
            SELECT execution,state,{timestamp}
            FROM execution_events WHERE execution=? {linked} ORDER BY seq LIMIT ?
        """, parameters).fetchall()
    return {"status": "observed" if rows else "unavailable", "chain": chain, "truncated": len(rows) > limit,
            "transitions": [{"execution": execution, "state": state,
                             "recorded_at_utc": at} for execution, state, at in rows[:limit]]}
