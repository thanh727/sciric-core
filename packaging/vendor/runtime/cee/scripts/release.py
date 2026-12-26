"""Build a reproducible CEE archive from an exact local Git commit."""

import argparse
from contextlib import closing
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from cee.store import digest, encode
from cee.upgrade import MARKER, make_manifest, verify

MARKETPLACE = {
    "name": "cee-local",
    "interface": {"displayName": "CEE Local"},
    "plugins": [{"name": "cee", "source": {"source": "local", "path": "./plugins/cee"},
                 "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                 "category": "Productivity"}],
}
FILES = {"README.md", "AGENTS.md", "CHANGELOG.md", "LICENSE", "SECURITY.md"}
PREFIXES = ("cee/", "adapters/", "docs/", "policy/", "scripts/", "schemas/", "tests/", "examples/", ".codex-plugin/", "skills/")


def archive(repo, requested):
    commit = subprocess.check_output(["git", "-C", repo, "rev-parse", "--verify", requested+"^{commit}"],
                                     text=True).strip()
    contents = subprocess.check_output(["git", "-C", repo, "archive", "--format=tar", commit])
    with tarfile.open(fileobj=io.BytesIO(contents)) as source:
        files = {}
        for item in source:
            if item.isdir():
                continue
            if not item.isfile() or (item.name not in FILES and not item.name.startswith(PREFIXES)):
                if item.name != ".gitignore":
                    raise ValueError("unexpected release file " + item.name)
                continue
            with closing(source.extractfile(item)) as data:
                path = item.name
                if path.startswith((".codex-plugin/", "skills/")):
                    files["plugins/cee/" + path] = data.read()
                else:
                    files[path] = data.read()
    version = json.loads(files["plugins/cee/.codex-plugin/plugin.json"])["version"]
    files[".agents/plugins/marketplace.json"] = (encode(MARKETPLACE) + "\n").encode()
    files["RELEASE.json"] = (encode({"commit": commit, "version": version}) + "\n").encode()
    manifest = make_manifest(files, "cee", version)
    files[MARKER] = (encode(manifest) + "\n").encode()
    verify(files)
    return files, {"commit": commit, "version": version, "manifest": digest(manifest)}


def main():
    import hashlib

    parser = argparse.ArgumentParser()
    parser.add_argument("repository")
    parser.add_argument("revision")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files, identity = archive(args.repository, args.revision)
    with ZipFile(args.output, "x", ZIP_DEFLATED) as zipped:
        for path, data in sorted(files.items()):
            info = ZipInfo(path, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zipped.writestr(info, data, compresslevel=9)
    identity["sha256"] = hashlib.sha256(args.output.read_bytes()).hexdigest()
    identity["files"] = len(files)
    print(json.dumps(identity, sort_keys=True))


if __name__ == "__main__":
    main()
