"""Index unittest diagnostics and retrieve explicitly selected log lines."""

from collections import Counter, deque
import hashlib

import json
import re

from cro_version import RetrievalLimit


LOG_LIMIT = 64 * 1024 * 1024
RESULT = r"ok|FAIL|ERROR|skipped(?: .*)?|expected failure|unexpected success"
CASE = re.compile(r"^.+? \.\.\. (" + RESULT + r")$")
PENDING_CASE = re.compile(r"^\S.*? \.\.\.(?: (.*))?$")
SINGLE_RESULT = re.compile(r"^(?:" + RESULT + r")$")
HEADER = re.compile(r"^(FAIL|ERROR|UNEXPECTED SUCCESS):(?: |$)")
TEST_COUNT = re.compile(r"^Ran (\d{1,9}) tests? in (\d{1,9}(?:\.\d{1,9})?)s$")
COUNT = r"(failures|errors|skipped|expected failures|unexpected successes)=(\d{1,9})"
OUTCOME = re.compile(r"^(OK|FAILED)(?: \(" + COUNT + r"(?:, " + COUNT + r"){0,4}\))?$")
WARNING = re.compile(r"^(?:WARNING(?:[: ]|$)|(?:.+:\d+: )?(?:[A-Za-z_]\w*Warning|Warning):)")
NATIVE_WARNING = re.compile(r"^(?:\d{4}-\d\d-\d\d\s.{0,300})?\[W:[A-Za-z0-9_.-]+:")
DIVIDER = re.compile(r"^(?:-{10,}|={10,})$")
PROGRESS = re.compile(r"[.FEsxu]{1,10000}\Z")
COLOR = re.compile(r"\x1b\[[0-?]{0,32}[ -/]{0,8}[@-~]")
TRACEBACK = "Traceback (most recent call last):"


class Index:
    """Keep the first and last locations, with an exact omitted count."""

    def __init__(self):
        self.first = []
        self.last = deque(maxlen=5)
        self.count = 0

    def add(self, item):
        self.count += 1
        if len(self.first) < 5:
            self.first.append(item)
        else:
            self.last.append(item)

    def report(self):
        return dict(count=self.count, locations=self.first + list(self.last),
                    omitted=self.count - len(self.first) - len(self.last))


def _read_lines(stream, digest):
    size = 0
    while raw := stream.readline(LOG_LIMIT - size + 1):
        size += len(raw)
        if size > LOG_LIMIT:
            raise ValueError("log input exceeds 64 MiB")
        digest.update(raw)
        yield raw, size


def compact_unittest(stream, exit_code=None):
    if exit_code is not None and (type(exit_code) is not int or not -255 <= exit_code <= 255):
        raise ValueError("invalid external exit code")
    digest = hashlib.sha256()
    counts = Counter()
    cases, skipped, warnings, diagnostics = Index(), Index(), Index(), Index()
    warning_ranges = Index()
    progress = Counter()
    summary, outcome, active = None, None, None
    pending = warning_range = None
    ambiguous = recovered = suites = loose_tracebacks = 0
    ended_with_lf = True
    lines = size = 0
    last_content = 0

    def close_block():
        nonlocal active, loose_tracebacks
        if active is None:
            return
        trace = active.pop("traceback_start", None)
        loose_tracebacks += active["kind"] == "traceback"
        active["range"] = [active.pop("start"), last_content]
        if trace is not None:
            active["traceback_range"] = [trace, last_content]
        diagnostics.add(active)
        active = None

    for lines, (raw, size) in enumerate(_read_lines(stream, digest), 1):
        ended_with_lf = raw.endswith(b"\n")
        fragments = COLOR.sub("", raw.decode("utf-8", "replace")).rstrip("\r\n").split("\r")
        line = fragments[-1].rstrip()
        case = CASE.fullmatch(line)
        header = HEADER.match(line)
        test_count = TEST_COUNT.fullmatch(line)
        verdict = OUTCOME.fullmatch(line) if summary and outcome is None else None
        extra_outcome = OUTCOME.fullmatch(line) if outcome and not test_count else None
        divider = DIVIDER.fullmatch(line)
        prefix = PENDING_CASE.fullmatch(line) if not case and not active else None
        warning_text = (prefix[1] or "") if prefix else line
        warn = bool(WARNING.match(warning_text) or NATIVE_WARNING.match(warning_text)
                    or any(WARNING.match(part) or NATIVE_WARNING.match(part) for part in fragments[:-1]))
        continuation = warning_range is not None and not warn and line.startswith(("  ", "\t")) and not active
        if warning_range is not None and not continuation:
            warning_ranges.add(warning_range)
            warning_range = None
        if warn:
            warnings.add(lines)
            warning_range = [lines, lines]
        elif continuation:
            warning_range[1] = lines
        status = case[1] if case and not warn else None
        if not active and not pending and PROGRESS.fullmatch(line):
            progress.update(line)
        case_line = lines
        if pending is not None and not (warn or continuation or not line):
            if SINGLE_RESULT.fullmatch(line):
                status, case_line = line, pending
                recovered += 1
            else:
                ambiguous += 1
            pending = None
        if prefix and ((warn and bool(prefix[1])) or not prefix[1]):
            if pending is not None:
                ambiguous += 1
            pending = lines
        beneath_header = active is not None and lines == active["start"] + 1 and line.startswith("-")
        if status or header or test_count or verdict or (divider and not beneath_header):
            close_block()
        if status:
            if status.startswith("skipped"):
                status = "skipped"
                skipped.add(case_line)
            counts[status] += 1
            if status in ("FAIL", "ERROR", "unexpected success"):
                cases.add(dict(line=case_line, kind=status.lower().replace(" ", "_")))
        elif header:
            active = dict(kind=header[1].lower().replace(" ", "_"), start=lines)
        elif line == TRACEBACK:
            if active is None:
                active = dict(kind="traceback", start=lines)
            active.setdefault("traceback_start", lines)
        elif test_count:
            suites += 1
            summary = dict(line=lines, tests=int(test_count[1]), seconds=float(test_count[2]))
            outcome = None
        elif verdict:
            outcome = dict(line=lines, reported=verdict[1],
                           counts={name.replace(" ", "_"): int(value) for name, value in re.findall(COUNT, line)})
        elif extra_outcome:
            suites += 1
        if line:
            last_content = lines
    close_block()
    if warning_range is not None:
        warning_ranges.add(warning_range)
    observed = sum(counts.values())
    reported = summary["tests"] if summary else None
    reasons = []
    if suites > 1:
        reasons.append("multiple_terminal_summaries")
    if pending is not None or ambiguous:
        reasons.append("unresolved_test_output")
    if summary is None or outcome is None:
        reasons.append("missing_terminal_summary")
    if summary and observed != reported:
        reasons.append("test_tally_mismatch")
    if not ended_with_lf:
        reasons.append("unterminated_last_line")
    if loose_tracebacks and outcome and outcome["reported"] == "OK":
        reasons.append("unattributed_traceback")
    if outcome:
        labels = {"FAIL": "failures", "ERROR": "errors", "skipped": "skipped",
                  "expected failure": "expected_failures", "unexpected success": "unexpected_successes"}
        if any(counts[case] != outcome["counts"].get(label, 0) for case, label in labels.items()):
            reasons.append("outcome_tally_mismatch")
        if (outcome["reported"] == "OK") == any(
                outcome["counts"].get(key, 0) for key in ("failures", "errors", "unexpected_successes")):
            reasons.append("outcome_status_mismatch")
        if exit_code is not None and (outcome["reported"] == "OK") != (exit_code == 0):
            reasons.append("exit_summary_mismatch")
    execution = "unknown" if exit_code is None else "signal_exit" if exit_code < 0 else (
        "exited_zero" if exit_code == 0 else "exited_nonzero")
    verification = "uncertain" if reasons else ("log_consistent" if exit_code is None else "verified")
    return dict(format="unittest", lines=lines, input_bytes=size, source_sha256=digest.hexdigest(),
                results=dict(counts), summary=summary, outcome=outcome, cases=cases.report(),
                skipped=skipped.report(), warnings=warnings.report(), diagnostics=diagnostics.report(),
                verdict="requires_source_check", observed_test_results=observed, reported_test_total=reported,
                execution_status=execution, exit_code=exit_code, verification_status=verification,
                verification_reasons=reasons, recovered_results=recovered,
                progress_symbols=dict(progress),
                warning_locations=warning_ranges.report(), diagnostic_locations=diagnostics.report(),
                source_check="Inspect terminal/diagnostic ranges and the recorded process exit." if verification != "verified" else None)


def bounded_json(report, max_bytes, error):
    rendered = json.dumps(report, separators=(",", ":"))
    if len(rendered) + 1 > max_bytes:  # ASCII JSON, including the final LF.
        raise RetrievalLimit(error)
    return rendered


def line_ranges(selections):
    if not 1 <= len(selections) <= 8:
        raise ValueError("provide 1..8 line ranges")
    ranges = []
    for value in selections:
        selection = re.fullmatch(r"([1-9][0-9]{0,8})(?:-([1-9][0-9]{0,8}))?", value)
        if selection is None:
            raise ValueError("line range must be N or START-END")
        start, end = int(selection[1]), int(selection[2] or selection[1])
        if start > end:
            raise ValueError("line range start exceeds end")
        ranges.append((start, end))
    ranges.sort()
    if any(left[1] >= right[0] for left, right in zip(ranges, ranges[1:])):
        raise ValueError("line ranges must not overlap")
    if sum(end - start + 1 for start, end in ranges) > 100:
        raise ValueError("select at most 100 lines")
    return ranges


def select_lines(stream, selections, max_bytes=4096):
    if not 128 <= max_bytes <= 32768:
        raise ValueError("max bytes must be 128..32768")
    picked = [dict(start=start, end=end, lines=[]) for start, end in line_ranges(selections)]
    digest = hashlib.sha256()
    error = "selected lines exceed byte limit; select narrower ranges"
    lines = size = selected_bytes = 0
    index = 0
    for lines, (raw, size) in enumerate(_read_lines(stream, digest), 1):
        if index == len(picked):
            continue
        target = picked[index]
        if target["start"] <= lines <= target["end"]:
            selected_bytes += len(raw)
            if selected_bytes > max_bytes:
                raise RetrievalLimit(error)
            target["lines"].append(raw.decode("utf-8", "replace"))
            if lines == target["end"]:
                index += 1
    if index != len(picked):
        raise ValueError("selected range extends beyond end of log")
    report = dict(input_bytes=size, source_sha256=digest.hexdigest(), lines=lines, selected=picked)
    return bounded_json(report, max_bytes, error)
