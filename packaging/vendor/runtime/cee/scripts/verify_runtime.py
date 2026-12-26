"""Verify installed CEE discovery and effective instructions without inference."""

import argparse
import json
import os
from pathlib import Path
import queue
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

OFFLINE = ["/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny network*)"]
FEATURES = ["--disable", "remote_plugin", "--disable", "plugin_discovery_prefetch"]
SKILL = "cee:cee-last"
BUILDERS = ("cee:cee-build-skill", "cee:cee-build-plugin")
CEE_START = re.compile(rb"^<!-- CEE-LAST managed block v[1-9][0-9]* -->$", re.MULTILINE)
CRO_END = b"<!-- End CRO Observe managed instructions -->"


def run(binary, home, cwd, *args):
    env = os.environ | {"CODEX_HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([*OFFLINE, str(binary), *map(str, args)], cwd=cwd, env=env,
                            capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise RuntimeError(f"{Path(binary).name} {args[0]} exited {result.returncode}: {result.stderr[-400:]}")
    return result.stdout


def merge_policy(original, policy):
    if original.count(CRO_END) != 1 or len(CEE_START.findall(policy)) != 1 or CEE_START.search(original):
        raise ValueError("expected one preserved CRO-First block and no existing CEE-LAST block")
    separator = b"\n" if original.endswith(b"\n") else b"\n\n"
    return original + separator + policy.rstrip(b"\n") + b"\n"


def inspect(binary, home, workspace, version, *, expected=True):
    env = os.environ | {"CODEX_HOME": str(home)}
    q = subprocess.Popen([*OFFLINE, str(binary), "app-server", "--listen", "stdio://", *FEATURES],
                         cwd=workspace, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True)
    box = queue.Queue()

    def drain():
        for line in q.stdout:
            try:
                box.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        box.put(None)

    Thread(target=drain, daemon=True).start()

    def call(method, params=None, ident=None):
        request = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            request["params"] = params
        if ident is not None:
            request["id"] = ident
        q.stdin.write(json.dumps(request) + "\n")
        q.stdin.flush()
        if ident is None:
            return None
        while True:
            reply = box.get(timeout=25)
            if reply is None:
                raise RuntimeError("offline metadata session exited")
            if reply.get("id") == ident:
                if "result" not in reply:
                    raise RuntimeError("offline metadata query failed " + method)
                return reply["result"]

    try:
        call("initialize", {"clientInfo": {"name": "cee-offline", "version": "1"}}, 1)
        call("initialized")
        listing = call("skills/list", {"cwds": [str(workspace)], "forceReload": True}, 2)["data"]
        expected_skills = (SKILL, *BUILDERS) if version in {'0.3.0','0.3.1','0.3.2','0.3.3'} else (SKILL,)
        for qualified in expected_skills:
            skills = [item for item in listing[0]['skills'] if item['name'] == qualified and item['enabled']]
            if expected:
                cache = home / 'plugins/cache/cee-local/cee' / version / 'skills' / qualified.split(':')[1] / 'SKILL.md'
                if len(skills) != 1 or Path(skills[0]['path']).resolve() != cache.resolve(strict=True):
                    raise ValueError(f'exact discovery failed for {qualified}')
            elif skills:
                raise ValueError(f'{qualified} survived removal')
    finally:
        q.stdin.close()
        try:
            q.wait(timeout=3)
        except subprocess.TimeoutExpired:
            q.terminate()
            q.wait(timeout=3)
        q.stdout.close()
    prompt = json.dumps(json.loads(run(binary, home, workspace, "debug", "prompt-input", *FEATURES)))
    policy = "## CEE-LAST" in prompt and ("At an eligible task or milestone close" in prompt or "Use `$cee:cee-last` for eligible work" in prompt)
    cro = "CRO-FIRST Resource Policy" in prompt and "cro:resource-director" in prompt
    if policy != expected or not cro:
        raise ValueError("effective instructions verification failed")
    return {"client": run(binary, home, workspace, "--version").strip(), "skill": expected,
            "skills": list(expected_skills) if expected else [], "exact_cache_version": version if expected else None, "cee_last_guidance": policy, "cro_first_guidance": cro}


def isolated(binary, release, global_policy, version):
    with TemporaryDirectory(prefix="cee-verify-runtime-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        workspace = root / "workspace"
        home.mkdir(mode=0o700)
        workspace.mkdir()
        instructions = home / "AGENTS.md"
        instructions.write_bytes(global_policy)
        run(binary, home, release, "plugin", "marketplace", "add", ".")
        run(binary, home, release, "plugin", "add", "cee@cee-local")
        instructions.write_bytes(merge_policy(global_policy, (release / "policy/cee-last.md").read_bytes()))
        installed = inspect(binary, home, workspace, version)
        run(binary, home, release, "plugin", "remove", "cee@cee-local")
        run(binary, home, release, "plugin", "marketplace", "remove", "cee-local")
        instructions.write_bytes(global_policy)
        rolled_back = inspect(binary, home, workspace, version, expected=False)
        return {"installed": installed, "rollback": rolled_back, "exact_policy_restore": instructions.read_bytes()==global_policy}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("release", type=Path)
    parser.add_argument("policy", type=Path)
    parser.add_argument("binaries", nargs="+", type=Path)
    args = parser.parse_args()
    release = args.release.resolve()
    version = json.loads((release / "RELEASE.json").read_text())["version"]
    results = [isolated(binary, release, args.policy.read_bytes(), version) for binary in args.binaries]
    print(json.dumps({"runtime_checks": results, "external_model_calls": 0, "live_desktop_adoption": None}, indent=2))


if __name__ == "__main__":
    main()
