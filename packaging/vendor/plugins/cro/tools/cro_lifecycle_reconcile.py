"""Shared lifecycle projection backed by the existing Observe collector."""

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo
from cro_platform import private_directory, private_regular

PSEUDONYM = re.compile(r"[0-9a-f]{32}\Z")
ZONE = ZoneInfo("Asia/Saigon")
HOOKS = {
    "SessionStart": "session_start", "SessionEnd": "session_end",
    "Stop": "stop_hook", "Interrupt": "interrupted",
    "PreCompact": "compaction_before", "PostCompact": "compaction_after",
}


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lifecycle_evidence (
        source TEXT NOT NULL, occurrence TEXT NOT NULL, workspace TEXT NOT NULL,
        session TEXT NOT NULL, turn_id TEXT, kind TEXT NOT NULL, correlation TEXT,
        day TEXT NOT NULL,
        PRIMARY KEY(source, occurrence)
    ) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS lifecycle_scope ON lifecycle_evidence(workspace,correlation)")
    db.execute("CREATE INDEX IF NOT EXISTS lifecycle_day ON lifecycle_evidence(day)")
    db.execute("""CREATE TABLE IF NOT EXISTS lifecycle_cursor (
        source TEXT PRIMARY KEY, device INTEGER NOT NULL, inode INTEGER NOT NULL, position INTEGER NOT NULL
    ) WITHOUT ROWID""")


def _opaque(value):
    return isinstance(value, str) and PSEUDONYM.fullmatch(value) is not None


def _insert(db, source, occurrence, workspace, session, turn, kind, day):
    if not _opaque(workspace) or not _opaque(session) or (turn is not None and not _opaque(turn)):
        return False
    # A native terminal interruption is unique within a turn. A fork creates
    # one child thread. Other events lack a verified cross-source occurrence key.
    correlation = None
    if kind == "interrupted" and turn is not None:
        correlation = hashlib.sha256(f"{workspace}/{session}/{turn}/{kind}".encode()).hexdigest()
    elif kind == "fork":
        correlation = hashlib.sha256(f"{workspace}/{session}/{kind}".encode()).hexdigest()
    inserted = db.execute(
        "INSERT OR IGNORE INTO lifecycle_evidence VALUES (?,?,?,?,?,?,?,?)",
        (source, occurrence, workspace, session, turn, kind, correlation, day),
    )
    return inserted.rowcount == 1


def passive(db, identity, workspace, session, turn, kind, data, day):
    """Project only documented, already-authorized rollout evidence."""
    if kind == "session_start":
        event = "fork" if data.get("parent") else "session_start_unknown"
    elif kind == "turn":
        status = data.get("status")
        event = status if isinstance(status, str) and status in ("completed", "interrupted", "failed") else None
    elif kind in ("compaction", "compaction_item"):
        event = "compaction_observed"
    else:
        event = None
    if event:
        return _insert(db, "observer", identity, workspace, session, turn, event, day)
    return False


def drain_hooks(db, directory, *, limit=128, minimum_day=None):
    """Drain one bounded batch. The caller owns the destination transaction."""
    if type(limit) is not int or not 1 <= limit <= 128:
        raise ValueError("invalid lifecycle batch limit")
    path = Path(directory) / "lifecycle.sqlite"
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return {"state": "unavailable", "processed": 0}
    try:
        private_directory(path.parent)
        private_regular(path)
        info = path.lstat()
    except OSError:
        return {"state": "unsafe_source", "processed": 0}
    stored = db.execute("SELECT device,inode,position FROM lifecycle_cursor WHERE source='hooks'").fetchone()
    if stored is not None and tuple(stored[:2]) != (info.st_dev, info.st_ino):
        return {"state": "source_changed", "processed": 0}
    position = stored[2] if stored else 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)) as source:
        source.execute("PRAGMA query_only=ON")
        rows = source.execute(
            "SELECT rowid,digest,record,recorded_at FROM lifecycle_events WHERE rowid>? ORDER BY rowid LIMIT ?",
            (position, limit),
        ).fetchall()
    after = path.stat()
    if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
        return {"state": "source_changed", "processed": 0}
    accepted = skipped = 0
    for sequence, identity, raw, recorded_at in rows:
        position = sequence
        try:
            record = json.loads(raw)
            utc = datetime.strptime(recorded_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            day = utc.astimezone(ZONE).date().isoformat()
        except (ValueError, TypeError):
            skipped += 1
            continue
        if (not isinstance(record, dict) or record.get("provenance") != "codex_hook_enrolled"
                or not _opaque(record.get("workspace")) or not _opaque(record.get("session"))
                or (record.get("turn") is not None and not _opaque(record["turn"]))):
            skipped += 1
            continue
        if minimum_day is not None and day < minimum_day:
            skipped += 1
            continue
        name = record.get("event")
        event = HOOKS.get(name) if isinstance(name, str) else None
        if name == "SessionStart":
            origin = record.get("source")
            event = {"startup": "startup", "resume": "resume", "clear": "clear",
                     "compact": "session_after_compaction", "fork": "fork"}.get(
                         origin if isinstance(origin, str) else None, "session_start_unknown",
                     )
        if event:
            accepted += _insert(db, "hook", identity, record.get("workspace"), record.get("session"),
                                record.get("turn"), event, day)
        else:
            skipped += 1
    if rows:
        db.execute("""INSERT INTO lifecycle_cursor VALUES ('hooks',?,?,?)
                      ON CONFLICT(source) DO UPDATE SET position=max(position,excluded.position)""",
                   (info.st_dev, info.st_ino, position))
    return {"state": "backlog_possible" if len(rows) == limit else "caught_up",
            "processed": len(rows), "accepted": accepted, "skipped": skipped}


def coverage(db, workspace=None, *, day=None):
    if workspace is not None and not _opaque(workspace):
        raise ValueError("invalid workspace scope")
    conditions, params = [], []
    if workspace is not None:
        conditions.append("workspace=?")
        params.append(workspace)
    if day is not None:
        conditions.append("day=?")
        params.append(day)
    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    sources = dict(db.execute(
        f"SELECT source,count(*) FROM lifecycle_evidence {where} GROUP BY source", params,
    ).fetchall())
    classifications = dict(db.execute(f"""
        SELECT CASE WHEN sources=2 THEN 'correlated'
                    WHEN provenance='observer' THEN 'passive_only'
                    ELSE 'hook_only' END, count(*)
        FROM (
            SELECT count(DISTINCT source) AS sources, min(source) AS provenance
            FROM lifecycle_evidence {where}
            GROUP BY coalesce(correlation, source || ':' || occurrence)
        )
        GROUP BY 1
    """, params).fetchall())
    result = {"correlated": 0, "passive_only": 0, "hook_only": 0} | classifications
    unknown_where = (where + " AND correlation IS NULL") if where else "WHERE correlation IS NULL"
    result["identity_unknown"] = db.execute(
        f"SELECT count(*) FROM lifecycle_evidence {unknown_where}", params,
    ).fetchone()[0]
    return {"sources": sources, **result}
