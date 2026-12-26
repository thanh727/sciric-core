"""Read an explicitly authorized Codex thread and retain minimized historical leads."""

import json
import os
from pathlib import Path
import re
import select
import subprocess
from time import monotonic

from . import runtime, topics
from .store import digest, encode, identifier, now


DDL = (
    """CREATE TABLE IF NOT EXISTS topic_history (
        target TEXT, topic TEXT, branch TEXT, thread TEXT NOT NULL, workspace TEXT NOT NULL,
        source TEXT NOT NULL, cursor TEXT, coverage TEXT NOT NULL, updated TEXT NOT NULL,
        PRIMARY KEY(target,topic,branch))""",
    """CREATE TABLE IF NOT EXISTS topic_history_leads (
        target TEXT, topic TEXT, branch TEXT, turn TEXT, content TEXT NOT NULL,
        PRIMARY KEY(target,topic,branch,turn))""",
)
LIMIT = 8 * 1024 * 1024
FEEDBACK = re.compile(r"\b(fix|correct|revise|change|remove|incorrect|wrong|failed|sửa|chỉnh|sai|thay đổi)\b", re.I)
VERIFY = re.compile(r"\b(tests?|review|verified|passed|failed|regression|kiểm tra|xác minh)\b", re.I)
ARTIFACT = re.compile(r"`([^\r\n`]{1,180}\.[a-zA-Z0-9]{1,10})`")


def metadata(registry, selection, workspace, thread):
    location = Path(workspace)
    if not location.is_absolute() or not location.is_dir() or location.resolve(strict=True) != location:
        raise ValueError('select the exact canonical authorized workspace')
    if not identifier(thread):
        raise ValueError('select one exact Codex thread ID')
    with registry.connection() as db:
        context = topics.checkpoint(db, *selection)
        if context is None:
            raise ValueError('bind the selected target, topic and branch first')
        topics.current(db, selection[0], context[4])
        session = context[3]
        previous = db.execute('''SELECT thread,workspace,source,cursor,coverage FROM topic_history
                                 WHERE target=? AND topic=? AND branch=?''', selection).fetchone()
    if previous is not None and previous[:2] != (thread, str(location)):
        raise ValueError('topic history is pinned to another thread or workspace')
    return context, session, previous


def check_thread(data, thread, workspace, session):
    if (data.get('id') != thread or data.get('cwd') != str(workspace)
            or (data.get('sessionId') or data.get('id')) != session or data.get('ephemeral') is True):
        raise ValueError('Codex history does not match the authorized session and workspace')


def artifact_key(reference, workspace):
    path = Path(reference)
    if path.is_absolute():
        if not path.is_relative_to(workspace):
            return None
        path = path.relative_to(workspace)
    return digest(path.as_posix()) if '..' not in path.parts else None


def lead(turn, scope, workspace):
    """Project observations and claims separately without storing transcript or commands."""
    key = turn['id']
    markers = []
    artifacts = set()
    selected = False
    for item in turn.get('items', [])[:1000]:
        kind = item.get('type')
        reference = item.get('id')
        if not isinstance(reference, str) or len(reference) > 256:
            continue
        observations = []
        if kind == 'userMessage':
            text = '\n'.join(x.get('text', '') for x in item.get('content', []) if x.get('type') == 'text')
            requested = any(x.get('type') == 'skill' and x.get('name') in
                            (scope['skill'], f"{scope['package']}:{scope['skill']}")
                            for x in item.get('content', []))
            if requested:
                observations.append('skill_requested')
            if FEEDBACK.search(text):
                observations.append('correction_requested')
            artifacts.update(artifact_key(ref,workspace) for ref in ARTIFACT.findall(text)[:16])
        elif kind == 'agentMessage':
            text = item.get('text', '')
            if FEEDBACK.search(text):
                observations.append('corrective_action_claim')
            if VERIFY.search(text):
                observations.append('review_or_validation_claim')
            artifacts.update(artifact_key(ref,workspace) for ref in ARTIFACT.findall(text)[:16])
        elif kind in ('commandExecution', 'mcpToolCall'):
            plugin = item.get('pluginId')
            if isinstance(plugin, str) and plugin.split('@', 1)[0] == scope['package']:
                selected = True
                observations.append('runtime_plugin_use')
            if kind == 'commandExecution' and type(item.get('exitCode')) is int and VERIFY.search(item.get('command', '')):
                observations.append('test_exit_zero' if item['exitCode'] == 0 else 'test_exit_nonzero')
        elif kind == 'fileChange':
            paths = [x['path'] for x in item.get('changes', []) if isinstance(x.get('path'), str)]
            artifacts.update(artifact_key(path,workspace) for path in paths[:16])
            observations.append('artifact_revision' if item.get('status') == 'completed' else 'artifact_attempt')
        elif kind == 'exitedReviewMode':
            observations.append('runtime_review_output')
        if observations:
            markers.append({'item':digest(reference),'observations':observations})
    if not markers:
        return None
    artifacts.discard(None)
    return {'turn':digest(key),'status':turn.get('status','unknown'),'events':markers[:128],
            'artifacts':sorted(artifacts)[:32],'target_attribution':'plugin_used' if selected else 'topic_scope_only',
            'basis':'historical','validation':'independent_evidence_required'}


def retain(registry, selection, thread, workspace, source, cursor, coverage, turns, previous):
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        context = topics.checkpoint(db, *selection)
        topics.current(db, selection[0], context[4])
        current = db.execute('''SELECT thread,workspace,source,cursor,coverage FROM topic_history
                                WHERE target=? AND topic=? AND branch=?''', selection).fetchone()
        if current != previous:
            raise ValueError('history checkpoint changed concurrently')
        counts = 0
        scope = json.loads(context[4])
        for turn in turns:
            found = lead(turn, scope, workspace)
            if found:
                raw = encode(found)
                counts += db.execute('''INSERT INTO topic_history_leads VALUES (?,?,?,?,?)
                    ON CONFLICT(target,topic,branch,turn) DO UPDATE SET content=excluded.content
                    WHERE content<>excluded.content''', (*selection, found['turn'],raw)).rowcount
        db.execute('''INSERT INTO topic_history VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(target,topic,branch) DO UPDATE SET source=excluded.source,cursor=excluded.cursor,
            coverage=excluded.coverage,updated=excluded.updated''',
                   (*selection,thread,str(workspace),source,cursor,coverage,now()))
    return {'coverage':coverage,'more':cursor is not None,'new_or_changed_leads':counts,'model_calls':0}


def import_export(registry, selection, workspace, thread, path, *, complete=False, refresh=False):
    _, session, previous = metadata(registry, selection, workspace, thread)
    if previous and previous[4] == 'full_accessible' and not refresh:
        return {'coverage':'full_accessible','status':'retrospective_already_completed','model_calls':0}
    result = json.loads(runtime.private_file(Path(path), LIMIT))
    data = result.get('result', result)['thread']
    check_thread(data,thread,workspace,session)
    turns = data['turns']
    coverage = 'full_accessible' if complete and full(turns) else 'partial'
    return retain(registry,selection,thread,workspace,'owner_authorized_codex_export',None,coverage,turns,previous)


def full(turns):
    return bool(turns) and all(t.get('itemsView') == 'full' and t.get('status') != 'inProgress'
                               and len(t.get('items',[])) <= 1000 for t in turns)


class RPC:
    """A bounded stdio client for local read-only App Server operations."""

    def __init__(self, binary, workspace, home):
        offline = ['/usr/bin/sandbox-exec','-p','(version 1) (allow default) (deny network*)']
        args = [*offline, str(binary), 'app-server','--listen','stdio://',
                '--disable','remote_plugin','--disable','plugin_discovery_prefetch']
        self.child = subprocess.Popen(args, cwd=workspace, env=os.environ | {'CODEX_HOME':str(home)},
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.counter = 0
        self.buffer = b''

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()

    def close(self):
        self.child.stdin.close()
        try:
            self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.child.kill()
            self.child.wait()
        self.child.stdout.close()

    def call(self, method, params=None):
        self.counter += 1
        identity = self.counter
        request = {'jsonrpc':'2.0','method':method}
        if method != 'initialized':
            request.update(id=identity,params=params)
        self.child.stdin.write((encode(request)+'\n').encode())
        self.child.stdin.flush()
        if method == 'initialized':
            return None
        deadline = monotonic()+12
        while monotonic() < deadline:
            if b'\n' not in self.buffer:
                if not select.select([self.child.stdout],[],[],max(0,deadline-monotonic()))[0]:
                    break
                chunk = os.read(self.child.stdout.fileno(),65536)
                if not chunk or len(self.buffer)+len(chunk) > LIMIT:
                    break
                self.buffer += chunk
                continue
            reply, self.buffer = self.buffer.split(b'\n',1)
            event = json.loads(reply)
            if event.get('id') == identity:
                if 'result' not in event:
                    raise ValueError(f'Codex did not provide {method} for the selected thread')
                return event['result']
        raise ValueError(f'Codex {method} response was unavailable or exceeded the local bound')


def native(registry, selection, workspace, thread, binary, home, *, refresh=False, pages=8):
    _, session, previous = metadata(registry,selection,workspace,thread)
    if previous and previous[4] == 'full_accessible' and not refresh:
        return {'coverage':'full_accessible','status':'retrospective_already_completed','model_calls':0}
    cursor = previous[3] if previous and previous[2] in ('native','native_partial') else None
    incomplete = bool(previous and previous[2] == 'native_partial' and cursor)
    result = None
    try:
        with RPC(binary,workspace,home) as rpc:
            rpc.call('initialize',{'clientInfo':{'name':'cee-topic-history','version':'1'}})
            rpc.call('initialized')
            data = rpc.call('thread/read',{'threadId':thread,'includeTurns':False})['thread']
            check_thread(data,thread,workspace,session)
            for _ in range(pages):
                batch = rpc.call('thread/turns/list',{'threadId':thread,'cursor':cursor,'limit':12,
                                                     'sortDirection':'asc','itemsView':'full'})
                turns = batch['data']
                next_cursor = batch['nextCursor']
                if next_cursor is not None and next_cursor == cursor:
                    raise ValueError('Codex history pagination did not advance')
                incomplete |= not full(turns)
                coverage = 'partial' if incomplete or next_cursor else 'full_accessible'
                result = retain(registry,selection,thread,workspace,'native_partial' if incomplete else 'native',
                                next_cursor,coverage,turns,previous)
                if not next_cursor:
                    return result
                previous = (thread,str(workspace),'native_partial' if incomplete else 'native',next_cursor,coverage)
                cursor = next_cursor
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        if previous or result:
            return {'coverage':previous[4] if previous else 'partial','more':bool(cursor),
                    'status':'history_read_interrupted','model_calls':0}
        return retain(registry,selection,thread,workspace,'native_unavailable',None,'unavailable',[],None)
    return result


def status(db, selection):
    row = db.execute('''SELECT source,coverage,updated FROM topic_history
                        WHERE target=? AND topic=? AND branch=?''', selection).fetchone()
    if row is None:
        return {'coverage':'checkpoint_only','leads':[]}
    rows = db.execute('''SELECT content FROM topic_history_leads WHERE target=? AND topic=? AND branch=?
                         ORDER BY coalesce(json_extract(content,'$.sequence'),rowid) DESC LIMIT 100''',selection)
    leads = [json.loads(x[0]) for x in reversed(rows.fetchall())]
    chains = {}
    for lead in leads:
        for artifact in lead['artifacts']:
            chain = chains.setdefault(artifact,[])
            chain.append({'turn':lead['turn'],'stages':sorted({observation for event in lead['events']
                                                             for observation in event['observations']})})
    return {'coverage':row[1],'source':row[0],'updated':row[2],'leads':leads,
            'artifact_chains':[{'artifact':key,'sequence':chain} for key,chain in chains.items() if len(chain)>1][:32]}
