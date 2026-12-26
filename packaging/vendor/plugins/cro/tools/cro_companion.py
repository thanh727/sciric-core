"""CRO-FIRST companion scheduler entry point using the canonical learning report."""

import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path

from cro_learning import _context, day_bounds, evaluate, snapshot
from cro_observe_store import ZONE, atomic_write, private_directory
from cro_version import VERSION


def report(db, home, day, *, provisional=False, activation=None):
    left, right = day_bounds(day)
    phases = {}
    if activation is None:
        activation = _context(home)[0]
    windows = (("pre_policy", left, min(activation, right)),
               ("post_policy", max(activation, left), right)) if activation else (("policy_unknown",left,right),)
    for phase, start, end in windows:
        if start < end:
            part = evaluate(db, home, start, end)["cumulative"]
            phases[phase] = {"invocations": part["invocations"], "adoption": part["adoption"]}
    return dict(schema=2, day=day.isoformat(), report_processor_version=VERSION,
                report_basis="derived_from_retained_evidence",
                status="provisional" if provisional else "completed_day", phases=phases)


def publish_companion(home, data):
    # Keep all pre-upgrade companion files at their published paths.
    parent = private_directory(home / "cro-first-review")
    existing = parent / "daily" / (data["day"] + ".json")
    folder = private_directory(parent / "daily")
    if existing.is_file() and json.loads(existing.read_bytes()).get("report_processor_version") != VERSION:
        folder = private_directory(folder / VERSION)
    stem = data["day"]
    text = [f"# CRO-FIRST daily review · {stem}", "", f"Record status is {data['status']}.", "",
            "| Phase | Routine | Controlled | Unknown | Diagnostics | Candidates | Verified misses |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for phase, group in data["phases"].items():
        row, adoption = group["invocations"], group["adoption"]
        text.append(f"| {phase} | {row['routine']} | {row['controlled']} | {row['unknown']} | "
                    f"{row['diagnostic']} | {adoption['size_candidates']} | {adoption['verified_policy_misses']} |")
    artifacts = {".json": (json.dumps(data,indent=2)+"\n").encode(), ".md": ("\n".join(text)+"\n").encode()}
    for suffix, body in artifacts.items():
        path = folder/(stem+suffix)
        if not path.is_file() or path.read_bytes() != body:
            atomic_write(path, body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--day", type=date.fromisoformat)
    args = parser.parse_args()
    today = datetime.now(ZONE).date()
    os.umask(0o077)
    if args.day and args.day > today:
        parser.error("choose an observed calendar day")
    with snapshot(args.state) as db:
        activation = _context(args.state)[0]
        if args.day:
            days = [args.day]
        else:
            native_days = [date.fromisoformat(p.stem) for p in (args.state/"reports").glob("????-??-??.json")]
            # Retain historical originals. Scheduler only refreshes the current and most recent completed day.
            days = sorted({today} | ({max(native_days)} if native_days else set()))
        for day in days:
            publish_companion(args.state, report(db,args.state,day,provisional=day==today,activation=activation))
    print(json.dumps({"days":[d.isoformat() for d in days],"processor_version":VERSION}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
