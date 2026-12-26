"""Deterministic inspection advice and accounting for explicitly bound reads."""

from collections import Counter, defaultdict
import hashlib
import json
import os
import re

from cro_logs import line_ranges

DEFAULT_THRESHOLD = 16 * 1024
SOURCE_LIMIT = 64 * 1024 * 1024
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")


def label(value):
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        raise ValueError("inspection must be an opaque label of 1..64 safe characters")
    return value


def source_digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular source file")
    sha = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(128 * 1024):
            size += len(chunk)
            if size > SOURCE_LIMIT:
                raise ValueError("source exceeds 64 MiB measurement limit")
            sha.update(chunk)
    return size, sha.hexdigest()


def inspection_metadata(key, pseudonym, *, inspection, session, cwd, path, selectors=(), complete=False):
    """Only opaque scope, path and selector identifiers leave this boundary."""
    if not isinstance(inspection, str) or not LABEL.fullmatch(inspection) or not isinstance(cwd, str):
        return {}
    if not isinstance(path, str) or not path or len(path) > 4096:
        return {}
    location = os.path.normpath(os.path.join(cwd, path))
    scope = pseudonym(key, "inspection", (session or cwd) + "\0" + inspection)
    return dict(inspection=scope, source_path=pseudonym(key, "inspection-path", location),
                selector=pseudonym(key, "retrieval-selector", json.dumps(sorted(selectors))),
                inspection_complete=complete is True)


def covered_ranges(requested, prior):
    """Check coverage by the union of validated prior excerpts."""
    coverage = []
    for start, end in sorted(interval for selection in prior for interval in line_ranges([selection])):
        if coverage and start <= coverage[-1][1] + 1:
            coverage[-1] = (coverage[-1][0], max(end, coverage[-1][1]))
        else:
            coverage.append((start, end))
    return all(any(left <= start and end <= right for left, right in coverage)
               for start, end in requested)


def advise(path, *, intent, source_type, threshold=DEFAULT_THRESHOLD, pointers=(), ranges=(),
           previous_hash=None, prior_ranges=(), prior_pointers=()):
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular source file")
    if not 128 <= threshold <= SOURCE_LIMIT:
        raise ValueError("threshold must be 128..67108864 bytes")
    if previous_hash is not None and (not isinstance(previous_hash, str) or not SHA.fullmatch(previous_hash)):
        raise ValueError("invalid previous content SHA-256")
    if len(pointers) > 20 or len(ranges) > 8 or len(prior_ranges) > 8 or len(prior_pointers) > 20:
        raise ValueError("retrieval selection exceeds advisory bounds")
    if any(not isinstance(x, str) or len(x) > 512 for x in (*pointers, *ranges, *prior_ranges, *prior_pointers)):
        raise ValueError("invalid retrieval selector")
    requested_ranges = line_ranges(ranges) if ranges else []
    size = path.stat().st_size
    changed = None
    if previous_hash is not None and size <= SOURCE_LIMIT:
        size, current = source_digest(path)
        changed = current != previous_hash
    strategy = "direct"
    reason = "small_source"
    selections = []
    if intent == "full":
        strategy, reason = "full_source", "complete_evidence_required"
    elif size > SOURCE_LIMIT:
        strategy, reason = "full_source", "source_exceeds_bounded_reader"
    elif ranges:
        if intent != "diagnostics":
            raise ValueError("line selectors require diagnostics intent")
        strategy, reason = "diagnostic_lines", "explicit_diagnostic_ranges"
        selections = list(ranges)
    elif intent == "fields" and pointers and source_type == "json":
        if size > 16 * 1024 * 1024:
            strategy, reason = "full_source", "source_exceeds_json_reader"
        elif size > threshold:
            strategy, reason = "json_projection", "known_fields_on_large_json"
            selections = list(pointers)
    elif intent == "profile" and source_type == "profile":
        strategy, reason = ("full_source", "source_exceeds_json_reader") if size > 16 * 1024 * 1024 else (
            "profile_summary", "explicit_measurement_manifest")
    elif intent == "diagnostics" and source_type == "unittest":
        strategy, reason = "unittest_index", "preserve_test_tally_and_diagnostics"
    elif source_type in ("log", "unittest") and size > threshold:
        strategy, reason = "generic_index", "large_operational_log"
    elif size > threshold or intent in ("fields", "profile", "diagnostics"):
        strategy, reason = "full_source", "insufficient_selection_information"
    if changed is False and selections:
        covered = (covered_ranges(requested_ranges, prior_ranges) if ranges
                   else set(selections) <= set(prior_pointers))
        if covered:
            strategy, reason = "reuse_prior_selection", "same_content_and_covered_selectors"
    return dict(strategy=strategy, reason=reason, source_type=source_type, input_bytes=size,
                threshold_bytes=threshold, source_changed=changed, selectors=selections,
                expected_processing="direct_read" if strategy in ("direct", "full_source") else (
                    "reuse" if strategy == "reuse_prior_selection" else "additional_local_processing"),
                verification="Confirm required evidence and original execution status.")


def account(rows, *, day=None):
    """Compare explicit completed inspections with a single versioned source."""
    inspections = defaultdict(list)
    for row in rows:
        data = row["data"]
        if data.get("inspection"):
            inspections[data["inspection"]].append(row)
    summary = Counter()
    last_source = {}
    for row in rows:
        data = row["data"]
        if not data.get("inspection") or not data.get("source_path") or not data.get("source") or data["exit"] != 0:
            continue
        path = (row.get("session") or row.get("project"), data["source_path"])
        previous = last_source.get(path)
        if previous and previous[0] != data["inspection"] and (day is None or row.get("day") == day):
            field = "same_version_across_inspections" if previous[1] == data["source"] else "changes_between_inspections"
            summary[field] += 1
        last_source[path] = (data["inspection"], data["source"])
    for entries in inspections.values():
        if day is not None and not any(row.get("day") == day for row in entries):
            continue
        records = [row["data"] for row in entries]
        summary["inspections"] += 1
        versions = {d.get("source") for d in records if d.get("source")}
        paths = {d.get("source_path") for d in records if d.get("source_path")}
        if len(paths) == 1 and len(versions) > 1:
            summary["changed_inspections"] += 1
        observed_sources = Counter(d.get("source_path") for d in records if d.get("source_path"))
        summary["repeated_source_observations"] += sum(n-1 for n in observed_sources.values())
        repeated = Counter((d["source"], d["selector"], d["view"])
                           for d in records if d.get("source") and d.get("selector") and d["exit"] == 0)
        summary["confirmed_same_version_retrievals"] += sum(n-1 for n in repeated.values())
        completed = records[-1].get("inspection_complete") is True and (
            day is None or entries[-1].get("day") == day)
        baselines = {d.get("source_bytes") for d in records}
        all_counts = all(d.get("output_bytes") is not None for d in records)
        summary["known_operations"] += len(records)
        bound_diagnostics = sum(d.get("diagnostic") == "output_limit" and d["exit"] == 2 for d in records)
        summary["observed_bound_diagnostics"] += bound_diagnostics
        summary["full_fallbacks_observed"] += sum(d["view"] == "full_fallback" for d in records)
        summary["known_retrieved_bytes"] += sum(d["output_bytes"] for d in records if d.get("output_bytes") is not None)
        summary["retrieved_size_observations"] += sum(d.get("output_bytes") is not None for d in records)
        if (completed and len(versions) == len(paths) == len(baselines) == 1 and None not in baselines
                and all_counts and all(d.get("source") and d.get("source_path") for d in records)
                and (all(d["exit"] == 0 or (d["exit"] == 2 and d.get("diagnostic") == "output_limit")
                         for d in records) or records[-1]["view"] == "full_fallback")
                and records[-1]["exit"] == 0):
            summary["comparable_inspections"] += 1
            summary["comparable_bound_diagnostics"] += bound_diagnostics
            original = next(iter(baselines))
            summary["original_bytes"] += original
            summary["combined_bytes"] += sum(d["output_bytes"] for d in records)
    fields = ("inspections", "changed_inspections", "repeated_source_observations", "confirmed_same_version_retrievals",
              "known_operations", "full_fallbacks_observed", "comparable_inspections", "retrieved_size_observations",
              "same_version_across_inspections", "changes_between_inspections",
              "observed_bound_diagnostics", "comparable_bound_diagnostics")
    output = {field: summary[field] for field in fields}
    output["suspected_redundancy"] = None
    output["unobserved_fallbacks"] = None
    output["known_retrieved_bytes"] = summary["known_retrieved_bytes"] if summary["retrieved_size_observations"] else None
    for field in ("original_bytes", "combined_bytes"):
        output[field] = summary[field] if summary["comparable_inspections"] else None
    output["byte_difference"] = (summary["original_bytes"]-summary["combined_bytes"]
                                 if summary["comparable_inspections"] else None)
    return output
