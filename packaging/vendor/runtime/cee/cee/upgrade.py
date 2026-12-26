"""Local declarative package staging and atomic activation after attested gates."""

import ast
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory

from .service import atomic, lock
from .store import SHA, digest, encode, identifier, now, scope_key

SCHEMA = "cee.package.v1"
MARKER = "CEE-MANIFEST.json"
MAX_FILES = 256
MAX_BYTES = 16 * 1024 * 1024
CEE_GATES = {
    "inherited_regression", "new_regression", "end_to_end_learning", "offline_benchmark",
    "isolated_cli", "isolated_desktop_runtime", "isolated_rollback", "cro_exchange", "cro008_contract",
    "supported_scheduled_source", "registry_integrity", "global_conflict_check",
}


def tree(path):
    root = Path(path).absolute()
    if root.resolve(strict=True) != root or not root.is_dir():
        raise ValueError("package requires an exact local directory")
    result = {}
    total = 0
    for folder, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            entry = Path(folder) / name
            info = entry.lstat()
            relative = entry.relative_to(root).as_posix()
            if name.startswith("-") or any(c in relative for c in ("\\", "\n", "\r", "\x00")):
                raise ValueError("invalid package path")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or relative in dirs or info.st_nlink != 1:
                raise ValueError("package must contain only regular files and directories")
            total += info.st_size
            if total > MAX_BYTES or len(result) >= MAX_FILES:
                raise ValueError("package exceeds bounded staging limit")
            fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                    raise ValueError("package source changed while reading")
                content = stream.read(info.st_size + 1)
            if len(content) != info.st_size:
                raise ValueError("package source changed while reading")
            result[relative] = content
    return result


def make_manifest(files, package, version):
    if not identifier(package) or not identifier(version) or MARKER in files or not files:
        raise ValueError("invalid package identity")
    return {"schema": SCHEMA, "package": package, "version": version,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}


def verify(files):
    if MARKER not in files:
        raise ValueError("candidate manifest is missing")
    manifest = json.loads(files[MARKER])
    expected = make_manifest({k: v for k, v in files.items() if k != MARKER},
                             manifest.get("package"), manifest.get("version"))
    if manifest != expected:
        raise ValueError("manifest does not exactly match staged package")
    for path, contents in files.items():
        if PurePosixPath(path).suffix == ".py":
            ast.parse(contents, filename=path)
    return manifest, digest(manifest)


def _area(registry, target):
    if not identifier(target):
        raise ValueError("invalid upgrade target")
    area = registry.directory / "packages"
    for folder in (area, area / target, area / target / "staged", area / target / "backups"):
        folder.mkdir(exist_ok=True, mode=0o700)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("private upgrade area required")
    return area / target


def _journal(registry, transaction, package, stage):
    with registry.connection() as db:
        db.execute("INSERT INTO upgrades(transaction_id,package,stage,at) VALUES (?,?,?,?)",
                   (transaction, package, stage, now()))


def stage(registry, candidate, target):
    with lock(registry, "upgrade.lock"):
        area = _area(registry, target)
        files = tree(candidate)
        manifest, identity = verify(files)
        destination = area / "staged" / identity
        if destination.exists():
            verify_stage(area, identity)
        else:
            with TemporaryDirectory(dir=area) as temp:
                package = Path(temp) / "object"
                package.mkdir(mode=0o700)
                for name, data in files.items():
                    path = package / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                verify(tree(package))
                package.rename(destination)
        _journal(registry, identity, manifest["package"], "staged")
    return {"status": "staged", "manifest": identity, "package": manifest["package"],
            "version": manifest["version"], "target": target}


def verify_stage(area, identity):
    if not isinstance(identity, str) or not SHA.fullmatch(identity):
        raise ValueError("invalid manifest digest")
    manifest, computed = verify(tree(area / "staged" / identity))
    if computed != identity:
        raise ValueError("staged package identity changed")
    return manifest


def _attest(registry, kind, scope, manifest, identity, target):
    key = scope_key(scope)
    if scope["package"] != manifest["package"] or scope["version"] != manifest["version"]:
        raise ValueError("package and version must match the authorization scope")
    basis = "observed" if target == "global" else "controlled"
    role = "reviewer" if kind == "accept_package" else "owner"
    with registry.connection() as db:
        rows = db.execute("""SELECT e.payload FROM evidence e JOIN producers p ON p.id=e.actor
                             WHERE e.scope=? AND e.kind=? AND e.basis=? AND p.scope=e.scope
                             AND p.role=? AND p.active=1
                             AND json_extract(e.payload,'$.manifest')=?
                             AND json_extract(e.payload,'$.target')=?
                             ORDER BY e.seq DESC LIMIT 1""", (key, kind, basis, role, identity, target)).fetchall()
    if not rows:
        raise ValueError(f"missing scoped {kind} evidence")
    payload = json.loads(rows[0][0])
    if (payload["package"], payload["version"]) != (manifest["package"], manifest["version"]):
        raise ValueError("attestation is outside the exact candidate scope")
    return payload


def _read_marker(path):
    if path.is_symlink():
        raise ValueError("upgrade marker cannot be a symlink")
    if not path.exists():
        return None
    data = path.read_bytes()
    if len(data) > 1024:
        raise ValueError("invalid activation marker")
    return data


def _restore(path, data):
    if data is None:
        path.unlink(missing_ok=True)
    else:
        atomic(path, data)


def _backup(registry, area, previous):
    import uuid

    transaction = uuid.uuid4().hex
    folder = area / "backups" / transaction
    folder.mkdir(mode=0o700)
    atomic(folder / "prior.json", previous or b"null")
    path = folder / "registry.sqlite"
    path.touch(mode=0o600)
    with registry.connection() as source, closing(sqlite3.connect(path)) as destination:
        source.backup(destination)
        if destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("registry backup failed integrity check")
    return transaction, folder


def activate(registry, target, identity, scope):
    with lock(registry, "upgrade.lock"):
        area = _area(registry, target)
        manifest = verify_stage(area, identity)
        _attest(registry, "approve_upgrade", scope, manifest, identity, target)
        review = _attest(registry, "accept_package", scope, manifest, identity, target)
        required = CEE_GATES if target == "global" and manifest["package"] == "cee" else {"package_regression"}
        if not required <= set(review["gates"]):
            raise ValueError("mandatory regression acceptance evidence is incomplete")
        active = area / "active.json"
        previous = _read_marker(active)
        if previous:
            existing = json.loads(previous)
            if existing["manifest"] == identity:
                return existing | {"status": "already_active"}
        transaction, folder = _backup(registry, area, previous)
        _journal(registry, transaction, manifest["package"], "backed_up")
        marker = {"transaction": transaction, "manifest": identity, "package": manifest["package"],
                  "version": manifest["version"], "target": target}
        try:
            atomic(active, encode(marker).encode())
            if json.loads(_read_marker(active)) != marker or verify_stage(area, identity) != manifest:
                raise ValueError("post-activation verification failed")
            with registry.connection() as db:
                if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("active registry integrity verification failed")
            atomic(folder / "activated.json", encode(marker).encode())
        except (ValueError, OSError, sqlite3.Error):
            _restore(active, previous)
            _journal(registry, transaction, manifest["package"], "automatic_rollback")
            raise
        _journal(registry, transaction, manifest["package"], "activated")
        return marker | {"status": "active"}


def rollback(registry, target, transaction, scope):
    if not identifier(transaction):
        raise ValueError("invalid upgrade transaction")
    with lock(registry, "upgrade.lock"):
        area = _area(registry, target)
        active = area / "active.json"
        raw = _read_marker(active)
        marker = json.loads(raw) if raw else None
        if not marker or marker["transaction"] != transaction:
            raise ValueError("only the current activation can be rolled back")
        manifest = verify_stage(area, marker["manifest"])
        _attest(registry, "approve_rollback", scope, manifest, marker["manifest"], target)
        backup = area / "backups" / transaction / "prior.json"
        previous = _read_marker(backup)
        if not previous:
            raise ValueError("verified rollback backup required")
        prior = json.loads(previous)
        if prior:
            verify_stage(area, prior["manifest"])
        # Activation switches a package pointer. The current registry remains authoritative.
        _restore(active, previous if prior is not None else None)
        _journal(registry, transaction, manifest["package"], "rolled_back")
        return {"status": "rolled_back", "active": prior, "transaction": transaction}
