"""Read Codex rollouts without retaining transcript text or tool payloads."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import stat

from cro_observe_store import ZONE, cro_identity, encode, insert, insert_cro, insert_response, parse_time, pseudonym
from cro_retrieval import inspection_metadata
from cro_context import CAPTURE_BOUND, reported_snapshot
from cro_telemetry import metric_status, normalize, number
from cro_platform import open_regular
from cro_version import BOUND_DIAGNOSTICS, POLICY_REVISION, VERSION, retrieval_cap

MAX_LINE = 8 * 1024 * 1024
FILE_BUDGET = 16 * 1024 * 1024
RUN_BUDGET = 256 * 1024 * 1024
ROLLOUT = re.compile(r"rollout-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d-([0-9a-f-]{36})\.jsonl\Z")
MODEL = re.compile(r"(?:gpt-[0-9]{1,2}(?:\.[0-9]{1,2})?(?:-(?:sol|codex|mini|nano|pro))?(?:-\d{4}-\d\d-\d\d)?|o[1-9](?:-mini|-pro)?)\Z")
CLI = re.compile(r"\d{1,2}\.\d{1,4}\.\d{1,4}(?:-alpha\.\d{1,4}(?:\.\d{1,4})?)?\Z")
TOOLS = {"CommandExecution": "command", "FileChange": "file_change", "McpToolCall": "mcp",
         "ImageView": "file_read", "CollabAgentToolCall": "worker_tool",
         "DynamicToolCall": "dynamic"}
REASONING = {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
NEGATIVE = {"failed", "error", "declined", "denied", "interrupted", "cancelled", "aborted"}
METRICS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
CRO_COMMANDS = {"usage", "compact", "audit", "profile", "json-select", "advise", "route-advice", "adaptive-advice"}
CHECKOUT = re.compile(r"codex-resource-optimizer(?:-\d{3})?\Z")
PYTHON = re.compile(r"python(?:3(?:\.\d{1,2})?)?\Z")
CACHED_CLI = re.compile(r".+/plugins/cache/cro-local/cro/(\d{1,3}\.\d{1,3}\.\d{1,3})/tools/cro\.py\Z")
CACHED_SKILL = re.compile(r".+/plugins/cache/cro-local/cro/(\d{1,3}\.\d{1,3}\.\d{1,3})/skills/resource-director/SKILL\.md\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")


def obj(value):
    return value if isinstance(value, dict) else {}


def matches(pattern, value):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def name_in(value, names):
    return value if isinstance(value, str) and value in names else None


def bytes_of(value):
    return len(value.encode("utf-8", "surrogatepass")) if isinstance(value, str) else None


def token_usage(value):
    return normalize(value)[0]


def operation(item, key, category):
    """Use explicit read classifications. Never hash prompts or tool outputs."""
    if category == "command":
        parsed = item.get("parsed_cmd")
        if isinstance(parsed, list) and len(parsed) == 1:
            command = obj(parsed[0])
            if command.get("type") in ("read", "list_files", "search"):
                cwd = item.get("cwd")
                target = command.get("path") or command.get("cmd")
                if isinstance(cwd, str) and isinstance(target, str):
                    return pseudonym(key, "read", cwd + "\0" + target)
    if category == "file_read":
        return pseudonym(key, "read", item.get("path"))
    return None


def tool_data(item, p, key, category):
    tool = item.get("tool")
    server = item.get("server")
    label = category
    if category in ("mcp", "dynamic", "worker_tool") and isinstance(tool, str):
        label = pseudonym(key, "tool", (server if isinstance(server, str) else "") + "\0" + tool) or category
    start = number(p.get("started_at_ms"))
    end = number(p.get("completed_at_ms"))
    duration = end - start if end is not None and start is not None and end >= start else None
    if duration is None:
        d = obj(item.get("duration"))
        sec, nanos = number(d.get("secs"), 10**7), number(d.get("nanos"), 999999999)
        if sec is not None and nanos is not None:
            duration = sec * 1000 + nanos // 1000000
    output = bytes_of(item.get("aggregated_output"))
    if output is None and category == "file_change":
        sizes = [bytes_of(item.get(channel)) for channel in ("stdout", "stderr")]
        if all(size is not None for size in sizes):
            output = sum(sizes)
    status = item.get("status")
    exit_code = item.get("exit_code")
    if type(exit_code) is int:
        outcome = "success" if exit_code == 0 else "error"
    elif name_in(status, NEGATIVE):
        outcome = "error"
    else:
        outcome = "success" if status == "completed" else None
    return dict(category=category, tool=label, duration_ms=duration, output_bytes=output,
                status=outcome, operation=operation(item, key, category),
                capture_bound=True if category == "command" and output is not None and output >= CAPTURE_BOUND else None)


def command_option(options, name):
    for index, part in enumerate(options):
        if part == name and index + 1 < len(options):
            return options[index + 1]
        if part.startswith(name + "="):
            return part.split("=", 1)[1]
    return None


def cro_command(item, key, duration, session=None):
    """Recognize a standalone CRO CLI in a recorded shell/tool completion."""
    argv = item.get("command")
    if not isinstance(argv, list) or not 3 <= len(argv) <= 80 or not all(isinstance(x, str) for x in argv):
        return None
    if Path(argv[0]).name in ("sh", "bash", "zsh") and len(argv) == 3 and argv[1] in ("-c", "-lc"):
        script = argv[2]
        if len(script) > 4096 or any(ch in script for ch in "\n\r;|&<>$\x60"):
            return None
        try:
            argv = shlex.split(script)
        except ValueError:
            return None
    if not argv or not PYTHON.fullmatch(Path(argv[0]).name):
        return None
    argv = argv[1:]
    while argv and argv[0] in ("-B", "-I", "-s", "-S"):
        argv = argv[1:]
    if len(argv) < 3 or argv[1] not in CRO_COMMANDS:
        return None
    script, command, path, *options = argv
    cwd = item.get("cwd")
    relative = script in ("plugins/cro/tools/cro.py", "./plugins/cro/tools/cro.py")
    local_checkout = relative and isinstance(cwd, str) and CHECKOUT.fullmatch(Path(cwd).name)
    cached = CACHED_CLI.fullmatch(script)
    if not (cached or local_checkout):
        return None
    outcome = item.get("exit_code")
    if type(outcome) is not int or outcome not in (0, 2, 3):
        return None
    view = "projection" if command == "json-select" else "report"
    if command == "compact":
        view = "lines" if command_option(options, "--lines") is not None else "index"
    elif command == "profile" and "--summary" in options:
        view = "summary"
    output = item.get("aggregated_output")
    report = {}
    if isinstance(output, str) and outcome in (0, 2) and len(output) <= 33000 and output.startswith("{"):
        try:
            report = obj(json.loads(output, parse_int=lambda value: int(value) if len(value) < 18 else None))
        except (ValueError, RecursionError):
            pass
    inspection = command_option(options, "--inspection")
    selectors = []
    for index, option in enumerate(options):
        if option in ("--lines", "--pointer") and index + 1 < len(options):
            selectors.append(options[index + 1])
        elif option.startswith(("--lines=", "--pointer=")):
            selectors.append(option.split("=", 1)[1])
    raw_cap = command_option(options, "--max-bytes")
    cap = retrieval_cap(view, int(raw_cap) if raw_cap and re.fullmatch(r"\d{1,5}", raw_cap) else (
        None if raw_cap is None else 0))
    diagnostic = report.get("error")
    bound_error = outcome == 2 and isinstance(diagnostic, str) and diagnostic in BOUND_DIAGNOSTICS
    context = inspection_metadata(key, pseudonym, inspection=inspection, session=session,
                                  cwd=cwd, path=path, selectors=selectors or [view],
                                  complete="--inspection-complete" in options and outcome == 0)
    return dict(command=command, view=view, source=pseudonym(key, "source", matches(SHA, report.get("source_sha256"))),
                source_bytes=number(report.get("input_bytes")), output_bytes=bytes_of(output),
                duration_ms=None, shell_duration_ms=duration, exit=outcome, evidence="rollout_cli",
                invocation_version=cached[1] if cached else None, version_basis="cache_path" if cached else None,
                collector_version=VERSION, output_cap=cap, diagnostic="output_limit" if bound_error else None,
                invocation_class="controlled" if "--controlled" in options else "routine",
                advisory_mode=(report.get("execution_mode") if command=="route-advice" and
                               report.get("executable") is False and report.get("execution_mode") in
                               ("LOCAL","IN_PLACE","DELEGATE","ESCALATE","BLOCKED") else None)) | context


def project_event(row, state, key, file_session, fallback):
    """Return kind, stable identity components, and a strict data projection."""
    kind = row.get("type")
    p = obj(row.get("payload"))
    evt = p.get("type") if kind == "event_msg" else None
    if kind == "session_meta":
        if p.get("id") != file_session:
            return None
        project = pseudonym(key, "project", p.get("cwd"))
        parent = pseudonym(key, "session", p.get("parent_thread_id") or p.get("forked_from_id"))
        state.update(project=project, parent=parent, runtime=matches(CLI, p.get("cli_version")))
        return "session_start", ("session_start",), dict(project=project, parent=parent,
                                                         version=matches(CLI, p.get("cli_version")))
    if kind == "response_item" and p.get("type") == "message" and p.get("role") in ("user", "developer"):
        content = p.get("content")
        for part in content if isinstance(content, list) else ():
            text = obj(part).get("text")
            if not isinstance(text, str):
                continue
            if (text.startswith("# AGENTS.md instructions")
                    and "\n## CRO-FIRST Resource Policy\n" in text
                    and "\nUse `$cro:resource-director` by default for eligible resource-intensive inspection tasks." in text):
                return "policy", ("policy", POLICY_REVISION), dict(revision=POLICY_REVISION,
                                                                  collector_version=VERSION)
            if p["role"] == "developer" and re.search(r"(?m)^- cro:resource-director: \(file: ", text):
                return "skill_listed", ("skill_listed",), dict(collector_version=VERSION)
    if kind == "turn_context":
        turn = pseudonym(key, "turn", p.get("turn_id"))
        state["project"] = pseudonym(key, "project", p.get("cwd")) or state.get("project")
        state.update(model=matches(MODEL, p.get("model")), reasoning=name_in(p.get("effort"), REASONING),
                     context_turn=turn)
        return "settings", ("settings", turn or fallback), dict(
            turn=turn, model=state["model"], reasoning=state["reasoning"])
    turn = pseudonym(key, "turn", p.get("turn_id"))
    if evt in ("task_started", "task_complete", "turn_aborted") and turn:
        status = "running" if evt == "task_started" else "completed"
        if evt == "turn_aborted":
            status = "interrupted"
        elif evt == "task_complete" and p.get("error") is not None:
            status = "failed"
        return "turn", ("turn", turn, status), dict(turn=turn, status=status,
                                                      duration_ms=number(p.get("duration_ms")))
    guardian = obj(p.get("guardian"))
    if kind == "token_usage_record" or (evt == "raw_response_completed" and guardian):
        # Discard explicitly inherited records. Cross-rollout copies also
        # converge on a global keyed response ID, independent of file offsets.
        if kind == "token_usage_record" and p.get("thread_id") != file_session:
            return None
        response = p.get("response_id")
        if not isinstance(response, str) or not response or len(response) > 256:
            return None
        data, issues = normalize(p.get("usage") if kind == "token_usage_record" else p.get("token_usage"))
        response_turn = turn or pseudonym(key, "turn", guardian.get("parent_turn_id"))
        bound = response_turn is not None and response_turn == state.get("context_turn")
        data.update(turn=response_turn, runtime=state.get("runtime"), reasoning=state.get("reasoning") if bound else None,
                    model=matches(MODEL, p.get("model") or guardian.get("model")) or (state.get("model") if bound else None),
                    outcome=("incomplete" if guardian.get("incomplete_error") is True else "response"),
                    source="response_record" if kind == "token_usage_record" else "guardian_response",
                    metric_basis="per_response", counter_issues=issues, conflicted_fields=[])
        data.update(telemetry_status=metric_status(data), sources=[data["source"]])
        return "response", ("response", response), data
    if evt == "token_count" and isinstance(obj(p.get("info")).get("total_token_usage"), dict):
        return "cumulative_presence", ("cumulative_presence",), {"metric_basis": "cumulative_snapshot"}
    if kind == "compacted":
        window = p.get("window_id")
        identity = window if isinstance(window, str) else fallback
        marker_turn = turn or state.get("context_turn")
        return "compaction", ("compaction", identity), dict(turn=marker_turn, marker_source="rollout_compacted",
            runtime=state.get("runtime"), model=state.get("model"),
            native_item=pseudonym(key, "item", p.get("item_id")))
    if evt == "item_completed":
        item = obj(p.get("item"))
        item_kind = item.get("type")
        ident = pseudonym(key, "item", item.get("id"))
        if p.get("thread_id") != file_session or ident is None:
            return None
        if item_kind in ("ContextCompaction", "contextCompaction"):
            return "compaction_item", ("compaction_item", ident), dict(turn=turn, native_item=ident,
                marker_source="rollout_completed_item", runtime=state.get("runtime"), model=state.get("model"))
        if name_in(item_kind, TOOLS):
            return "tool", ("tool", ident), tool_data(item, p, key, TOOLS[item_kind])
        if item_kind == "SubAgentActivity":
            return "worker", ("worker", ident), dict(
                worker=pseudonym(key, "session", item.get("agent_thread_id")),
                activity=name_in(item.get("kind"), {"spawned", "completed", "closed", "resumed", "failed"}))
    return None


def _record(db, raw, position, state, key, session, file_key, minimum, maximum):
    row = obj(json.loads(raw))
    at = parse_time(row.get("timestamp"))
    if at is None:
        return 0
    selected = project_event(row, state, key, session, f"{file_key}-{position}")
    if not selected or not (minimum <= at.date() <= maximum):
        return 0
    kind, parts, data = selected
    if kind == "cumulative_presence":
        day_key = at.date().isoformat()
        parts += (day_key,)
        observation = reported_snapshot(obj(row.get("payload")))
        if observation is not None:
            data.update(observation, runtime=state.get("runtime"), model=state.get("model"))
    if kind == "turn":
        data["position"] = position
    count = 0
    session_key = pseudonym(key, "session", session)
    if kind == "tool" and data["category"] == "command":
        item = obj(obj(row.get("payload")).get("item"))
        cro = cro_command(item, key, data.get("duration_ms"), session)
        identity = cro_identity(key, session, item.get("id"))
        if cro is not None and identity:
            count = insert_cro(db, identity, at, session_key, state.get("project"), cro)
        parsed = item.get("parsed_cmd")
        if data["status"] == "success" and isinstance(parsed, list) and len(parsed) == 1:
            read = obj(parsed[0])
            path = read.get("path")
            skill = CACHED_SKILL.fullmatch(path) if read.get("type") == "read" and isinstance(path, str) else None
            if skill:
                version = skill[1]
                count += insert(db, pseudonym(key, "event", encode((session, "skill_read", version))),
                                at, session_key, state.get("project"), None, "skill_read",
                                dict(skill_version=version, collector_version=VERSION))
    identity = pseudonym(key, "event", encode(parts if kind == "response" else (session, *parts)))
    turn = data.pop("turn", None)
    if kind == "compaction_item":
        # Auxiliary corroboration is excluded from the legacy primary ingest counter.
        insert(db, identity, at, session_key, state.get("project"), turn, kind, data)
        return count
    if kind == "response":
        return insert_response(db, identity, at, session_key, state.get("project"), turn, data)
    return count + insert(db, identity, at, session_key, state.get("project"), turn, kind, data)


def ingest_file(db, path, key, minimum, maximum, budget, rejections=None):
    matched = ROLLOUT.fullmatch(path.name)
    if not matched:
        return 0, 0, 0
    session = matched[1]
    file_key = pseudonym(key, "rollout", path.name)
    with os.fdopen(open_regular(path), "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            return 0, 0, 0
        cursor = db.execute("SELECT * FROM cursors WHERE file=?", (file_key,)).fetchone()
        fingerprint = pseudonym(key, "inode", f"{info.st_dev}:{info.st_ino}")
        if cursor and (cursor["fingerprint"] != fingerprint or info.st_size < cursor["position"]):
            cursor = None
        if cursor and cursor["size"] == info.st_size and cursor["mtime"] == info.st_mtime_ns and not json.loads(cursor["state"]).get("pending"):
            return 0, 0, 0
        position = cursor["position"] if cursor else 0
        state = json.loads(cursor["state"]) if cursor else {}
        source.seek(position)
        records = errors = size = 0
        state["pending"] = False
        with db:
            while size < budget:
                start = position
                raw = source.readline(MAX_LINE + 1)
                if not raw:
                    break
                if len(raw) <= MAX_LINE and not raw.endswith(b"\n"):
                    break  # The writer may still be appending this record.
                position += len(raw)
                size += len(raw)
                if state.get("discard"):
                    state["discard"] = not raw.endswith(b"\n")
                    continue
                if len(raw) > MAX_LINE:
                    errors += 1
                    if rejections is not None:
                        rejections["oversized"] += 1
                    state["discard"] = not raw.endswith(b"\n")
                    continue
                try:
                    records += _record(db, raw, start, state, key, session, file_key, minimum, maximum)
                except (ValueError, UnicodeError, RecursionError):
                    errors += 1
                    if rejections is not None:
                        rejections["unparseable"] += 1
            state["pending"] = size >= budget and position < info.st_size
            db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?,?,?,?,?)",
                       (file_key, fingerprint, position, encode(state), maximum.isoformat(), info.st_size,
                        info.st_mtime_ns))
    return records, errors, size


def rollouts(codex, cutoff):
    for name in ("sessions", "archived_sessions"):
        folder = codex / name
        if not folder.is_dir() or folder.is_symlink():
            continue
        for base, dirs, files in os.walk(folder, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(base) / d).is_symlink()]
            for filename in files:
                if not ROLLOUT.fullmatch(filename):
                    continue
                path = Path(base) / filename
                try:
                    info = path.lstat()
                    changed = datetime.fromtimestamp(info.st_mtime, ZONE).date()
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode) and changed >= cutoff:
                    yield path


def ingest(db, codex, key, minimum, maximum, budget=RUN_BUDGET):
    inserted = rejected = consumed = files = failures = 0
    pending = False
    rejections = {"oversized": 0, "unparseable": 0}
    for path in rollouts(codex, minimum):
        if consumed >= budget:
            pending = True
            break
        try:
            count, errors, size = ingest_file(db, path, key, minimum, maximum,
                                               min(FILE_BUDGET, budget - consumed), rejections)
        except OSError:
            failures += 1
            continue
        inserted += count
        rejected += errors
        consumed += size
        files += bool(size)
        if size >= min(FILE_BUDGET, budget - consumed + size):
            file_key = pseudonym(key, "rollout", path.name)
            cursor = db.execute("SELECT state FROM cursors WHERE file=?", (file_key,)).fetchone()
            pending |= cursor is not None and json.loads(cursor[0]).get("pending", False)
    return dict(ingested=inserted, rejected_lines=rejected, rejections=rejections, bytes_read=consumed,
                files_read=files, file_failures=failures, reached_budget=consumed >= budget or bool(pending))
