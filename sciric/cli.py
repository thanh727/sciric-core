"""Command-line entry point for the installed SciRIC Core."""

import argparse
import json
import os
from pathlib import Path
import sys
from subprocess import SubprocessError
from zipfile import BadZipFile

from . import VERSION
from .codex import Codex
from .contracts import json_digest, task_request
from .execution import request_authorization, run as execute
from .registry import ROOT, Registry, load_json
from .state import locked, put_json, require_active_release, state_root


def settings(root):
    config = root / "settings.json"
    return load_json(config) if config.exists() else {"disabled": []}


def dispatch(args):
    root = state_root()
    if args.command == "runtime":
        if args.component == "lifecycle":
            from .lifecycle import dispatch as lifecycle
            return lifecycle(root, args.arguments)
        from .runtime import launch
        return launch(root, args.component, args.arguments)
    if args.command in {"update", "rollback", "uninstall"}:
        from .installer import manage
        return manage(args, root)
    if args.command == "run":
        request = task_request(load_json(args.request))
        if request["module"] in {"seb", "com"} or args.lookup:
            raise ValueError("the requested optional service is unavailable in Open Beta")
        delivery = load_json(args.result) if args.result is not None else None
        if args.result is not None and type(delivery) is not dict:
            raise ValueError("host delivery must be a JSON object")
        return execute(root, request, lambda: native_route(root, request), workspace=Path.cwd().resolve(),
                       resume=args.resume, repair=args.repair, delivery=delivery)
    config = settings(root)
    registry = Registry(load_json(ROOT / "catalog/modules.json"), config.get("disabled", []))
    if args.command in {"enable", "disable"}:
        if args.module not in registry.modules:
            raise ValueError(f"unknown Core module: {args.module}")
        with locked(root):
            config = settings(root)
            enabled = args.command == "enable"
            disabled = set(config.get("disabled", []))
            if enabled:
                disabled.discard(args.module)
            else:
                disabled.add(args.module)
            config["disabled"] = sorted(disabled)
            put_json(root / "settings.json", config)
        return {"module": args.module, "enabled": enabled}
    host = Codex()
    availability = host.inspect(deep=args.command == "doctor")
    if args.command == "modules":
        return [item | {"enabled": name not in registry.disabled, "native": availability.get(name, "unavailable")}
                for name, item in sorted(registry.modules.items())]
    if args.command in {"status", "doctor"}:
        return {"version": VERSION, "native": availability, "disabled": sorted(registry.disabled),
                "seb_client_enabled": False,
                "host": host.capabilities(), "state": str(root)}


def native_route(root, request):
    require_active_release(root, ROOT)
    registry = Registry(load_json(ROOT / "catalog/modules.json"), settings(root).get("disabled", []))
    host = Codex()
    available = {name for name, status in host.inspect().items() if status == "ready"} - {"seb"}
    module, invocation = registry.route(request, {"tools"}, available)
    dependencies = registry.dependencies(module["id"])
    names = sorted({module["id"], *dependencies})
    for name in names:
        host.verify_tree(name)
    receipt = root / "dependency-receipts" / f"{ROOT.name}.json"
    tools = load_json(receipt) if receipt.is_file() else {}
    lifecycle = root / "lifecycle/registration.json"
    if lifecycle.is_file() and "cro" in load_json(lifecycle)["components"] and "cro" not in registry.disabled:
        tools["cro_home"] = str(root / "cro-observe")
    return dict(
        display={"module": module["id"], "module_version": module["version"], "invocation": invocation,
                 "release_path": str(ROOT), "public_tools": tools},
        pin=json_digest({"module": module, "native_pins": {name: host.lock.get(name) for name in names}}),
        authorization=request_authorization(request),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sciric")
    parser.add_argument("--version", action="version", version=VERSION)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("status", "modules", "doctor"):
        commands.add_parser(command)
    for command in ("rollback", "uninstall"):
        operation = commands.add_parser(command)
        operation.add_argument("--expect-active", help=argparse.SUPPRESS)
        if command == "rollback":
            operation.add_argument("--expect-previous", help=argparse.SUPPRESS)
    for command in ("enable", "disable"):
        commands.add_parser(command).add_argument("module")
    runtime = commands.add_parser("runtime", help="invoke a bundled local component")
    runtime.add_argument("component", choices=("cee", "cro-observe", "lifecycle"))
    runtime.add_argument("arguments", nargs=argparse.REMAINDER)
    run = commands.add_parser("run")
    run.add_argument("request")
    action = run.add_mutually_exclusive_group()
    action.add_argument("--lookup", action="store_true")
    action.add_argument("--resume", action="store_true", help="continue the existing native checkpoint")
    action.add_argument("--repair", metavar="FINDING", help="open a new checkpoint for an existing finding")
    action.add_argument("--result", metavar="DELIVERY.json", help="submit the active host's result")
    update = commands.add_parser("update")
    update.add_argument("archive")
    update.add_argument("--sha256", required=True)
    update.add_argument("--expect-active", help=argparse.SUPPRESS)
    update.add_argument("--skip-public-deps", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        result = dispatch(args)
    except (KeyError, ValueError, OSError, SubprocessError, BadZipFile) as error:
        print(f"sciric: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0
