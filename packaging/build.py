"""Build the deterministic, allowlisted Core candidate archive."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP = b"""import sys
from sciric.installer import bootstrap
raise SystemExit(bootstrap(sys.argv[0], sys.argv[1:]))
"""


def build(output):
    paths = sorted(ROOT.glob("sciric/*.py")) + [
        ROOT / "catalog/modules.json",
        ROOT / "catalog/host-lock.json",
        ROOT / "catalog/upstream.json",
        ROOT / "catalog/open-beta-capabilities.json",
        ROOT / "catalog/bundle-lock.json",
        ROOT / "catalog/upstream-host-lock.json",
        ROOT / "LICENSE",
        ROOT / "README.md",
        ROOT / "CHANGELOG.md",
    ]
    capability_lock = json.loads((ROOT / "catalog/open-beta-capabilities.json").read_text())
    catalog = json.loads((ROOT / "catalog/modules.json").read_text())
    capability_rows = [
        {"module": plugin["id"], "capability": capability, "entrypoint": entrypoint,
         "version": plugin["version"]}
        for plugin in catalog if plugin["id"] != "seb"
        for capability, entrypoint in plugin["entrypoints"].items()
    ]
    if (capability_rows != capability_lock["capabilities"] or len(capability_rows) != 26
            or len({row["entrypoint"] for row in capability_rows}) != 26):
        raise ValueError("catalog differs from the 26-capability Open Beta baseline")
    files = {"__main__.py": BOOTSTRAP}
    for path in paths:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"unsafe or missing source: {path.name}")
        files[path.relative_to(ROOT).as_posix()] = path.read_bytes()
    for license_file in sorted((ROOT / "packaging/licenses").glob("*.txt")):
        if license_file.is_symlink():
            raise ValueError("unsafe bundled license")
        files["licenses/" + license_file.name] = license_file.read_bytes()
    files["bin/sciric"] = (ROOT / "packaging/sciric").read_bytes()
    native = ROOT / "packaging/native"
    for path in sorted(native.rglob("*.json")):
        files["native/" + path.relative_to(native).as_posix()] = path.read_bytes()
    files["native/plugins/sciric-unified/skills/sciric/SKILL.md"] = (
        ROOT / "skills/sciric/SKILL.md"
    ).read_bytes()
    for name in ("python.lock", "package.json", "package-lock.json"):
        files["dependencies/" + name] = (ROOT / "packaging/dependencies" / name).read_bytes()
    lock = json.loads((ROOT / "catalog/host-lock.json").read_text())
    for name, expected in lock["eb"]["bundled_files"].items():
        path = ROOT / "packaging/editorial-board" / name
        if path.is_symlink():
            raise ValueError(f"unsafe Editorial Board source: {name}")
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != expected:
            raise ValueError(f"Editorial Board release digest differs: {name}")
        files["native/plugins/editorial-board/" + name] = payload
    vendor = ROOT / "packaging/vendor"
    bundle = json.loads((ROOT / "catalog/bundle-lock.json").read_text())
    actual = {path.relative_to(vendor).as_posix() for path in vendor.rglob("*") if path.is_file()}
    if bundle["schema"] != "1.0" or actual != bundle["files"].keys():
        raise ValueError("bundled source tree differs from its lockfile")
    for name, expected in bundle["files"].items():
        path = vendor / name
        if path.is_symlink() or not path.resolve().is_relative_to(vendor.resolve()):
            raise ValueError(f"unsafe bundled source: {name}")
        payload = path.read_bytes()
        if sha256(payload).hexdigest() != expected:
            raise ValueError(f"bundled source bytes differ: {name}")
        destination = "native/" + name if name.startswith("plugins/") else name
        if destination in files:
            raise ValueError(f"duplicate bundled path: {destination}")
        files[destination] = payload
    for module, pin in lock.items():
        if not pin.get("bundle") or "runtime_tree_sha256" not in pin:
            continue
        plugin = vendor / "plugins" / pin["plugin"]
        ignored = set(pin.get("runtime_marker_exclusions", []))
        observed = sha256()
        for path in sorted(plugin.rglob("*")):
            relative = path.relative_to(plugin).as_posix()
            if path.is_file() and relative not in ignored:
                name = path.relative_to(vendor).as_posix()
                observed.update(f"{relative}\0{bundle['files'][name]}\n".encode())
        if observed.hexdigest() != pin["runtime_tree_sha256"]:
            raise ValueError(f"bundled plugin tree differs from the host pin: {module}")
    manifest = {name: sha256(value).hexdigest() for name, value in files.items()}
    files["release-manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w") as archive:
        for name, value in sorted(files.items()):
            member = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, value, compress_type=ZIP_STORED)
    return sha256(output.read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(f"{build(args.output)}  {args.output.name}")
