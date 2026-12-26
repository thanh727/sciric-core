"""Deterministic module discovery and routing."""

from copy import deepcopy
import json
from pathlib import Path

from .contracts import module_manifest, task_request

ROOT = Path(__file__).resolve().parent.parent


def load_json(path):
    return json.loads(Path(path).read_text())


def discover(root):
    root = Path(root)
    locations = [root / ".codex-plugin/plugin.json", root / "plugin.json"]
    for candidate in sorted((root / "plugins").glob("*/")):
        locations.extend((candidate / ".codex-plugin/plugin.json", candidate / "plugin.json"))
    identities = {}
    for path in locations:
        if not path.is_file():
            continue
        data = load_json(path)
        name, version = data["name"], data["version"]
        directory = path.parent.parent if path.parent.name == ".codex-plugin" else path.parent
        if name in identities and identities[name] != (version, directory):
            raise ValueError(f"duplicate plugin ID: {name}")
        identities[name] = (version, directory)
    return identities


class Registry:
    def __init__(self, manifests, disabled=()):
        self.modules = {}
        self.disabled = set(disabled)
        for value in manifests:
            manifest = module_manifest(value)
            name = manifest["id"]
            if name in self.modules:
                raise ValueError(f"duplicate module ID: {name}")
            self.modules[name] = deepcopy(manifest)
        for name in self.modules:
            self.dependencies(name)

    def dependencies(self, name, trail=()):
        if name in trail:
            raise ValueError(f"dependency cycle: {' -> '.join((*trail, name))}")
        if name not in self.modules:
            raise ValueError(f"unknown module: {name}")
        needed = set(self.modules[name]["dependencies"])
        for dependency in self.modules[name]["dependencies"]:
            needed.update(self.dependencies(dependency, (*trail, name)))
        return needed

    def route(self, request, host_features, available):
        request = task_request(request)
        target, capability = request["module"], request["capability"]
        ready = {name for name, manifest in self.modules.items()
                 if name in available and name not in self.disabled
                 and set(manifest["host_requires"]) <= host_features}
        candidates = [
            name for name, manifest in self.modules.items()
            if (target is None or name == target) and capability in manifest["entrypoints"]
            and name in ready and self.dependencies(name) <= ready
        ]
        if len(candidates) != 1:
            reason = "no available matching module" if not candidates else "ambiguous route; specify module"
            raise ValueError(reason)
        manifest = self.modules[candidates[0]]
        return deepcopy(manifest), manifest["entrypoints"][capability]
