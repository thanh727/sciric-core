"""Reconcile only SciRIC-owned registrations through the native Codex CLI."""

import os
from pathlib import Path
import shutil
import subprocess

from .codex import Codex, configuration
from .contracts import digest, sha256
from .registry import load_json

MARKET = "sciric-unified-local"
CORE = "sciric-unified"
EB = "editorial-board"


def command(home, *args):
    codex = shutil.which("codex")
    if codex is None:
        raise ValueError("Codex CLI is required to manage its native plugins")
    result = subprocess.run([codex, "plugin", *args], env=os.environ | {"CODEX_HOME": str(home)},
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        detail = result.stderr.strip().splitlines()
        raise ValueError(f"Codex plugin {' '.join(args[:2])} failed: {detail[-1] if detail else result.returncode}")


def manifest_plugins(source):
    manifest = load_json(source / ".agents/plugins/marketplace.json")
    if manifest["name"] != MARKET:
        raise ValueError("unexpected managed marketplace identity")
    names = set()
    for item in manifest["plugins"]:
        name = item["name"]
        if (not name.replace("-", "").isalnum() or name in names or
                item["source"] != {"path": f"./plugins/{name}", "source": "local"}):
            raise ValueError("unexpected bundled plugin entry")
        names.add(name)
    return names


def owned(home, root):
    config = configuration(home)
    marketplace = config.get("marketplaces", {}).get(MARKET, {})
    if marketplace:
        source = Path(marketplace.get("source", "")).resolve()
        releases = root / "releases"
        if (marketplace.get("source_type") != "local" or source.name != "native"
                or source.parent.parent != releases or not sha256(source.parent.name)
                or not (source.parent / "release-manifest.json").is_file() or not source.is_dir()):
            raise ValueError(f"{MARKET} refers to a source outside this SciRIC installation")
    native_plugins = config.get("plugins", {})
    present = {key.partition("@")[0] for key in native_plugins
               if key.partition("@")[2] == MARKET}
    if present and not marketplace:
        raise ValueError("SciRIC plugin registrations have no owned marketplace source")
    if marketplace and not present <= manifest_plugins(Path(marketplace["source"])):
        raise ValueError("the managed marketplace contains a registration outside SciRIC's release")
    return config, marketplace, present


def plan(home, root, release):
    config, marketplace, present = owned(home, root)
    source = release / "native" if release else None
    plugins = config.get("plugins", {})
    wanted = manifest_plugins(source) if source else set()
    reused = set()
    if source:
        lock = load_json(release / "catalog/host-lock.json")
        records = {pin["plugin"]: name for name, pin in lock.items() if pin.get("bundle")}
        for plugin in sorted(wanted):
            foreign = [key for key in plugins if key.startswith(plugin + "@")
                       and key != f"{plugin}@{MARKET}" and plugins[key].get("enabled") is True]
            if not foreign:
                continue
            module = records.get(plugin)
            if module is None or len(foreign) != 1:
                raise ValueError(f"another marketplace already owns the {plugin} plugin identity")
            pin = lock[module]
            alias = foreign[0].partition("@")[2]
            if alias not in pin.get("reuse_marketplaces", []):
                display = "Editorial Board" if plugin == EB else plugin
                raise ValueError(f"another marketplace already owns the {display} plugin identity")
            alias_lock = {module: pin}
            legacy = Codex(home, alias_lock | {"cee": lock["cee"]})
            # The managed copy may coexist during a repair; check only the alias here.
            legacy.config = legacy.config | {"plugins": {k: v for k, v in plugins.items()
                             if k != f"{plugin}@{MARKET}"}}
            if legacy.inspect(deep=True).get(module) != "ready":
                raise ValueError(f"the standalone {plugin} does not match the release pin")
            reused.add(plugin)
        wanted -= reused
    return config, marketplace, present, source, wanted, reused


def reconcile(home, root, release, prepared=None):
    config, marketplace, present, source, wanted, reuse = prepared or plan(home, root, release)
    plugins = config.get("plugins", {})
    replace = bool(marketplace and marketplace.get("source") != str(source))
    for plugin in sorted(present if replace else present - wanted):
        command(home, "remove", f"{plugin}@{MARKET}")
        present.remove(plugin)
    if replace:
        command(home, "marketplace", "remove", MARKET)
        marketplace = {}
    if source is None:
        return {"managed": [], "reused": []}
    if not marketplace:
        command(home, "marketplace", "add", str(source))
    for plugin in sorted(wanted):
        expected = source / "plugins" / plugin
        version = load_json(expected / ".codex-plugin/plugin.json")["version"]
        target = home / "plugins/cache" / MARKET / plugin / version
        enabled = plugins.get(f"{plugin}@{MARKET}", {}).get("enabled") is True
        if plugin not in present or not enabled or not matches(expected, target):
            if plugin in present:
                command(home, "remove", f"{plugin}@{MARKET}")
            command(home, "add", f"{plugin}@{MARKET}")
        if not matches(expected, target):
            raise ValueError(f"Codex installed bytes differ for {plugin}")
    config = configuration(home).get("plugins", {})
    if any(config.get(f"{plugin}@{MARKET}", {}).get("enabled") is not True for plugin in wanted):
        raise ValueError("a managed SciRIC plugin is not enabled in Codex")
    return {"managed": sorted(wanted), "reused": sorted(reuse)}


def matches(source, target):
    return target.is_dir() and all(
        (path := target / file.relative_to(source)).is_file() and digest(path) == digest(file)
        for file in source.rglob("*") if file.is_file()
    )
