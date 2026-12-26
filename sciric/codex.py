"""Read Codex's native plugin registrations without altering host state."""

from hashlib import sha256
import os
import shutil
import tomllib
from pathlib import Path

from .contracts import SCHEMA, digest, host_capabilities
from .registry import ROOT, discover, load_json


def configuration(home):
    path = home / "config.toml"
    return tomllib.loads(path.read_text()) if path.is_file() else {}


class Codex:
    def __init__(self, home=None, lock=None):
        self.home = Path(home or os.environ.get("CODEX_HOME", Path.home() / ".codex-sciric-open-beta")).resolve()
        self.lock = lock if lock is not None else load_json(ROOT / "catalog/host-lock.json")
        self.config = configuration(self.home)

    def capabilities(self):
        return host_capabilities(dict(
            schema=SCHEMA, host="codex-cli" if shutil.which("codex") else "standalone",
            topics=False, tools=True, model_selection=False, install=False, usage=False,
            workers=False, limits=["Native skill execution and permission checks belong to the active Codex host."],
        ))

    def _root(self, pin, market):
        return self.home / "plugins/cache" / market / pin["plugin"] / pin["version"]

    def _markets(self, pin):
        plugin = pin["plugin"]
        return sorted(key.partition("@")[2] for key, value in self.config.get("plugins", {}).items()
                      if key.split("@", 1)[0] == plugin and value.get("enabled") is True)

    def verify_tree(self, module):
        pin = self.lock.get(module, {})
        if module not in self.lock:
            return
        market, = self._markets(pin)
        expected = pin.get("reuse_tree_sha256", {}).get(
            market, pin.get("runtime_tree_sha256", pin.get("installed_tree_sha256"))
        )
        if expected is None:
            return
        root = self._root(pin, market)
        observed = sha256()
        ignored = set(pin.get("runtime_marker_exclusions", []))
        paths = sorted(root.rglob("*"))
        for path in paths:
            relative = path.relative_to(root).as_posix()
            if ("__pycache__" in path.parts or path.suffix == ".pyc" or path.name == ".DS_Store"
                    or relative in ignored):
                continue
            if path.is_symlink():
                raise ValueError(f"{module}: unexpected symbolic link in the pinned plugin")
            if path.is_file():
                observed.update(f"{relative}\0{digest(path)}\n".encode())
        if observed.hexdigest() != expected:
            raise ValueError(f"{module}: native plugin tree differs from the pinned release")

    def inspect(self, deep=False):
        result = {}
        for module, pin in self.lock.items():
            plugin, market, version = (pin[key] for key in ("plugin", "marketplace", "version"))
            active = self._markets(pin)
            allowed_markets = {market, *pin.get("reuse_marketplaces", [])}
            if len(active) > 1:
                result[module] = "duplicate native registrations"
                continue
            selected_market = active[0] if active else ""
            if selected_market not in allowed_markets:
                result[module] = "pinned native plugin disabled or missing"
                continue
            root = self._root(pin, selected_market)
            path = root / pin["manifest"]
            if not path.is_file() or digest(path) != pin["manifest_sha256"]:
                result[module] = "native manifest differs from pin"
                continue
            if discover(root).get(plugin) != (version, root):
                result[module] = "native plugin identity differs from pin"
                continue
            expected_skills = pin.get("reuse_skill_sha256", {}).get(selected_market, pin["skills"])
            if any(not (candidate := root / "skills" / name / "SKILL.md").is_file()
                   or digest(candidate) != expected_digest
                   for name, expected_digest in expected_skills.items()):
                result[module] = "native skill bytes differ from pin"
                continue
            if any(not (candidate := root / name).is_file() or digest(candidate) != expected_digest
                   for name, expected_digest in pin.get("bundled_files", {}).items()):
                result[module] = "bundled plugin bytes differ from pin"
                continue
            if deep and module != "seb":
                try:
                    self.verify_tree(module)
                except (OSError, ValueError) as error:
                    result[module] = str(error)
                    continue
            result[module] = "ready"
        result["builder-plugin"] = result["cee"]
        result["builder-skill"] = result["cee"]
        return result
