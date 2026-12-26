"""Explicit target selection over the existing private registry."""

import json
from pathlib import Path, PurePosixPath

from .store import encode, identifier, now, scope_key


MODES = {"off", "observe", "evolve"}
KINDS = {"owned", "third_party", "builtin", "protected", "locked"}
SCHEMA = "cee.target.v1"
DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_targets (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE, project TEXT NOT NULL,
        mode TEXT NOT NULL, paused INTEGER NOT NULL DEFAULT 0,
        removed INTEGER NOT NULL DEFAULT 0, descriptor TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evolution_target_history (
        seq INTEGER PRIMARY KEY, target TEXT NOT NULL, action TEXT NOT NULL,
        detail TEXT NOT NULL, at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS evolution_target_history_id ON evolution_target_history(target,seq)",
    "CREATE INDEX IF NOT EXISTS evolution_target_history_time ON evolution_target_history(at,action)",
    """CREATE TABLE IF NOT EXISTS evolution_target_editions (
        scope TEXT PRIMARY KEY, target TEXT NOT NULL)""",
)


def relative(value):
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ValueError("a bounded relative source path is required")
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() != value or not path.parts
            or any(part in ('.', '..') or part.startswith('-') for part in path.parts)
            or any(char in value for char in ('\\', '\n', '\r', '\x00'))
            or any(part in ('.git', '.agents', '.codex', '.aws', '.github') or part.startswith('.env')
                   for part in path.parts)):
        raise ValueError("invalid or protected source path")
    return path


def source_path(value):
    path = Path(value)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir():
        raise ValueError("an exact canonical source repository is required")
    home = Path.home().resolve()
    roots = (Path('/System'), Path('/usr'), Path('/etc'), Path('/private/etc'), Path('/Library'),
             Path('/Applications'), Path('/opt'), home / '.codex', home / '.local', home / 'Library')
    if path == home or any(path.is_relative_to(root) or root.is_relative_to(path) for root in roots):
        raise ValueError("the source repository is outside the selectable local development area")
    return path


def validate(spec):
    if (not isinstance(spec, dict) or set(spec) != {"schema", "id", "scope", "project", "kind", "mode", "source"}
            or spec['schema'] != SCHEMA or not all(identifier(spec[f]) for f in ('id', 'project'))
            or spec['kind'] not in KINDS or spec['mode'] not in MODES):
        raise ValueError("invalid target descriptor")
    key = scope_key(spec['scope'])
    if spec['kind'] in ("builtin", "protected", "locked") and spec['mode'] != 'off':
        raise ValueError("this target must remain OFF")
    if spec['mode'] == 'evolve' and (spec['kind'] != 'owned' or spec['scope']['package'].lower() == 'cee'
                                     or spec['source'] is None):
        raise ValueError("EVOLVE requires an owner-maintained source and excludes CEE itself")
    if spec['source'] is not None:
        source = spec['source']
        if (not isinstance(source, dict) or set(source) != {'repository', 'commit', 'manifest', 'paths', 'tests'}
                or not isinstance(source['commit'], str) or len(source['commit']) != 40
                or any(c not in '0123456789abcdef' for c in source['commit'])
                or not isinstance(source['paths'], list) or not 1 <= len(source['paths']) <= 24
                or not isinstance(source['tests'], dict) or set(source['tests']) != {'directory', 'pattern'}):
            raise ValueError("an exact baseline, bounded path list and test selection are required")
        source_path(source['repository'])
        manifest = source['manifest']
        if not isinstance(manifest, str) or (manifest != '.codex-plugin/plugin.json' and relative(manifest).name != 'plugin.json'):
            raise ValueError("unsupported plugin manifest path")
        paths = [relative(path) for path in source['paths']]
        if len(set(paths)) != len(paths) or {manifest, 'CHANGELOG.md'} & set(source['paths']):
            raise ValueError("duplicate or managed metadata path")
        relative(source['tests']['directory'])
        pattern = source['tests']['pattern']
        if (not isinstance(pattern, str) or not 1 <= len(pattern) <= 100
                or not pattern.endswith('.py') or any(ch not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789*_.?' for ch in pattern)):
            raise ValueError("invalid unittest pattern")
    return key


def history_event(db, target, action, detail):
    db.execute("INSERT INTO evolution_target_history(target,action,detail,at) VALUES (?,?,?,?)",
               (target, action, encode(detail), now()))


def add(registry, spec):
    from .service import lock
    with lock(registry,'target-policy.lock'), registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        return add_record(db, spec)


def add_record(db, spec):
    key = validate(spec)
    existing = db.execute("SELECT descriptor,removed FROM evolution_targets WHERE id=?", (spec['id'],)).fetchone()
    raw = encode(spec)
    if existing:
        if existing[0] != raw:
            raise ValueError("target identity is already bound to a different descriptor")
        if existing[1]:
            db.execute("UPDATE evolution_targets SET removed=0 WHERE id=?", (spec['id'],))
            history_event(db, spec['id'], 'restore', {})
        return status(db, spec['id'])
    db.execute("INSERT INTO evolution_targets(id,scope,project,mode,descriptor) VALUES (?,?,?,?,?)",
               (spec['id'], key, spec['project'], spec['mode'], raw))
    db.execute("INSERT INTO evolution_target_editions VALUES (?,?)", (key,spec['id']))
    history_event(db, spec['id'], 'add', {'scope': spec['scope'], 'project': spec['project']})
    return status(db, spec['id'])


def entry(row):
    target, mode, paused, removed, raw = row
    effective = 'off' if paused or removed else mode
    return {'id': target, 'mode': mode, 'effective_mode': effective, 'paused': bool(paused),
            'removed': bool(removed), 'descriptor': json.loads(raw)}


def status(db, target):
    row = db.execute("SELECT id,mode,paused,removed,descriptor FROM evolution_targets WHERE id=?", (target,)).fetchone()
    if not row:
        return {'id': target, 'effective_mode': 'off', 'registered': False}
    return entry(row) | {'registered': True}


def list_targets(db):
    return [entry(row) for row in db.execute("SELECT id,mode,paused,removed,descriptor FROM evolution_targets ORDER BY id LIMIT 512")]


def change(registry, target, action, mode=None):
    from .service import lock
    fields = {'mode': ('mode', mode), 'pause': ('paused', 1), 'resume': ('paused', 0), 'remove': ('removed', 1)}
    if action not in fields:
        raise ValueError("unknown target operation")
    field, value = fields[action]
    with lock(registry,'target-policy.lock'), registry.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = status(db, target)
        if not old['registered'] or old['removed'] and action != 'remove':
            raise ValueError("target is not active in the registry")
        if action == 'mode':
            validate(old['descriptor'] | {'mode': mode})
        if old[field] != value:
            db.execute(f"UPDATE evolution_targets SET {field}=? WHERE id=?", (value, target))
            history_event(db, target, action, {field: value})
        return status(db, target)


def history(db, target):
    return [{'action': action, 'detail': json.loads(detail), 'at': at} for action, detail, at in
            db.execute("SELECT action,detail,at FROM evolution_target_history WHERE target=? ORDER BY seq DESC LIMIT 100",
                       (target,))]


def scope_mode(db, key, project=None):
    """An absent entry leaves the separate v0.1.x explicitly enrolled interface intact."""
    row = db.execute("SELECT project,mode,paused,removed FROM evolution_targets WHERE scope=?", (key,)).fetchone()
    if row is None:
        known = db.execute('SELECT target FROM evolution_activation WHERE scope=?', (key,)).fetchone()
        if known is None:
            managed = db.execute('SELECT 1 FROM evolution_target_editions WHERE scope=?',(key,)).fetchone()
            return 'off' if managed else None
        from .evolution import active_version
        if active_version(db, key) is None:
            return 'off'
        row = db.execute('SELECT project,mode,paused,removed FROM evolution_targets WHERE id=?', known).fetchone()
        if row is None:
            return 'off'
    return 'off' if row[2] or row[3] or project is not None and row[0] != project else row[1]
