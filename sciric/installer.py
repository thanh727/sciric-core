"""Install immutable releases with an atomic active/previous pointer."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile

from .contracts import digest, sha256, task_result
from .state import locked, put_json, release_pointer, state_root

MAX_TOTAL = 10 * 1024 * 1024


@contextmanager
def maintenance(root, expect_active=None, expect_previous=None):
    """Reserve the handoff journal before taking the lifecycle state lock."""
    with locked(root / "runs", nonblocking=True), locked(root):
        for file in (root / "runs").glob("*.json"):
            if file.is_symlink() or not file.is_file():
                raise ValueError("cannot verify the SciRIC handoff journal")
            result = task_result(json.loads(file.read_text())["result"])
            if result["status"] == "pending":
                raise ValueError("a SciRIC handoff is pending; finish or pause it before maintenance")
        pointer = release_pointer(root)
        if expect_active is not None and (pointer["active"] or "none") != expect_active:
            raise ValueError("the active SciRIC release changed; reload its current state before maintenance")
        if expect_previous is not None and pointer["previous"] != expect_previous:
            raise ValueError("the SciRIC rollback target changed; reload its current state before maintenance")
        recover_native(root)
        yield


def extract(archive_path, destination):
    with ZipFile(archive_path) as archive:
        all_names = set()
        bytes_total = 0
        for member in archive.infolist():
            name = member.filename
            relative = PurePosixPath(name)
            kind = stat.S_IFMT(member.external_attr >> 16)
            if (relative.is_absolute() or ".." in relative.parts or not relative.parts
                    or name != relative.as_posix() or "\\" in name or name in all_names
                    or member.is_dir() or kind not in {0, stat.S_IFREG}):
                raise ValueError(f"unsafe or duplicate archive path: {name}")
            bytes_total += member.file_size
            if bytes_total > MAX_TOTAL:
                raise ValueError("archive exceeds maximum unpacked size")
            all_names.add(name)
        manifest = json.loads(archive.read("release-manifest.json"))
        if type(manifest) is not dict or set(manifest) != all_names - {"release-manifest.json"}:
            raise ValueError("release file list does not match the archive")
        for name in sorted(all_names):
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
            if name != "release-manifest.json" and digest(path) != manifest[name]:
                raise ValueError(f"release file digest mismatch: {name}")


def verify(release):
    if not release.is_dir():
        raise ValueError("release is missing")
    manifest = json.loads((release / "release-manifest.json").read_text())
    for name, expected in manifest.items():
        path = release / name
        if path.is_symlink() or digest(path) != expected:
            raise ValueError(f"installed file digest mismatch: {name}")
    result = subprocess.run([sys.executable, "-B", "-m", "sciric", "--version"], cwd=release,
                            check=True, capture_output=True, text=True, timeout=15,
                            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    return result.stdout.strip()


def install(archive, expected, root, codex_home=None, *, provision_dependencies=False, expect_active=None):
    archive = Path(archive).resolve(strict=True)
    root = Path(root).resolve()
    if not sha256(expected):
        raise ValueError("expected ZIP SHA-256 is invalid")
    with maintenance(root, expect_active):
        releases = root / "releases"
        releases.mkdir(exist_ok=True)
        final = releases / expected
        with tempfile.TemporaryDirectory(prefix="stage-", dir=releases) as temp:
            staging = Path(temp)
            captured = staging / "archive.zip"
            shutil.copyfile(archive, captured)
            if digest(captured) != expected:
                raise ValueError("ZIP SHA-256 does not match")
            fresh = staging / "core"
            fresh.mkdir()
            extract(captured, fresh)
            version = verify(fresh)
            if final.exists():
                if (fresh / "release-manifest.json").read_bytes() != (final / "release-manifest.json").read_bytes():
                    raise ValueError("existing release manifest diverged")
                verify(final)
            else:
                os.replace(fresh, final)
        pointer = release_pointer(root)
        previous = pointer["active"] if pointer["active"] != expected else pointer["previous"]
        if previous is None and pointer["previous"] != expected:
            previous = pointer["previous"]
        if provision_dependencies:
            from .dependencies import provision
            dependencies = provision(root, final)
            if dependencies:
                receipts = root / "dependency-receipts"
                receipts.mkdir(exist_ok=True, mode=0o700)
                put_json(receipts / f"{expected}.json", dependencies)
        home = native_home(root, codex_home)
        native = transition(root, final, pointer, expected, previous, home)
        return {"version": version, "sha256": expected, "state": str(root), "codex": native}


def native_home(root, requested=None):
    binding = root / "native-home.json"
    existing = Path(json.loads(binding.read_text())["home"]) if binding.exists() else None
    if requested is None:
        return existing
    home = Path(requested).expanduser().resolve()
    if existing is not None and existing != home:
        raise ValueError("the SciRIC installation is already bound to a different Codex home")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return home


def recover_native(root):
    journal = root / "native-transition.json"
    if not journal.exists():
        return
    from .native import reconcile
    record = json.loads(journal.read_text())
    home = Path(record["home"])
    active = release_pointer(root)["active"]
    if active not in (record["old"], record["target"]):
        raise ValueError("release pointer conflicts with the unfinished Codex transition")
    committed = active == record["target"] and active != record["old"]
    restore = active if record["was_bound"] or committed else None
    release = root / "releases" / restore if restore else None
    reconcile(home, root, release)
    from .lifecycle import reconcile as reconcile_lifecycle
    reconcile_lifecycle(root, home, release)
    if active is not None and (committed or record["was_bound"]):
        put_json(root / "native-home.json", {"home": str(home)})
    journal.unlink()


def verify_host(release, home):
    from .codex import Codex

    lock = json.loads((release / "catalog/host-lock.json").read_text())
    availability = Codex(home, lock).inspect(deep=True)
    broken = sorted(name for name, status in availability.items() if name != "seb" and status != "ready")
    if broken:
        raise ValueError(f"Codex could not verify the installed Core components: {', '.join(broken)}")


def transition(root, release, pointer, active, previous, home):
    from .native import plan, reconcile
    journal = root / "native-transition.json"
    prepared = plan(home, root, release) if home else None
    if home:
        put_json(journal, {"home": str(home), "old": pointer["active"], "target": active,
                           "was_bound": (root / "native-home.json").is_file()})
    try:
        native = reconcile(home, root, release, prepared) if home else None
        if home:
            from .lifecycle import reconcile as reconcile_lifecycle
            native["lifecycle"] = reconcile_lifecycle(root, home, release)
            if release is not None:
                verify_host(release, home)
        if active:
            activate(root, release, pointer, active, previous)
        else:
            put_json(root / "release.json", pointer | {"active": None, "previous": previous})
        if home:
            put_json(root / "native-home.json", {"home": str(home)})
            journal.unlink()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if home:
            try:
                recover_native(root)
            except (OSError, ValueError, subprocess.SubprocessError) as recovery:
                raise ValueError(f"{error}; Codex recovery could not finish: {recovery}") from recovery
        raise
    return native


def activate(root, release, pointer, active, previous):
    launcher_dir = root / "bin"
    launcher_dir.mkdir(exist_ok=True)
    launcher = launcher_dir / "sciric"
    verified = release / "bin/sciric"
    expected = digest(verified)
    owner = None
    if launcher.is_symlink():
        raise ValueError("existing launcher is a symbolic link")
    if launcher.exists():
        current = digest(launcher)
        for revision in filter(None, pointer.values()):
            manifest_path = root / "releases" / revision / "release-manifest.json"
            if current == json.loads(manifest_path.read_text())["bin/sciric"]:
                owner = revision
                break
        if owner is None:
            raise ValueError("existing launcher is outside the managed releases")
    journal = {"active": pointer["active"], "previous": pointer["previous"],
               "pending": active, "launcher_source": owner}
    put_json(root / "release.json", journal)
    if not launcher.exists() or digest(launcher) != expected:
        with tempfile.TemporaryDirectory(prefix="launcher-", dir=launcher_dir) as scratch:
            staged = Path(scratch) / "sciric"
            shutil.copyfile(verified, staged)
            staged.chmod(0o700)
            os.replace(staged, launcher)
    put_json(root / "release.json", {"active": active, "previous": previous})


def manage(args, root):
    if args.command == "update":
        return install(args.archive, args.sha256, root, provision_dependencies=not args.skip_public_deps,
                       expect_active=args.expect_active)
    with maintenance(root, args.expect_active, getattr(args, "expect_previous", None)):
        pointer = release_pointer(root)
        if args.command == "rollback":
            previous = pointer["previous"]
            if previous is None:
                raise ValueError("no previous release")
            release = root / "releases" / previous
            version = verify(release)
            native = transition(root, release, pointer, previous, pointer["active"], native_home(root))
            return {"version": version, "sha256": previous, "codex": native}
        native = transition(root, None, pointer, None, pointer["active"] or pointer["previous"], native_home(root))
        return {"uninstalled": True, "data": str(root), "codex": native}


def bootstrap(archive, argv):
    parser = argparse.ArgumentParser(prog="python3 SciRIC.zip")
    parser.add_argument("command", choices=["install"])
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--expect-active", help=argparse.SUPPRESS)
    parser.add_argument("--codex-home", type=Path,
                        default=Path(os.environ.get("CODEX_HOME", Path.home() / ".codex-sciric-open-beta")))
    parser.add_argument("--skip-public-deps", action="store_true", help="test native registration without installing public dependencies")
    args = parser.parse_args(argv)
    try:
        result = install(archive, args.sha256, state_root(), args.codex_home,
                         provision_dependencies=not args.skip_public_deps, expect_active=args.expect_active)
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.SubprocessError) as error:
        print(f"sciric: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0
