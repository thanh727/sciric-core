"""CRO Observe service. Background collection and local reporting only."""

import argparse
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
from time import perf_counter, process_time, time
import uuid

from cro_orchestration_report import (inspect_chain, observation_window, production_snapshot,
                                      window_markdown, window_snapshot)
from cro_lifecycle_reconcile import coverage as lifecycle_coverage, drain_hooks
from cro_lifecycle_health import deployment as lifecycle_deployment, publish as publish_lifecycle_health
from cro_observe_ingest import ingest, number
from cro_evolution import ensure, record_evidence
from cro_learning import _context, evaluate, learning, publish_learning, snapshot
from cro_knowledge import STATES, create, list_records, transition
from cro_observe_report import CATEGORIES, FINDING_STATUSES, RULES, backlog, daily, export, markdown, publish
from cro_reports import read_json
from cro_retrieval import DEFAULT_THRESHOLD, SHA, account, inspection_metadata, label, source_digest
from cro_observe_store import (DEFAULT_RETENTION, SCHEMA, ZONE, atomic_write, connect, cro_identity, encode, health, insert_cro, parse_time,
                               private_directory, pseudonym, secret, setting, set_setting, default_home)

from cro_version import VERSION, retrieval_cap
from cro_platform import exclusive_lock

ADAPTER_REVISION = 3


@contextmanager
def collection_lock(home):
    private_directory(home)
    with exclusive_lock(home / "collector.lock"):
        yield


def max_rss():
    if os.name == "nt":
        import win32api
        import win32process

        return win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())["PeakWorkingSetSize"]
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _prune(db, home, cutoff):
    for table, column in (("events", "day"), ("lifecycle_evidence", "day"), ("cursors", "touched"), ("dirty_days", "day"), ("findings", "day")):
        db.execute(f"DELETE FROM {table} WHERE {column} < ?", (cutoff,))
    folder = home / "reports"
    if folder.is_dir() and not folder.is_symlink():
        for path in folder.iterdir():
            if (path.suffix in (".json", ".md") and len(path.stem) == 10
                    and path.stem[:4].isdigit() and path.stem < cutoff):
                path.unlink(missing_ok=True)


def _daily_report(db, home, day, *, update=False, control=None):
    result = daily(db, day, update=update, control=control)
    result["orchestration"] = production_snapshot(home, day=day)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='lifecycle_evidence'").fetchone():
        result["orchestration"]["lifecycle_coverage"] = lifecycle_coverage(db, day=day)
    else:
        result["orchestration"]["lifecycle_coverage"] = None
    result["orchestration"]["windowed"] = window_snapshot(home, *observation_window(day))
    return result


def tick(home, codex, *, now=None, backfill=1, budget=None, force=False):
    candidate_state(home)
    if not force and not (home / "enabled").is_file():
        return {"status": "disabled"}
    with collection_lock(home):
        try:
            return collect_locked(home, codex, now=now, backfill=backfill, budget=budget, force=force)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            if not force:
                with suppress(OSError, ValueError, KeyError, TypeError):
                    version, phase, attempt = lifecycle_deployment(home)
                    if version == VERSION and phase in ("pending", "active"):
                        publish_lifecycle_health(home, attempt, time(), {"status": "error"}, atomic_write)
            raise


def collect_locked(home, codex, *, now, backfill, budget, force):
    now = (now or datetime.now(ZONE)).astimezone(ZONE)
    today = now.date()
    start = perf_counter()
    cpu = process_time()
    with connect(home) as db:
        lifecycle_attempt = None
        with suppress(OSError, ValueError, KeyError, TypeError):
            version, phase, attempt = lifecycle_deployment(home)
            if version == VERSION and phase in ("pending", "active"):
                lifecycle_attempt = attempt
        first = date.fromisoformat(setting(db, "first_day", (today - timedelta(days=backfill)).isoformat()))
        retention = setting(db, "retention_days", DEFAULT_RETENTION)
        cutoff = today - timedelta(days=retention)
        minimum = max(first, cutoff)
        with db:
            set_setting(db, "first_day", first.isoformat())
            if setting(db, "resource_schema") is None:
                set_setting(db, "resource_schema", 1)
            if setting(db,"evolution_schema") is None:
                ensure(db)
                set_setting(db,"evolution_schema",1)
            if setting(db, "adapter_revision") != ADAPTER_REVISION:
                db.execute("DELETE FROM cursors")
                set_setting(db, "adapter_revision", ADAPTER_REVISION)
            _prune(db, home, cutoff.isoformat())
        db.execute("PRAGMA incremental_vacuum(64)")
        kwargs = {} if budget is None else {"budget": budget}
        metrics = ingest(db, codex, secret(home), minimum, today, **kwargs)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                lifecycle_ingest = drain_hooks(db, home / "orchestration-production", minimum_day=cutoff.isoformat())
        except (OSError, sqlite3.Error):
            lifecycle_ingest = {"state": "temporarily_unavailable", "processed": 0}
        metrics["lifecycle_ingest"] = lifecycle_ingest
        before_reports = perf_counter()
        last = date.fromisoformat(setting(db, "last_report", (minimum - timedelta(days=1)).isoformat()))
        latest = today - timedelta(days=1 if (now.hour, now.minute) >= (0, 5) else 2)
        dirty = db.execute("SELECT day FROM dirty_days WHERE day<=? ORDER BY day LIMIT 1", (latest.isoformat(),)).fetchone()
        next_day = max(minimum, last + timedelta(days=1))
        if dirty:
            next_day = min(next_day, max(minimum, date.fromisoformat(dirty["day"])))
        generated = 0
        tracking = home / "cro-first-review/tracking.json"
        try:
            control = json.loads(tracking.read_bytes()).get("verification_event") if tracking.is_file() else None
        except (OSError, ValueError, AttributeError):
            control = None
        if not metrics["reached_budget"] and metrics["file_failures"] == 0:
            while next_day <= latest:
                day = next_day.isoformat()
                # Serialize the read, finding update, and acknowledgement with
                # CRO invocation inserts, so a late event cannot lose a refresh.
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    result = _daily_report(db, home, day, update=True, control=control)
                    publish(home, result)
                    db.execute("DELETE FROM dirty_days WHERE day=?", (day,))
                    set_setting(db, "last_report", max(next_day, last).isoformat())
                    pending = set(setting(db, "learning_pending", [])) | {day}
                    set_setting(db, "learning_pending", sorted(pending))
                next_day += timedelta(days=1)
                generated += 1
        learning_generated = 0
        pending = setting(db, "learning_pending", [])
        if pending:
            remaining = []
            for day in pending:
                if day < cutoff.isoformat():
                    continue
                try:
                    with snapshot(home) as view:
                        result = learning(view, home, date.fromisoformat(day))
                        publish_learning(home, result)
                    learning_generated += 1
                except (OSError, sqlite3.Error, ValueError, TypeError, KeyError) as exc:
                    remaining.append(day)
                    health(home, "learning", exc)
            with db:
                set_setting(db, "learning_pending", remaining)
        metrics.update(status="ok", reports_generated=generated, learning_reports_generated=learning_generated,
                       learning_reports_pending=len(setting(db, "learning_pending", [])), last_tick=now.isoformat(),
                       collector_version=VERSION,
                       wall_ms=round((perf_counter() - start) * 1000, 3),
                       cpu_ms=round((process_time() - cpu) * 1000, 3),
                       report_ms=round((perf_counter() - before_reports) * 1000, 3),
                       max_rss_raw=max_rss(),
                       storage_bytes=sum(path.stat().st_size for path in home.glob("observe.sqlite3*")))
        with db:
            set_setting(db, "last_scan", metrics)
        if lifecycle_attempt is not None and not force:
            try:
                publish_lifecycle_health(home, lifecycle_attempt, time(), metrics, atomic_write)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                health(home, "lifecycle_health", exc)
    return metrics


def _uuid(value):
    try:
        return str(uuid.UUID(value)) if value else None
    except (AttributeError, ValueError, TypeError):
        return None


def candidate_state(home):
    manifest = home / "deployment.json"
    if manifest.is_file() and json.loads(manifest.read_bytes()).get("version") != VERSION:
        raise ValueError("use the installed CRO version or an isolated Observe state")


def record_invocation(args, rendered, result, elapsed, exit_code):
    """Best-effort local telemetry with no stdout/stderr and a short lock timeout."""
    home = default_home()
    if not (home / "enabled").is_file():
        return
    candidate_state(home)
    try:
        observed_at = perf_counter()
        key = secret(private_directory(home))
        raw_thread = _uuid(os.environ.get("CODEX_THREAD_ID"))
        path = getattr(args, "path", None)
        source = result.get("source_sha256") or None
        size = number(result.get("input_bytes"))
        inspection = getattr(args, "inspection", None)
        if inspection and source is None:
            with suppress(OSError, ValueError):
                size, source = source_digest(path)
        view = {"json-select": "projection", "compact": "index"}.get(args.action, "report")
        if args.action == "compact" and args.lines:
            view = "lines"
        if args.action == "profile" and args.summary:
            view = "summary"
        at = datetime.now(ZONE)
        identity = cro_identity(key, raw_thread, os.environ.get("CODEX_TOOL_CALL_ID"))
        selections = (getattr(args, "pointer", None) or getattr(args, "lines", None) or [view])
        scoped = inspection_metadata(key, pseudonym, inspection=inspection, session=raw_thread,
                                     cwd=os.getcwd(), path=str(path), selectors=selections,
                                     complete=exit_code == 0 and getattr(args, "inspection_complete", False))
        with connect(home, timeout=0.015) as db, db:
            insert_cro(db, identity or uuid.uuid4().hex, at, pseudonym(key, "session", raw_thread),
                       pseudonym(key, "project", os.getcwd()),
                       dict(command=args.action, view=view, source=pseudonym(key, "source", source),
                            source_bytes=size, output_bytes=len(rendered.encode("utf-8")),
                            duration_ms=round(elapsed * 1000, 3),
                            observer_setup_ms=round((perf_counter() - observed_at) * 1000, 3),
                            exit=exit_code, evidence="direct", invocation_version=VERSION, version_basis="direct",
                            invocation_class="controlled" if getattr(args, "controlled", False) else "routine",
                            output_cap=retrieval_cap(view, getattr(args, "max_bytes", None)),
                            diagnostic=result.get("diagnostic"),
                            advisory_mode=result.get("execution_mode") if args.action=="route-advice"
                            and result.get("execution_mode") in ("LOCAL","IN_PLACE","DELEGATE","ESCALATE","BLOCKED") else None,
                            effective_worker=None) | scoped)
    except (sqlite3.Error, OSError, ValueError) as exc:
        health(home, "observation", exc)


def record_read(home, path, inspection, seen_hash, seen_bytes, complete, shell_ms=None):
    """An explicit full-file read receipt bound to independently measured bytes."""
    candidate_state(home)
    started = perf_counter()
    size, digest = source_digest(path)
    if seen_hash != digest or seen_bytes != size:
        raise ValueError("read receipt does not match current source version and byte count")
    key = secret(private_directory(home))
    raw_thread = _uuid(os.environ.get("CODEX_THREAD_ID"))
    scope = inspection_metadata(key, pseudonym, inspection=inspection, session=raw_thread,
                                cwd=os.getcwd(), path=str(path), selectors=["full"], complete=complete)
    with connect(home) as db, db:
        insert_cro(db, uuid.uuid4().hex, datetime.now(ZONE), pseudonym(key, "session", raw_thread),
                   pseudonym(key, "project", os.getcwd()), dict(command="read_receipt", view="full_fallback",
                        source=pseudonym(key, "source", digest), source_bytes=size, output_bytes=seen_bytes,
                        duration_ms=round((perf_counter()-started)*1000, 3), shell_duration_ms=shell_ms,
                        exit=0, evidence="operator_read_receipt") | scope)
    return {"status": "recorded", "source_bytes": size, "content_sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=default_home())
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    sub = parser.add_subparsers(dest="action", required=True)
    collect = sub.add_parser("tick", help="ingest new records and publish due reports")
    collect.add_argument("--backfill", type=int, choices=range(0, 31), default=1, metavar="0..30")
    collect.add_argument("--force", action="store_true", help="explicit one-shot in a disabled or isolated home")
    report = sub.add_parser("report", help="read a completed calendar day from local evidence")
    report.add_argument("day", type=date.fromisoformat)
    report.add_argument("--format", choices=("json", "markdown", "export"), default="json")
    lessons = sub.add_parser("learning", help="review a calendar day from a read-only Observe snapshot")
    lessons.add_argument("day", type=date.fromisoformat)
    evaluation = sub.add_parser("evaluate", help="compare retained observations for an explicit time window")
    evaluation.add_argument("--from", dest="start", type=parse_time, required=True)
    evaluation.add_argument("--to", dest="end", type=parse_time, required=True)
    evaluation.add_argument("--format", choices=("json", "markdown"), default="json")
    sub.add_parser("record-evidence",help="record a locally reviewed lifecycle transition").add_argument("path",type=Path)
    sub.add_parser("status")
    sub.add_parser("backlog")
    knowledge = sub.add_parser("knowledge", help="inspect durable records and promote verified knowledge")
    ks = knowledge.add_subparsers(dest="knowledge_action", required=True)
    listing = ks.add_parser("list")
    listing.add_argument("--export", action="store_true", help="owner-verified minimized records only")
    ks.add_parser("add").add_argument("record", type=Path)
    change = ks.add_parser("review")
    change.add_argument("id")
    change.add_argument("--status", required=True, choices=STATES)
    change.add_argument("--fixed-version")
    triage = sub.add_parser("triage", help="apply an owner-reviewed finding classification")
    triage.add_argument("finding", choices=RULES)
    triage.add_argument("--status", choices=FINDING_STATUSES, required=True)
    triage.add_argument("--category", choices=CATEGORIES)
    retention = sub.add_parser("retention")
    retention.add_argument("days", type=int, choices=range(1, 366), metavar="1..365")
    threshold = sub.add_parser("threshold", help="set the large captured-output hypothesis in bytes")
    threshold.add_argument("bytes", type=int)
    read = sub.add_parser("read-receipt", help="record a measured full-source read")
    read.add_argument("path", type=Path)
    read.add_argument("--inspection", type=label, required=True)
    read.add_argument("--sha256", required=True)
    read.add_argument("--bytes", type=int, required=True)
    read.add_argument("--shell-ms", type=int)
    read.add_argument("--inspection-complete", action="store_true")
    inspection = sub.add_parser("inspection", help="summarize a retained explicit inspection")
    inspection.add_argument("label", type=label)
    inspection.add_argument("--session", help="local session UUID; defaults to this Codex thread")
    inspection.add_argument("--workspace", type=Path, default=Path.cwd())
    chain = sub.add_parser("report-chain", help="read bounded transitions for one local execution chain")
    chain.add_argument("chain")
    chain.add_argument("--limit", type=int, default=40)
    args = parser.parse_args()
    if args.action == "report-chain":
        try:
            result = inspect_chain(args.state, args.chain, limit=args.limit)
        except (OSError, sqlite3.Error, ValueError) as error:
            print(encode({"status": "error", "failure": type(error).__name__}))
            return 1
        print(json.dumps(result, indent=2))
        return 0
    if args.action in ("learning", "evaluate", "report"):
        try:
            with snapshot(args.state) as view:
                if args.action == "learning":
                    result = learning(view, args.state, args.day)
                elif args.action == "report":
                    if args.day >= datetime.now(ZONE).date():
                        raise ValueError("report requires a completed day in Asia/Saigon")
                    result = _daily_report(view, args.state, args.day.isoformat(), control=_context(args.state)[1])
                else:
                    if args.start is None or args.end is None:
                        raise ValueError("evaluation timestamps require explicit UTC offsets")
                    result = evaluate(view, args.state, args.start, args.end)
                    result["orchestration"] = window_snapshot(args.state, args.start, args.end)
            if args.action == "report" and args.format == "markdown":
                print(markdown(result), end="")
            elif args.action == "report" and args.format == "export":
                print(json.dumps(export(result), indent=2))
            elif args.action == "evaluate" and args.format == "markdown":
                total = result["cumulative"]
                print("\n".join(["# CRO evaluation", "",
                                 f"- Observed sessions: {total['observed_sessions']}.",
                                 f"- Known input tokens: {total['usage']['input_tokens']['known']}.", ""]
                                + window_markdown(result["orchestration"])))
            else:
                print(json.dumps(result, indent=2))
            return 0
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            print(encode({"status": "error", "failure": type(exc).__name__}))
            return 1
    try:
        candidate_state(args.state)
    except (OSError, ValueError):
        print(encode({"status": "incompatible_deployment", "hint": "Use installed CRO or specify isolated state."}))
        return 1
    try:
        if args.action == "read-receipt":
            if not SHA.fullmatch(args.sha256) or number(args.bytes) is None or (
                    args.shell_ms is not None and number(args.shell_ms) is None):
                raise ValueError("invalid observed read metrics")
            print(encode(record_read(args.state, args.path, args.inspection, args.sha256, args.bytes,
                                     args.inspection_complete, args.shell_ms)))
            return 0
        if args.action == "tick":
            try:
                result = tick(args.state, args.codex_home, backfill=args.backfill, force=args.force)
            except BlockingIOError:
                result = {"status": "collector_already_running"}
            if not os.environ.get("CRO_QUIET"):
                print(encode(result))
            return 0
        with connect(args.state) as db:
            if args.action=="record-evidence":
                evidence,_=read_json(args.path)
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    ensure(db)
                    set_setting(db,"evolution_schema",1)
                    recorded=record_evidence(db,secret(args.state),evidence,datetime.now(ZONE))
                result={"status":"recorded" if recorded else "already_recorded","automatic_policy_change":False}
            elif args.action == "status":
                result = dict(schema_version=SCHEMA, enabled=(args.state / "enabled").is_file(),
                              knowledge_schema=setting(db, "knowledge_schema"), evolution_schema=setting(db,"evolution_schema"),
                              first_day=setting(db, "first_day"), last_report=setting(db, "last_report"),
                              retention_days=setting(db, "retention_days", DEFAULT_RETENTION),
                              large_output_threshold=setting(db, "large_output_threshold", DEFAULT_THRESHOLD),
                              last_scan=setting(db, "last_scan"))
            elif args.action == "backlog":
                result = backlog(db, datetime.now(ZONE).date().isoformat())
            elif args.action == "knowledge":
                day = datetime.now(ZONE).date().isoformat()
                if args.knowledge_action == "list":
                    result = list_records(db, minimized=args.export)
                elif args.knowledge_action == "add":
                    record, _ = read_json(args.record)
                    with db:
                        result = {"id": create(db, record, day), "status": "owner_review"}
                else:
                    with db:
                        result = transition(db, args.id, args.status, day, args.fixed_version)
            elif args.action == "triage":
                result = {"status": args.status}
                if args.category is not None:
                    result["category"] = args.category
                with db:
                    set_setting(db, "triage:" + args.finding, result)
            elif args.action == "retention":
                with db:
                    set_setting(db, "retention_days", args.days)
                result = {"retention_days": args.days}
            elif args.action == "threshold":
                if not 128 <= args.bytes <= 64 * 1024 * 1024:
                    raise ValueError("threshold must be 128..67108864 bytes")
                with db:
                    set_setting(db, "large_output_threshold", args.bytes)
                result = {"large_output_threshold": args.bytes}
            elif args.action == "inspection":
                raw_session = _uuid(args.session or os.environ.get("CODEX_THREAD_ID"))
                if args.session is not None and raw_session is None:
                    raise ValueError("invalid inspection session UUID")
                scope = pseudonym(secret(args.state), "inspection",
                                  (raw_session or str(args.workspace.resolve())) + "\0" + args.label)
                rows = db.execute("""SELECT day, data FROM events WHERE kind='cro'
                                     AND json_extract(data,'$.inspection')=? ORDER BY at,identity""", (scope,))
                entries = [dict(row) | {"data": json.loads(row["data"])} for row in rows]
                result = account(entries) | {"status": "observed" if entries else "unavailable"}
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        health(args.state, "collector", exc)
        if not os.environ.get("CRO_QUIET"):
            print(encode({"status": "error", "failure": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
