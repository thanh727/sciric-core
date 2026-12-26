"""Metadata-only contracts for local editorial handoffs."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path

OPERATIONS = ("compose", "complete", "revise", "edit", "review", "respond")
MODES = ("single", "board")


def check(workspace, request):
    mode = request.get("mode", "single")
    operation = request["operation"]
    if mode not in MODES or operation not in OPERATIONS:
        raise ValueError("unsupported local mode or operation")
    sources = request["sources"]
    if type(sources) is not list:
        raise ValueError("sources must be a list")
    for source in sources:
        path = Path(source["path"])
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("source must be workspace-relative")
        path = (workspace / path).resolve(strict=True)
        if not path.is_relative_to(workspace):
            raise ValueError("source escapes the workspace")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != source["sha256"]:
                raise ValueError("source revision changed")
    open_ids = request.get("open_findings", [])
    if (type(open_ids) is not list or any(type(item) is not str or not item.strip() for item in open_ids)
            or len(set(open_ids)) != len(open_ids)):
        raise ValueError("open findings must have distinct stable IDs")
    return {"mode":mode, "operation":operation, "verified_sources":len(sources),
            "open_findings":open_ids}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    args = parser.parse_args()
    try:
        data = check(args.workspace.resolve(strict=True), json.loads(args.request.read_text()))
    except (ValueError, TypeError, KeyError, OSError) as problem:
        parser.exit(1, f"editorial: {problem}\n")
    print(json.dumps(data, sort_keys=True))


if __name__ == "__main__":
    main()
