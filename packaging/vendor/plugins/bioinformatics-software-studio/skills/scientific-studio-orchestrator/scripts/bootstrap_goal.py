#!/usr/bin/env python3
"""Create a non-destructive, evidence-first checkpoint for a scientific software goal."""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

GATES = {
    "BUILD": ["baseline_preserved", "source_data", "scientific_design", "tool_registry", "real_execution", "manual_gui", "scientific_validation", "regression", "reporting"],
    "REPAIR": ["baseline_preserved", "reproduction", "repair", "regression", "reporting"],
    "EVALUATE": ["baseline_preserved", "evidence_review", "reporting"],
    "RELEASE": ["baseline_preserved", "full_regression", "manual_gui", "provenance", "reporting"],
}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", default=".", help="Repository root")
    p.add_argument("--slug", required=True, help="New safe goal slug")
    p.add_argument("--title", required=True)
    p.add_argument("--mode", choices=GATES, default="BUILD", type=str.upper)
    args = p.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,63}", args.slug):
        p.error("--slug must be lower-case kebab-case, 2-64 characters")
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        p.error("--repo must be an existing directory")
    goal = repo / ".development" / "bioinformatics-studio" / args.slug
    if goal.exists():
        p.error(f"Refusing to overwrite existing goal: {goal}")
    goal.mkdir(parents=True)
    utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    status = {
        "schema_version": "1.0",
        "goal_id": args.slug,
        "title": args.title,
        "mode": args.mode,
        "state": "IN_PROGRESS",
        "created_utc": utc,
        "current_stage": "baseline",
        "last_verified_commit": None,
        "next_action": "Inspect actual repository and project/run baseline; create goal contract.",
        "baseline": {"project_count": None, "run_count": None},
        "final": {"project_count": None, "run_count": None},
        "gates": {k: {"status": "NOT_RUN", "evidence_ids": [], "notes": ""} for k in GATES[args.mode]},
    }
    (goal / "STATUS.json").write_text(json.dumps(status, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (goal / "EVIDENCE.json").write_text(json.dumps({"schema_version": "1.0", "items": []}, indent=2) + "\n", encoding="utf-8")
    templates = {
        "TASK.md": f"# {args.title}\n\n## Scientific/user goal\n\n## Scope and exclusions\n\n## Input modality and verified dataset\n\n## Tool reuse and missing capabilities\n\n## Manual research journey\n\n## Acceptance criteria and validation level\n\n## Authorized boundaries\n",
        "DECISIONS.md": "# Decisions\n\nRecord only material scientific/methodological/engineering trade-offs, with evidence.\n",
        "RESUME.md": f"# Resume {args.slug}\n\nLast verified commit: NOT_YET_RECORDED\nCurrent milestone: baseline\nNext action: Inspect actual state and protect prior projects/results.\nDo not claim unattended background execution.\n",
        "OWNER_SUMMARY_VI.md": f"# {args.title} — Owner Summary\n\nTrạng thái: CHƯA NGHIỆM THU\n\n## Chức năng thực sự hoạt động\n\n## Bằng chứng khoa học và kỹ thuật\n\n## Các project được bảo toàn\n\n## Giới hạn và việc còn lại\n\n## Một điểm vào nghiệm thu\n",
        "TECHNICAL_REPORT.md": f"# {args.title} — Technical & Scientific Report\n\n## Methods, data and versions\n\n## Implemented reusable capabilities\n\n## Actual execution results\n\n## Scientific validity and uncertainties\n\n## Tests and regressions\n",
        "HANDOFF.md": f"# {args.title} — Handoff\n\nStatus: IN_PROGRESS\n\nArtifacts and owner entry point: NOT_YET_AVAILABLE\n",
    }
    for filename, body in templates.items():
        (goal / filename).write_text(body, encoding="utf-8")
    print(f"Created non-destructive goal checkpoint: {goal}")
    print("All gates start NOT_RUN. Verify before setting PASS.")


if __name__ == "__main__":
    main()
