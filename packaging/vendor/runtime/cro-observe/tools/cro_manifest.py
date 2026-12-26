"""Lossless ID lookups for explicitly admitted, stable JSONL evidence manifests."""

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile

from cro_platform import open_regular, private_directory, private_regular


MIN_BYTES = 2 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE = 32 * 1024
MAX_RESULT = 32 * 1024
MAX_RECORDS = 100_000
INDEX = "manifest-v1.sqlite3"


class NativeRequired(ValueError):
    """CRO cannot supply the full requested selection."""


def private_dir(path):
    return private_directory(path).resolve(strict=True)


def private_file(path):
    return private_regular(path)


def signature(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def unchanged(handle, path, expected):
    if (signature(os.fstat(handle.fileno())) != expected
            or signature(path.stat(follow_symlinks=False)) != expected):
        raise NativeRequired("source changed during inspection")


@contextmanager
def source(workspace, name):
    if Path(name).name != name or not name.endswith(".jsonl"):
        raise NativeRequired("expected a single workspace-relative JSONL filename")
    path = workspace / name
    metadata = path.stat(follow_symlinks=False)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
            or (os.name != "nt" and (metadata.st_uid != os.getuid() or metadata.st_mode & 0o022))
            or not MIN_BYTES <= metadata.st_size <= MAX_BYTES):
        raise NativeRequired("use native retrieval for this source type or size")
    fd = open_regular(path)
    with os.fdopen(fd, "rb") as handle:
        if os.name == "nt":
            private_regular(path, handle.fileno())
        expected = signature(metadata)
        unchanged(handle, path, expected)
        yield handle, path, expected
        unchanged(handle, path, expected)


def unique_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise NativeRequired("duplicate JSON member")
    return fields


def invalid_constant(_value):
    raise NativeRequired("non-finite JSON constant")


def tag(salt, value):
    if not isinstance(value, str) or not 0 < len(value) <= 256:
        raise NativeRequired("expected nonempty string ID of at most 256 characters")
    return hashlib.blake2b(value.encode("utf-8"), key=salt, digest_size=16).digest()


def manifest_rows(handle, salt):
    offset = 0
    for row in range(MAX_RECORDS + 1):
        line = handle.readline(MAX_LINE + 1)
        if not line:
            return
        if row == MAX_RECORDS or len(line) > MAX_LINE or not line.endswith(b"\n"):
            raise NativeRequired("manifest exceeds record count or line format bounds")
        item = json.loads(line.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
        if not isinstance(item, dict):
            raise NativeRequired("expected one JSON object per line")
        yield tag(salt, item.get("id")), row, offset, len(line)
        offset += len(line)


def build(state, workspace, name):
    state = private_dir(state)
    workspace = workspace.resolve(strict=True)
    salt = os.urandom(32)
    fd, temporary_name = tempfile.mkstemp(prefix=".manifest-", dir=state)
    os.close(fd)
    temporary = Path(temporary_name)
    target = state / INDEX
    try:
        with source(workspace, name) as (handle, path, expected):
            with closing(sqlite3.connect(temporary)) as db, db:
                db.execute("CREATE TABLE binding (source TEXT, fingerprint TEXT, salt BLOB)")
                db.execute("CREATE TABLE entries (tag BLOB, ordinal INTEGER, offset INTEGER, size INTEGER,"
                           " PRIMARY KEY(tag, ordinal)) WITHOUT ROWID")
                db.execute("INSERT INTO binding VALUES (?, ?, ?)", (str(path), json.dumps(expected), salt))
                db.executemany("INSERT INTO entries VALUES (?, ?, ?, ?)", manifest_rows(handle, salt))
                if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise NativeRequired("index integrity check failed")
        with temporary.open("rb") as published:
            os.fsync(published.fileno())
        os.replace(temporary, target)
        if os.name == "posix":
            directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def bound_index(state, workspace, name):
    """Open a current scoped source and validate its installed index binding."""
    index = private_file(private_dir(state) / INDEX)
    with source(workspace.resolve(strict=True), name) as (handle, path, expected):
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            binding = db.execute("SELECT source,fingerprint,salt FROM binding LIMIT 1").fetchone()
            if binding is None or binding[:2] != (str(path), json.dumps(expected)):
                raise NativeRequired("manifest index is stale or outside the admitted workspace")
            salt = binding[2]
            if not isinstance(salt, bytes) or len(salt) != 32:
                raise ValueError("invalid manifest index binding")
            yield handle, expected, db, salt


def query(state, workspace, name, values):
    """Read selected bytes only, in requested ID order and then source order."""
    if not 1 <= len(values) <= 128:
        raise NativeRequired("expected 1 to 128 requested IDs")
    output = bytearray()
    with bound_index(state, workspace, name) as (handle, expected, db, salt):
        for value in values:
            rows = db.execute("SELECT offset,size FROM entries WHERE tag=? ORDER BY ordinal",
                              (tag(salt, value),))
            for offset, size in rows:
                if not (0 <= offset < expected[2] and 0 < size <= MAX_LINE
                        and offset + size <= expected[2] and len(output) + size <= MAX_RESULT):
                    raise NativeRequired("index or selected output exceeds bounds")
                handle.seek(offset)
                line = handle.read(size)
                if len(line) != size or json.loads(line).get("id") != value:
                    raise NativeRequired("selected record failed verification")
                output.extend(line)
    return bytes(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("build")
    setup.add_argument("--classification", choices=("authorized-reusable",), required=True)
    setup.add_argument("file")
    read = actions.add_parser("query")
    read.add_argument("file")
    read.add_argument("ids", nargs="+")
    args = parser.parse_args()
    try:
        if args.action == "build":
            build(args.state, Path.cwd(), args.file)
        else:
            sys.stdout.buffer.write(query(args.state, Path.cwd(), args.file, args.ids))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, sqlite3.Error):
        print("CRO manifest unavailable. Use the native workflow for the complete selection.", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
