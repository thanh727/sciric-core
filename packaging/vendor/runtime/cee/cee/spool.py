"""Bounded checkpointed intake from an explicitly enrolled local producer."""

import json
import os
import stat

from .observe import project

MAX_LINE = 16 * 1024
MAX_BATCH = 128


def drain(registry, path, *, workspace, runtime_version, source_digest, basis="unverified"):
    """Consume complete lines with restart-safe receipt deduplication.

    The producer uses an append-only file containing metadata-only notifications.
    Rotation or truncation requires an explicit new source path.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Spool must be an owner-only regular file")
        identity = json.dumps([os.fspath(path), workspace, runtime_version, source_digest])
        with registry.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS spool_positions (
                source TEXT PRIMARY KEY, device INTEGER, inode INTEGER, position INTEGER
            )""")
            stored = db.execute(
                "SELECT device, inode, position FROM spool_positions WHERE source = ?",
                (identity,),
            ).fetchone()
        position = 0
        if stored is not None:
            device, inode, position = stored
            if (device, inode) != (info.st_dev, info.st_ino) or position > info.st_size:
                raise ValueError("Spool identity changed or source was truncated")
        stream.seek(position)
        count = 0
        for _ in range(MAX_BATCH):
            line = stream.readline(MAX_LINE + 1)
            if len(line) > MAX_LINE:
                raise ValueError("Oversized lifecycle line at byte " + str(position))
            if not line.endswith(b"\n"):
                break
            delivery = json.loads(line)
            if not isinstance(delivery, dict):
                raise ValueError("Expected notification at byte " + str(position))
            receipt = project(
                delivery.get("method"), delivery.get("params"), workspace=workspace,
                runtime_version=runtime_version, source_digest=source_digest,
                basis=delivery.get("basis",basis) if delivery.get("basis",basis)!="observed" else "unverified",
            )
            registry.record(receipt)
            position = stream.tell()
            with registry.connection() as db:
                result = db.execute(
                    """INSERT INTO spool_positions VALUES (?, ?, ?, ?)
                       ON CONFLICT(source) DO UPDATE SET position = max(position, excluded.position)
                       WHERE device = excluded.device AND inode = excluded.inode""",
                    (identity, info.st_dev, info.st_ino, position),
                )
                if result.rowcount != 1:
                    raise ValueError("Spool changed during import")
            count += 1
    return {"processed": count, "position": position}
