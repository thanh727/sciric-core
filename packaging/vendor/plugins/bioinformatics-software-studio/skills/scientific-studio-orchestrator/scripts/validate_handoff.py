#!/usr/bin/env python3
"""Validate evidence references and gate bookkeeping; never claim scientific verification."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from bootstrap_goal import GATES


def err(errors: list[str], message: str) -> None:
    errors.append(message)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=".")
    p.add_argument("--goal-dir", required=True, help="Existing goal folder, relative to repo or absolute")
    p.add_argument("--for-owner-review", action="store_true",
                   help="Verify the exact artifact and finding journal before Owner handoff")
    p.add_argument("--artifact", help="Reviewed repository-relative output path in EVIDENCE.json")
    p.add_argument("--edrp-journal", default="edrp-journal.json", help="Repository-relative finding journal")
    args = p.parse_args()
    if args.for_owner_review and not args.artifact:
        p.error("--for-owner-review requires --artifact")
    repo = Path(args.repo).expanduser().resolve()
    goal = Path(args.goal_dir)
    if not goal.is_absolute():
        goal = repo / goal
    goal = goal.resolve()
    if not goal.is_dir() or not goal.is_relative_to(repo):
        p.error("--goal-dir must be an existing folder inside --repo")
    status = json.loads((goal / "STATUS.json").read_text(encoding="utf-8"))
    manifest = json.loads((goal / "EVIDENCE.json").read_text(encoding="utf-8"))
    errors: list[str] = []
    mode = status.get("mode")
    if mode not in GATES:
        err(errors, f"Unsupported goal mode: {mode}")
    required = GATES.get(mode, [])
    items = manifest.get("items", [])
    by_id = {}
    for item in items:
        id_ = item.get("id")
        if not id_ or id_ in by_id:
            err(errors, f"Missing or duplicate evidence ID: {id_}")
            continue
        by_id[id_] = item
        rel = item.get("path", "")
        if not rel or Path(rel).is_absolute():
            err(errors, f"Evidence {id_}: path must be repo-relative")
            continue
        evidence = (repo / rel).resolve()
        if not evidence.is_relative_to(repo) or not evidence.is_file():
            err(errors, f"Evidence {id_}: file absent/outside repository: {rel}")
            continue
        expected = item.get("sha256")
        if expected:
            actual = hashlib.sha256(evidence.read_bytes()).hexdigest()
            if actual != expected:
                err(errors, f"Evidence {id_}: SHA-256 mismatch for {rel}")
    for gate in required:
        entry = status.get("gates", {}).get(gate)
        if not entry:
            err(errors, f"Missing required gate: {gate}")
            continue
        gstatus = entry.get("status")
        if gstatus != "PASS":
            err(errors, f"Gate {gate}: {gstatus} (requires PASS for full handoff)")
            continue
        ids = entry.get("evidence_ids", [])
        if not ids:
            err(errors, f"Gate {gate}: PASS without evidence IDs")
        for id_ in ids:
            if id_ not in by_id:
                err(errors, f"Gate {gate}: unknown evidence ID: {id_}")
    b = status.get("baseline", {})
    f = status.get("final", {})
    if status.get("gates", {}).get("baseline_preserved", {}).get("status") == "PASS":
        for count_key in ("project_count", "run_count"):
            before, after = b.get(count_key), f.get(count_key)
            if not isinstance(before, int) or not isinstance(after, int) or before < 0 or after < before:
                err(errors, f"Project/run baseline invalid or decreasing: {count_key} {before} -> {after}")
    if args.for_owner_review:
        from sys import path as import_path
        tools = Path(__file__).resolve().parents[2] / "scientific-campaign-orchestrator" / "scripts"
        import_path.insert(0, str(tools))
        try:
            from edrp import require_gate, reference
            candidate = reference(repo,args.artifact)
            if not any(row.get("path")==candidate["path"] and row.get("sha256")==candidate["sha256"]
                       for row in items):
                raise ValueError("The exact handoff candidate must be registered in EVIDENCE.json")
            require_gate(repo,args.edrp_journal,"HANDOFF",candidate["sha256"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            err(errors,str(error))
        finally:
            import_path.pop(0)
    print(f"Goal: {status.get('goal_id')} | mode: {mode}")
    print(f"Evidence entries: {len(items)} | required gates: {len(required)}")
    print("NOTE: Structural verification only. Scientific and browser claims require independent review.")
    if errors:
        print(f"NOT READY — {len(errors)} issue(s):")
        for line in errors:
            print(f" - {line}")
        raise SystemExit(1)
    if args.for_owner_review:
        print("OWNER_REVIEW_PENDING — exact handoff and finding journal verified; release authority remains with Owner")
    else:
        print("EVIDENCE INDEX AND DECLARED GATES STRUCTURALLY VALID — scientific acceptance remains separate")


if __name__ == "__main__":
    main()
