"""Opt-in standalone CEE macOS deployment with independent local rollback."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import tomllib

from cee import cro, learning, service, upgrade
from cee.registry import Registry
from cee.store import encode, scope_key, utc
from scripts.verify_runtime import OFFLINE, inspect, merge_policy, run

LABEL = "org.local.cee-observe"
CRO_LABELS = ("org.local.cro-observe", "org.local.cro-first-daily-review")
CLI = Path("/opt/homebrew/bin/codex")
DESKTOP = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")


def launch(action, *arguments, check=True):
    return subprocess.run(["/bin/launchctl", action, *map(str, arguments)], check=check, capture_output=True,
                          text=True, timeout=20)


def domain():
    return f"gui/{os.getuid()}"


def instructions(home, workspace, previous, block):
    if (home / "AGENTS.override.md").exists():
        raise ValueError("global AGENTS.override.md requires policy review")
    for directory in (workspace, *workspace.parents):
        if directory == home.parent or directory == Path("/"):
            break
        for name in ("AGENTS.override.md", "AGENTS.md"):
            path = directory / name
            if path.exists() and re.search(r"(?i)CEE-LAST|cro:resource-director|CRO-FIRST", path.read_text()):
                raise ValueError("workspace policy requires conflict review")
    return merge_policy(previous, block)


def characterize_cro():
    results = []
    for label, interval in zip(CRO_LABELS, (60, 900)):
        q = launch("print", f"{domain()}/{label}")
        if f"run interval = {interval} seconds" not in q.stdout or not re.search(r"(?m)^\s*last exit code = 0$", q.stdout):
            raise ValueError("existing CRO schedule failed its health gate")
        plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
        results.append(plist.read_bytes())
    return results


def add_agent(state, working, plist):
    stdout = state.directory / "collector.stdout"
    stderr = state.directory / "collector.stderr"
    for path in (stdout, stderr):
        if path.exists() and (path.is_symlink() or path.stat().st_mode & 0o077):
            raise ValueError("collector logs must be owner-only")
    stdout.touch(mode=0o600)
    stderr.touch(mode=0o600)
    # No hooks or live runtime attachment. The only input is enrolled local metadata.
    payload = {"Label": LABEL, "RunAtLoad": True, "StartInterval": 60, "WorkingDirectory": str(working),
               "StandardOutPath": str(stdout), "StandardErrorPath": str(stderr),
               "ProgramArguments": [*OFFLINE, sys.executable, "-B", "-m", "cee", "--state", str(state.directory), "tick"]}
    service.atomic(plist, plistlib.dumps(payload))
    launch("bootstrap", domain(), plist)


def _config(home):
    return tomllib.loads((home / "config.toml").read_text())


def normalized(document):
    return {name: {k: v for k, v in value.items() if k not in ("cee-local", "cee@cee-local")}
            if name in ("plugins", "marketplaces", "plugin_marketplaces") and isinstance(value, dict) else value
            for name, value in document.items()
            if not (name in ("plugins", "marketplaces", "plugin_marketplaces") and isinstance(value, dict)
                    and not (value.keys()-{"cee-local", "cee@cee-local"}))}


def undo(home, state, working, plist, backup, *, expected_policy):
    if plist.exists():
        launch("bootout", f"{domain()}/{LABEL}", check=False)
        if launch("print", f"{domain()}/{LABEL}", check=False).returncode == 0:
            raise RuntimeError("CEE job still registered after rollback")
        plist.unlink()
    config = home / "config.toml"
    old_config = (backup / "config.toml").read_bytes()
    doc = _config(home)
    if "cee@cee-local" in doc.get("plugins", {}):
        run(CLI, home, working, "plugin", "remove", "cee@cee-local")
    current = _config(home)
    if any("cee-local" in current.get(section, {}) for section in ("marketplaces", "plugin_marketplaces")):
        run(CLI, home, working, "plugin", "marketplace", "remove", "cee-local")
    if _config(home) == tomllib.loads(old_config.decode()):
        service.atomic(config, old_config)
    original = (backup / "AGENTS.md").read_bytes()
    policy = home / "AGENTS.md"
    if policy.read_bytes() == expected_policy:
        service.atomic(policy, original)
    elif policy.read_bytes() != original:
        raise RuntimeError("global instructions were edited concurrently and need a scoped rollback")
    launcher = state.directory / "bin" / "cee"
    launcher.unlink(missing_ok=True)


def _post_install(home, state, working, version, scope_file, original, cro_before, activated_at):
    launcher = state.directory / "bin" / "cee"
    metadata = []
    with TemporaryDirectory(prefix="cee-live-metadata-") as directory:
        for client in (CLI, DESKTOP):
            metadata.append(inspect(client, home, Path(directory).resolve(), version))
    timeout = monotonic() + 50
    while monotonic() < timeout:
        check = service.health(state)
        tick = check["last_tick"]
        q = launch("print", f"{domain()}/{LABEL}")
        if (tick and utc(tick["at"]) >= activated_at and tick["status"]=="ok" and tick["sources"] and check["integrity"]=="ok"
            and str(working) in q.stdout and re.search(r"(?m)^\s*last exit code = 0$", q.stdout)):
            break
        sleep(1)
    else:
        raise RuntimeError("no healthy installed scheduler execution was observed")
    guidance = subprocess.check_output([str(launcher), "guidance", str(scope_file), "bounded_retrieval", "codex_local"],
                                       text=True, timeout=15)
    report = subprocess.check_output([str(launcher), "report", (service.datetime.now(service.ZONE).date()
                                                               - service.timedelta(days=1)).isoformat()],
                                     text=True, timeout=15)
    if (not (home / "AGENTS.md").read_bytes().startswith(original)
        or characterize_cro() != cro_before or json.loads(report)["schema"] != service.REPORT_SCHEMA
        or json.loads(guidance)["basis"] != "observed"):
        raise ValueError("installed guidance, CRO preservation, or report failed verification")
    return {"clients": metadata, "collector": tick, "registry_integrity": check["integrity"],
            "guidance_query_available": True, "observed_guidance_count": len(json.loads(guidance)["guidance"]),
            "on_demand_report": True, "cro_jobs_preserved": True, "live_desktop_adoption": None}


def acceptance_gate(candidate, manifest_hash, path):
    if not path or not manifest_hash:
        raise ValueError("initial deployment requires a candidate-bound offline acceptance record")
    if path.stat().st_size > 65536:
        raise ValueError("acceptance record exceeds its bounded size")
    evidence = json.loads(path.read_text())
    release = json.loads((candidate / "RELEASE.json").read_text())
    if (evidence.get("schema")!="cee.deployment-preflight.v1" or evidence.get("manifest")!=manifest_hash
        or evidence.get("commit")!=release["commit"] or evidence.get("external_model_calls")!=0
        or evidence.get("verification_authority")!="deterministic_offline_checks"
        or set(evidence.get("passed",[]))!=upgrade.CEE_GATES):
        raise ValueError("candidate-bound preflight gates are incomplete")
    return evidence


def archive_reverted_install(state):
    marker = json.loads((state.directory / "deployment.json").read_text())
    if marker.get("status")!="rolled_back" or marker.get("registry_preserved") is not True:
        raise ValueError("existing registry has no verified standalone rollback marker")
    releases = state.directory / "previous"
    releases.mkdir(exist_ok=True, mode=0o700)
    if releases.is_symlink() or releases.stat().st_mode & 0o077:
        raise ValueError("previous installations require a private archive")
    current = state.directory / "release"
    archived_manifest = upgrade.verify(upgrade.tree(current))[1] if (current / upgrade.MARKER).is_file() else marker["manifest"]
    archive = releases / ("reverted-" + archived_manifest[:12] + "-" + str(monotonic()).replace(".",""))
    archive.mkdir(mode=0o700)
    for name in ("release", "rollback"):
        original = state.directory / name
        if original.exists():
            if original.is_symlink() or not original.is_dir():
                raise ValueError("invalid previous installation directory")
            original.rename(archive / name)
    backup = archive / "registry-before-recovery.sqlite"
    backup.touch(mode=0o600)
    with state.connection() as source, closing(sqlite3.connect(backup)) as saved:
        source.backup(saved)
        if saved.execute("PRAGMA quick_check").fetchone()[0]!="ok":
            raise ValueError("previous registry backup failed integrity verification")
    service.atomic(archive / "deployment.json", encode(marker | {"archived_manifest":archived_manifest}).encode())


def launcher_directory(state):
    folder=state.directory/"bin"
    folder.mkdir(mode=0o700,exist_ok=True)
    info=folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise ValueError("CEE launcher requires a private local directory")
    return folder


def install(candidate, workspace, source, *, authorization=None, scope=None, expected_manifest, acceptance=None,
            recover=False):
    manifest, candidate_hash = upgrade.verify(upgrade.tree(candidate))
    if manifest["package"]!="cee" or candidate_hash!=expected_manifest:
        raise ValueError("CEE deployment must name the exact candidate manifest")
    if authorization is None:
        # The first install is an explicit local operator action using the platform's
        # authorization workflow. Mechanical evidence is not an Owner or reviewer receipt.
        evidence = acceptance_gate(candidate, candidate_hash, acceptance)
        marker = {"manifest":candidate_hash,"package":"cee","version":manifest["version"],"target":"global",
                  "commit":evidence["commit"],"authority":"operator_initial_install"}
        scope={"workspace":"cee-development","package":"cee","skill":"cee-last",
               "version":manifest["version"],"source_digest":candidate_hash}
    else:
        if scope["source_digest"]!=candidate_hash:
            raise ValueError("CEE authorization must name the exact candidate manifest")
        staged = upgrade.stage(authorization, candidate, "global")
        upgrade._attest(authorization, "approve_rollback", scope, manifest, candidate_hash, "global")
    home = Path.home() / ".codex"
    original = (home / "AGENTS.md").read_bytes()
    configured = instructions(home, workspace, original, (candidate / "policy/cee-last.md").read_bytes())
    previous_config = (home / "config.toml").read_bytes()
    activate_before=tomllib.loads(previous_config.decode())
    if normalized(activate_before)!=activate_before:
        raise ValueError("a CEE plugin or marketplace configuration already exists")
    plist = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    if plist.exists() or launch("print", f"{domain()}/{LABEL}", check=False).returncode==0:
        raise ValueError("existing CEE job requires explicit upgrade handling")
    cro_before = characterize_cro()
    state_path = Path.home() / ".local/share/cee"
    if state_path.exists() and not recover:
        raise ValueError("existing CEE state requires explicit recovery or upgrade handling")
    if authorization is not None:
        marker = upgrade.activate(authorization, "global", staged["manifest"], scope)
    try:
        state = Registry(state_path)
        if recover:
            archive_reverted_install(state)
        working = state.directory / "release"
        shutil.copytree(candidate, working)
        if upgrade.verify(upgrade.tree(working))[1] != candidate_hash:
            raise ValueError("global release copy does not match the approved manifest")
        backup = state.directory / "rollback"
        backup.mkdir(mode=0o700)
        service.atomic(backup / "AGENTS.md", original)
        service.atomic(backup / "config.toml", previous_config)
        service.atomic(backup / "approved-policy.md", configured)
        service.atomic(backup / "deployment.json", encode(marker).encode())
        source_scope = scope | {"workspace": "cee-development"}
        file = state.directory / "cro-scope.json"
        with state.connection() as db:
            existing = db.execute("SELECT scope,path,options FROM enrollments WHERE id='cro-cee-development' AND kind='cro'").fetchone()
        if existing:
            enrolled_project = json.loads(existing[2]).get("project")
            if (not recover or existing[1]!=str(source)
                or enrolled_project!=cro.project_key(cro._key(source), workspace)):
                raise ValueError("enrolled CRO observation source differs from the recovered source")
            source_scope = json.loads(existing[0])
        else:
            cro.enroll_cro(state, "cro-cee-development", source, workspace, source_scope)
        service.atomic(file, encode(source_scope).encode())
        probe = cro.poll(state, "cro-cee-development", service.datetime.now(service.ZONE))
        with state.connection() as db:
            retained = db.execute("SELECT count(*) FROM evidence WHERE scope=? AND basis='observed'",
                                  (scope_key(source_scope),)).fetchone()[0]
        if not probe["read"] and not retained:
            raise ValueError("no actual enrolled CRO observations in the source gate")
        learning.process(state)
        folder = launcher_directory(state)
        launcher = folder / "cee"
        executable = "#!/bin/sh\ncd " + shlex.quote(str(working)) + " || exit 1\nexec " + " ".join(
            shlex.quote(item) for item in (*OFFLINE, sys.executable, "-B", "-m", "cee", "--state", str(state.directory))
        ) + ' "$@"\n'
        service.atomic(launcher, executable.encode())
        launcher.chmod(0o700)
        run(CLI, home, working, "plugin", "marketplace", "add", ".")
        run(CLI, home, working, "plugin", "add", "cee@cee-local")
        if normalized(_config(home)) != activate_before or (home / "AGENTS.md").read_bytes()!=original:
            raise ValueError("global configuration changed unexpectedly during installation")
        service.atomic(home / "AGENTS.md", configured)
        activated_at = utc(service.datetime.now(service.ZONE).isoformat())
        add_agent(state, working, plist)
        verification = _post_install(home, state, working, manifest["version"], file, original, cro_before, activated_at)
    except Exception:
        try:
            if "backup" in locals() and (backup / "approved-policy.md").is_file():
                undo(home, state, working, plist, backup, expected_policy=configured)
                if authorization is None:
                    rolled_back={"status":"rolled_back","manifest":candidate_hash,"registry_preserved":True}
                    service.atomic(state.directory / "deployment.json", encode(rolled_back).encode())
        finally:
            if authorization is not None:
                upgrade.rollback(authorization, "global", marker["transaction"], scope)
        raise
    service.atomic(state.directory / "deployment.json", encode(marker | {"verified": verification}).encode())
    return marker | {"verified": verification}


def rollback(authorization, scope, expected_manifest):
    state = Registry(Path.home() / ".local/share/cee")
    backup = state.directory / "rollback"
    marker = json.loads((backup / "deployment.json").read_text())
    manifest, identity = upgrade.verify(upgrade.tree(state.directory / "release"))
    if identity!=expected_manifest or marker["manifest"]!=identity:
        raise ValueError("rollback must name the exact installed candidate")
    if authorization is not None:
        upgrade._attest(authorization, "approve_rollback", scope, manifest, identity, "global")
    elif marker.get("authority")!="operator_initial_install":
        raise ValueError("rollback requires the authorization registry used at activation")
    undo(Path.home() / ".codex", state, state.directory / "release",
         Path.home() / "Library/LaunchAgents" / (LABEL + ".plist"), backup,
         expected_policy=(backup / "approved-policy.md").read_bytes())
    if authorization is not None:
        return upgrade.rollback(authorization, "global", marker["transaction"], scope)
    result={"status":"rolled_back","manifest":identity,"registry_preserved":True}
    service.atomic(state.directory / "deployment.json", encode(result).encode())
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "rollback"))
    authority=parser.add_mutually_exclusive_group(required=True)
    authority.add_argument("--authorization-state")
    authority.add_argument("--owner-operated-initial",action="store_true")
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--expected-manifest",required=True)
    parser.add_argument("--acceptance",type=Path)
    parser.add_argument("--recover-rolled-back",action="store_true")
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--cro-database", type=Path)
    args = parser.parse_args()
    scope = json.loads(args.scope.read_text()) if args.scope else None
    if args.authorization_state:
        scope_key(scope)
    registry = Registry(args.authorization_state) if args.authorization_state else None
    home = Path.home() / ".local/share"
    if registry is None:
        class OperatorArea:
            directory = home
        lock_area = OperatorArea()
    else:
        lock_area = registry
    with service.lock(lock_area, ".cee-standalone-deployment.lock"):
        if args.action == "install":
            if not all((args.candidate, args.workspace, args.cro_database)):
                parser.error("installer requires local candidate, workspace and CRO database")
            result = install(args.candidate.resolve(strict=True), args.workspace.resolve(strict=True), args.cro_database,
                             authorization=registry, scope=scope, expected_manifest=args.expected_manifest,
                             acceptance=args.acceptance,recover=args.recover_rolled_back)
        else:
            result = rollback(registry,scope,args.expected_manifest)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
