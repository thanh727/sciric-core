"""Read-only CRO tools for explicitly supplied local inputs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter
from collections import deque

from cro_version import VERSION, RetrievalLimit
from cro_logs import bounded_json, compact_unittest, select_lines
from cro_reports import profile, json_select, read_json, _unique_pairs, _invalid_constant
from cro_retrieval import advise, label
from cro_telemetry import normalize


def usage(stream, budget=None, *, include_thread=False, allow_incomplete=False):
    """One exec JSONL stream. Cached and reasoning fields are subsets."""
    if budget is not None and budget < 0:
        raise ValueError("budget must be nonnegative")
    keys = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens")
    totals = dict.fromkeys(keys, 0)
    thread_sha256 = None
    turns = 0
    active = seen = False
    failed = False
    for number, line in enumerate(stream, 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line, object_pairs_hook=_unique_pairs,
                               parse_constant=_invalid_constant)
        except ValueError:
            raise ValueError(f"invalid JSON at line {number}") from None
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or (kind in ("error", "turn.failed") and not allow_incomplete):
            raise ValueError(f"failed or invalid stream at line {number}")
        if kind in ("error", "turn.failed"):
            failed = True
            if kind == "error" or event.get("usage") is None:
                if kind == "turn.failed":
                    active = False
                continue
        if kind == "thread.started":
            if seen or active or turns:
                raise ValueError("expected one thread")
            seen = True
            thread = event.get("thread_id")
            if include_thread and isinstance(thread, str) and thread:
                thread_sha256 = hashlib.sha256(thread.encode("utf-8")).hexdigest()
        if kind == "turn.started":
            if active:
                raise ValueError("unfinished turn")
            active = True
        if kind not in ("turn.completed", "turn.failed"):
            continue
        data = event.get("usage")
        if not active or not isinstance(data, dict):
            raise ValueError("missing turn start or usage")
        checked, issues = normalize(data)
        if issues:
            raise ValueError(f"inconsistent token counters at line {number}")
        for key in keys:
            value = data.get(key)
            if key in keys[2:] and value is None:
                totals[key] = None
                continue
            if type(value) is not int or value < 0:
                raise ValueError(f"invalid {key} at line {number}")
            if totals[key] is not None:
                totals[key] += value
        for child, parent in zip(keys[2:], keys[:2]):
            if (data.get(child) or 0) > data[parent]:
                raise ValueError(f"inconsistent {child}")
        active = False
        turns += 1
    if not turns or (active and not allow_incomplete):
        raise ValueError("missing or unfinished turn")
    cached = totals["cached_input_tokens"]
    total = totals["input_tokens"] + totals["output_tokens"]
    result = dict(totals, turns=turns, total_tokens=total,
                  uncached_input_tokens=None if cached is None else totals["input_tokens"] - cached,
                  budget=budget, over_budget=None if budget is None else total > budget)
    if include_thread:
        result["thread_sha256"] = thread_sha256
    if allow_incomplete and (failed or active):
        result["status"] = "incomplete"
        result["over_budget"] = True if result["over_budget"] is True else None
    return result


FLAG = re.compile(r"warn|error|fail|fatal|critical|traceback|exception|blocked|panic|unresolved", re.I)


def compact(stream, *, identify=False):
    """Bounded diagnostic index. Never return log text."""
    first, last = [], deque(maxlen=5)
    lines = matches = size = 0
    digest = hashlib.sha256() if identify else None
    for lines, raw in enumerate(stream, 1):
        size += len(raw)
        if digest is not None:
            digest.update(raw)
        if FLAG.search(raw.decode("utf-8", "replace")):
            matches += 1
            if matches <= 5:
                first.append(lines)
            else:
                last.append(lines)
    result = dict(lines=lines, input_bytes=size, flagged=matches,
                flagged_lines=first + list(last), omitted_flags=matches-len(first)-len(last),
                tail_range=[max(1, lines-4), lines] if lines else [],
                verdict="requires_source_check")
    if digest is not None:
        result["source_sha256"] = digest.hexdigest()
    return result


RULES = {
    "json_stdout": r"print\s*\(\s*json\.dumps",
    "ephemeral_worker": r"--ephemeral\b",
    "model_dispatch": r"codex\s+exec|[\"']exec[\"']\s*,\s*[\"']--",
    "full_source_prompt": r"FROZEN MANUSCRIPT|FROZEN USER-APPROVED TASK SOURCE",
    "daily_call_counter": r"max_calls_per_day",
    "targeted_review": r"--target-slides",
    "media_processing": r"\b(?:ffmpeg|ffprobe)\b",
}
PATTERNS = {k: re.compile(v, re.I) for k, v in RULES.items()}


def audit(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected a directory, not a link")
    hits = []
    scanned = skipped = count = 0
    def fail(error):
        raise error
    for base, dirs, files in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and
                         d not in {"node_modules", "venv", "__pycache__", "build", "dist"}
                         and not (Path(base)/d).is_symlink())
        for name in sorted(files):
            p = Path(base)/name
            if name.startswith(".") or p.suffix not in {".py", ".js", ".ts", ".sh", ".mjs"}:
                continue
            if p.is_symlink() or not p.is_file() or p.stat().st_size > 2_000_000:
                skipped += 1
                continue
            scanned += 1
            found = set()
            with p.open(encoding="utf-8", errors="replace") as src:
                for i, line in enumerate(src, 1):
                    for key, pattern in PATTERNS.items():
                        if key not in found and pattern.search(line):
                            found.add(key)
                            count += 1
                            if len(hits) < 25:
                                hits.append(dict(file=str(p.relative_to(root)), line=i, signal=key))
    return dict(scanned=scanned, skipped=skipped, signals=hits, omitted=count-len(hits))


def _observe(args, rendered, result, started, code):
    try:
        root = Path(os.environ.get("CRO_HOME") or Path.home() / ".local/share/cro-observe")
        if (root / "enabled").is_file():
            from cro_observe import record_invocation
            if result is None:
                result = json.loads(rendered)
            record_invocation(args, rendered, result, perf_counter() - started, code)
    except Exception:
        # Local observation cannot change the reporting command's result.
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=f"CRO {VERSION}")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("usage", "compact", "audit", "profile", "json-select"):
        cmd = sub.add_parser(name)
        cmd.add_argument("path", type=Path)
        cmd.add_argument("--controlled", action="store_true", help="label an offline verification invocation")
        if name in ("usage", "profile"):
            cmd.add_argument("--budget", type=int)
        if name == "usage":
            cmd.add_argument("--include-incomplete", action="store_true")
        if name == "profile":
            view = cmd.add_mutually_exclusive_group()
            view.add_argument("--details", action="store_true", help="include per-run evidence")
            view.add_argument("--summary", action="store_true", help="emit only batch status and totals")
        if name == "compact":
            cmd.add_argument("--format", choices=("generic", "unittest"), default="generic")
            cmd.add_argument("--lines", action="append", metavar="N|START-END", help="return only these log lines; repeatable")
            cmd.add_argument("--max-bytes", type=int, help="maximum retrieved JSON bytes including LF (default: 4096)")
            cmd.add_argument("--exit-code", type=int, help="externally recorded unittest process exit")
        if name == "json-select":
            cmd.add_argument("--pointer", action="append", required=True)
            cmd.add_argument("--max-bytes", type=int, default=4096)
        if name in ("compact", "json-select"):
            cmd.add_argument("--inspection", type=label)
            cmd.add_argument("--inspection-complete", action="store_true")
    guidance = sub.add_parser("advise", help="recommend a deterministic inspection strategy")
    guidance.add_argument("path", type=Path)
    guidance.add_argument("--controlled", action="store_true", help="label an offline verification invocation")
    guidance.add_argument("--intent", choices=("overview", "diagnostics", "fields", "profile", "full"), required=True)
    guidance.add_argument("--type", dest="source_type", choices=("log", "unittest", "json", "profile", "other"), required=True)
    guidance.add_argument("--threshold", type=int, default=16384)
    guidance.add_argument("--pointer", action="append", default=[])
    guidance.add_argument("--lines", action="append", default=[])
    guidance.add_argument("--previous-sha256")
    guidance.add_argument("--prior-range", action="append", default=[])
    guidance.add_argument("--prior-pointer", action="append", default=[])
    checkpoint_check = sub.add_parser("checkpoint-check", help="validate local references in a supplied checkpoint")
    checkpoint_check.add_argument("path", type=Path)
    checkpoint_check.add_argument("--workspace", type=Path, required=True)
    sub.add_parser("context-advice", help="evaluate supplied context evidence without acting").add_argument("path", type=Path)
    for action, help_text in (
        ("route-advice", "plan from supplied capability registries without dispatch"),
        ("adaptive-advice", "select task-aware retrieval guidance"),
        ("resource-registry", "evaluate local snapshot availability and freshness"),
        ("performance-compare", "summarize separated performance cohorts"),
        ("budget-advice", "compute an advisory owner resource budget"),
    ):
        command = sub.add_parser(action, help=help_text)
        command.add_argument("path", type=Path)
        command.add_argument("--controlled", action="store_true")
    prepare = sub.add_parser("checkpoint-prepare", help="seal and verify a private checkpoint descriptor")
    restore = sub.add_parser("checkpoint-restore", help="validate authorized local checkpoint recovery")
    compaction = sub.add_parser("compaction-decision", help="evaluate an elective compaction decision")
    for command in (prepare, restore, compaction):
        command.add_argument("path", type=Path)
        command.add_argument("--workspace", type=Path, required=True)
        command.add_argument("--policy-sha256", required=True)
        command.add_argument("--as-of", required=True)
    sub.choices["resource-registry"].add_argument("--as-of", required=True)
    sub.add_parser("benchmark-plan", help="validate a future matched benchmark manifest").add_argument("path", type=Path)
    enqueue = sub.add_parser("cee-enqueue", help="queue a minimized CRO evidence reference")
    enqueue.add_argument("path", type=Path)
    enqueue.add_argument("--outbox", type=Path, required=True)
    pending = sub.add_parser("cee-pending", help="inspect pending evidence for one workspace")
    pending.add_argument("--outbox", type=Path, required=True)
    pending.add_argument("--workspace", required=True)
    pending.add_argument("--limit", type=int, default=20)
    orchestration = sub.add_parser("orchestration-report", help="summarize dedicated controlled-run stores")
    orchestration.add_argument("--execution-store", type=Path, required=True)
    orchestration.add_argument("--outbox", type=Path, required=True)
    orchestration.add_argument("--workspace", required=True)
    orchestration.add_argument("--cohort", choices=("controlled",), required=True)
    foreground = sub.add_parser("foreground-verify", help="execute an explicit local artifact verification handoff")
    foreground.add_argument("path", type=Path)
    foreground.add_argument("--workspace", type=Path, required=True)
    foreground.add_argument("--execution-store", type=Path, required=True)
    foreground.add_argument("--authorize-local", action="store_true", required=True)
    native = sub.add_parser("foreground-native-handoff", help="prepare a reviewable native-tool request")
    native.add_argument("path", type=Path)
    native.add_argument("--workspace", type=Path, required=True)
    native.add_argument("--resource", required=True)
    args = parser.parse_args()
    started = perf_counter()
    rendered = None
    try:
        if getattr(args, "inspection_complete", False) and not args.inspection:
            raise ValueError("--inspection-complete requires --inspection")
        if args.action == "advise":
            result = advise(args.path, intent=args.intent, source_type=args.source_type,
                            threshold=args.threshold, pointers=args.pointer, ranges=args.lines,
                            previous_hash=args.previous_sha256, prior_ranges=args.prior_range,
                            prior_pointers=args.prior_pointer)
        elif args.action in ("checkpoint-prepare","checkpoint-restore","checkpoint-check","context-advice",
                             "route-advice","adaptive-advice","resource-registry","performance-compare","budget-advice"):
            if args.action == "resource-registry":
                from cro_registry import LocalRegistryCache
                result = LocalRegistryCache().read(args.path,args.as_of)
                print(json.dumps(result,separators=(",",":")))
                return 0
            document = read_json(args.path)[0]
            if args.action == "checkpoint-check":
                from cro_advisory import checkpoint
                result = checkpoint(document, args.workspace)
            elif args.action in ("checkpoint-prepare","checkpoint-restore"):
                from cro_checkpoint import prepare, restore
                if args.action=="checkpoint-prepare":
                    document=prepare(document,args.workspace)
                result=restore(document,args.workspace,policy_sha256=args.policy_sha256,as_of=args.as_of)
            elif args.action == "context-advice":
                from cro_advisory import context_advice, lifecycle_advice
                result = lifecycle_advice(document) if isinstance(document,dict) and document.get("schema")==2 else context_advice(document)
            elif args.action == "adaptive-advice":
                from cro_adaptive import task_guidance
                result=task_guidance(document)
            elif args.action == "performance-compare":
                from cro_registry import compare_performance
                result=compare_performance(document)
            elif args.action == "budget-advice":
                from cro_budget import budget_advice
                result=budget_advice(document)
            elif isinstance(document,dict) and document.get("schema")==2:
                from cro_router_v2 import plan
                result=plan(document, enforce_model_policy=True)
            else:
                from cro_routing import allocate
                if not isinstance(document, dict) or set(document) != {"task", "capabilities", "models", "performance"}:
                    raise ValueError("expected task and three supplied registries")
                result = allocate(**document, enforce_model_policy=True)
            rendered=json.dumps(result,separators=(",",":"))
            print(rendered)
            if args.action in ("route-advice","adaptive-advice"):
                _observe(args,rendered+"\n",result,started,0)
            if args.action in ("checkpoint-prepare","checkpoint-restore") and not result["recoverable"]:
                return 2
            return 0
        elif args.action == "compaction-decision":
            from cro_compaction import decide
            result = decide(read_json(args.path)[0], workspace=args.workspace,
                            policy_sha256=args.policy_sha256, as_of=args.as_of)
        elif args.action in ("cee-enqueue", "cee-pending"):
            from cro_cee_outbox import Outbox
            outbox = Outbox(args.outbox)
            if args.action == "cee-enqueue":
                result = outbox.enqueue(read_json(args.path)[0])
            else:
                result = {"schema": 1, "pending": outbox.pending(args.workspace, args.limit)}
        elif args.action == "orchestration-report":
            from cro_orchestration_report import report
            result = report(args.execution_store, args.outbox, args.workspace, cohort=args.cohort)
        elif args.action == "foreground-verify":
            from cro_execution_state import ExecutionLedger
            from cro_foreground import execute_local, handoff
            workspace = args.workspace.resolve(strict=True)
            document = handoff(read_json(args.path)[0], workspace)
            result = execute_local(
                document, workspace, ExecutionLedger(args.execution_store),
                authorize=lambda _: args.authorize_local,
                verify=lambda plan, _: not plan["independent_review"],
                cancelled=lambda: False,
            )
        elif args.action == "foreground-native-handoff":
            from cro_foreground import native_handoff
            result = native_handoff(read_json(args.path)[0], args.workspace.resolve(strict=True),
                                    selected_resource=args.resource)
        elif args.action == "benchmark-plan":
            from cro_benchmark import validate_live_plan
            result = validate_live_plan(read_json(args.path)[0])
        elif args.action == "audit":
            result = audit(args.path)
        elif args.action == "profile":
            result = profile(args.path, usage, args.budget, args.details, summary=args.summary)
            if args.summary:
                rendered = bounded_json(result, 4096, "profile summary exceeds 4096 bytes")
        elif args.action == "json-select":
            rendered = json_select(args.path, args.pointer, args.max_bytes)
            print(rendered)
            _observe(args, rendered + "\n", None, started, 0)
            return 0
        else:
            if args.action == "compact":
                if args.max_bytes is not None and not args.lines:
                    raise ValueError("compact --max-bytes requires --lines")
                if args.exit_code is not None and (args.format != "unittest" or args.lines):
                    raise ValueError("--exit-code requires a unittest index")
            if args.path.is_symlink() or not args.path.is_file():
                raise ValueError("expected a regular file")
            with args.path.open("rb") as stream:
                if args.action == "usage":
                    result = usage(stream, args.budget, allow_incomplete=args.include_incomplete)
                elif args.lines:
                    limit = 4096 if args.max_bytes is None else args.max_bytes
                    rendered = select_lines(stream, args.lines, limit)
                    print(rendered)
                    _observe(args, rendered + "\n", None, started, 0)
                    return 0
                elif args.format == "unittest":
                    result = compact_unittest(stream, args.exit_code)
                else:
                    result = compact(stream, identify=bool(args.inspection))
    except (ValueError, OSError, RecursionError) as exc:
        rendered = json.dumps({"error": str(exc) if isinstance(exc, ValueError) else type(exc).__name__})
        print(rendered, file=sys.stderr)
        _observe(args, rendered + "\n",
                 {"diagnostic": "output_limit"} if isinstance(exc, RetrievalLimit) else {}, started, 2)
        return 2
    rendered = rendered if rendered is not None else json.dumps(result, separators=(",", ":"))
    print(rendered)
    code = 2 if result.get("status") == "incomplete" else 3 if result.get("over_budget") else 0
    _observe(args, rendered + "\n", result, started, code)
    return code


if __name__ == "__main__":
    sys.stdout.reconfigure(newline="\n")
    sys.stderr.reconfigure(newline="\n")
    sys.exit(main())
