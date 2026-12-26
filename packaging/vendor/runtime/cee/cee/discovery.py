"""Scoped, account-filtered historical discovery and signed native finalization."""

import json
from pathlib import Path
import re
import shlex
import sqlite3
from time import monotonic, time

from . import runtime, service, topics
from .store import digest, encode, identifier, now
from .topic_history import RPC, full, lead


DDL = (
    """CREATE TABLE IF NOT EXISTS native_topic_sources (
        target TEXT NOT NULL, workspace TEXT NOT NULL, scope TEXT NOT NULL, marketplace TEXT NOT NULL,
        home TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, cursor TEXT, next_scan INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'scheduled', PRIMARY KEY(target,workspace))""",
    """CREATE TABLE IF NOT EXISTS native_topic_jobs (
        target TEXT NOT NULL, workspace TEXT NOT NULL, thread TEXT NOT NULL, session TEXT NOT NULL,
        updated INTEGER NOT NULL, archived INTEGER NOT NULL, checked INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL, PRIMARY KEY(target,workspace,thread))""",
    """CREATE TABLE IF NOT EXISTS native_topic_finalizations (
        target TEXT NOT NULL, scope TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL,
        evidence TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(target,scope,session,turn))""",
)
SOURCE_KINDS = ['cli','vscode','appServer','subAgent','subAgentReview','subAgentThreadSpawn','subAgentOther']
OUTCOMES = {'LEARNING_CANDIDATE','EXISTING_LESSON_UPDATED','CAPABILITY_REGRESSION',
            'INSUFFICIENT_EVIDENCE','revision_recorded','review_recorded','guidance_application_verified'}


def configure(registry, target, workspace, marketplace, home):
    work,home = Path(workspace),runtime.private_directory(home)
    worktree = work.is_relative_to(home/'worktrees') and (work/'.git').exists()
    if (not work.is_absolute() or work.resolve(strict=True)!=work or not work.is_dir() or
            work in (Path('/'),Path.home()) or home.is_relative_to(work) or work.is_relative_to(home) and not worktree
            or not identifier(marketplace)):
        raise ValueError('use an exact authorized project directory outside the Codex home')
    import tomllib
    config=tomllib.loads((home/'config.toml').read_text())
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        key,project=topics.current(db,target)
        scope=json.loads(key)
        qualified=f"{scope['package']}@{marketplace}"
        if config.get('plugins',{}).get(qualified,{}).get('enabled') is not True:
            raise ValueError('the scoped marketplace plugin is not enabled')
        previous=db.execute('SELECT scope,marketplace,home FROM native_topic_sources WHERE target=? AND workspace=?',
                            (target,str(work))).fetchone()
        if previous is not None and previous!=(key,marketplace,str(home)):
            raise ValueError('a different scoped history source is already configured')
        db.execute('INSERT OR IGNORE INTO native_topic_sources(target,workspace,scope,marketplace,home) VALUES (?,?,?,?,?)',
                   (target,str(work),key,marketplace,str(home)))
    return {'target':target,'workspace':str(work),'project':project,'status':'scheduled'}


def listing(rpc, workspace, archived, cursor=None, thread=None):
    request={'cwd':workspace,'archived':bool(archived),'currentAccountOnly':True,'useStateDbOnly':True,
             'limit':1 if thread else 12,'modelProviders':[],'sourceKinds':SOURCE_KINDS,
             'sortKey':'updated_at','sortDirection':'desc'}
    if cursor:
        request['cursor']=cursor
    if thread:
        request['includedThreadIds']=[thread]
    page=rpc.call('thread/list',request)
    if any(row.get('cwd')!=workspace or row.get('ephemeral') is True or
           thread is not None and row.get('id')!=thread for row in page['data']):
        raise ValueError('the native server returned an out-of-scope thread')
    return page


def discover(registry, rpc, source, instant):
    target,workspace,_,_,_,archived,cursor=source
    page=listing(rpc,workspace,archived,cursor)
    next_cursor=page['nextCursor']
    if next_cursor and cursor==next_cursor:
        raise ValueError('history listing cursor did not advance')
    with registry.connection() as db:
        for row in page['data']:
            thread=row['id']
            session=row.get('sessionId') or thread
            if identifier(thread) and identifier(session) and type(row.get('updatedAt')) is int:
                db.execute('''INSERT INTO native_topic_jobs(target,workspace,thread,session,updated,archived,state)
                    VALUES (?,?,?,?,?,?,'{}') ON CONFLICT(target,workspace,thread) DO UPDATE SET
                    updated=max(updated,excluded.updated),archived=excluded.archived WHERE session=excluded.session''',
                           (target,workspace,thread,session,row['updatedAt'],archived))
        db.execute('''UPDATE native_topic_sources SET archived=?,cursor=?,next_scan=?,status='ready'
                      WHERE target=? AND workspace=?''',
                   (archived if next_cursor else 1-archived,next_cursor,
                    instant+(600 if archived and not next_cursor else 0),target,workspace))
    return len(page['data'])


def executed_script(item):
    """Recognize a direct native interpreter process, never evaluate shell text."""
    if item.get('type')!='commandExecution' or item.get('exitCode') is None:
        return None
    if item.get('scriptPath') and item.get('pluginId'):
        return item['scriptPath']
    command=item.get('command','')
    if not isinstance(command,str) or len(command)>16384:
        return None
    try:
        parts=shlex.split(command)
        if len(parts)==3 and Path(parts[0]).name in ('bash','zsh','sh') and parts[1] in ('-lc','-c'):
            command=parts[2]
        if any(x in command for x in ('\n','\r',';','|','&','<','>','$','`')):
            return None
        parts=shlex.split(command)
    except ValueError:
        return None
    if not parts or not re.fullmatch(r'python(?:3(?:\.[0-9]+)?)?',Path(parts[0]).name):
        return None
    args=parts[1:]
    while args and args[0] in ('-B','-I','-S','-u'):
        args=args[1:]
    if args and args[0].startswith('/') and args[0].endswith('.py'):
        return args[0]
    return None


def attribution(turn, home, scope, marketplace):
    if turn.get('status')!='completed':
        return None
    package,skill,version=scope['package'],scope['skill'],scope['version']
    qualified=f'{package}@{marketplace}'
    expected=Path(home)/'plugins/cache'/marketplace/package/version/'skills'/skill/'SKILL.md'
    chosen=any(item.get('type')=='userMessage' and any(
        entry.get('type')=='skill' and entry.get('name') in (skill,f'{package}:{skill}')
        and entry.get('path')==str(expected) for entry in item.get('content',[])) for item in turn.get('items',[]))
    used=any(item.get('type') in ('commandExecution','mcpToolCall') and item.get('pluginId')==qualified
             for item in turn.get('items',[]))
    if chosen and used:
        return {'kind':'versioned_skill_and_native_tool','version':version}
    cache=Path(home)/'plugins/cache'
    for item in turn.get('items',[]):
        value=executed_script(item)
        if not value:
            continue
        script=Path(value)
        if not script.is_relative_to(cache) or '..' in script.parts:
            continue
        relative=script.relative_to(cache).parts
        if len(relative)<5 or relative[1]!=package or not identifier(relative[2]):
            continue
        if relative[0]!=marketplace and item.get('pluginId')!=f'{package}@{relative[0]}':
            continue
        root=cache.joinpath(*relative[:3])
        actual=relative[2]
        if not script.is_file() or not script.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
            continue
        for manifest in (root/'.codex-plugin/plugin.json',root/'plugin.json'):
            if manifest.is_file():
                record=json.loads(manifest.read_text())
                if (record.get('name'),record.get('version'))==(package,actual):
                    return {'kind':'versioned_native_package_script','version':actual}
    return None


def confirms(turn, home, scope, marketplace):
    return attribution(turn,home,scope,marketplace) is not None


def process_job(registry,rpc,source,job,instant):
    target,workspace,key,market,home,*_=source
    thread,session,updated,archived,checked,raw=job
    visible=listing(rpc,workspace,archived,thread=thread)['data']
    if not visible or (visible[0].get('sessionId') or thread)!=session:
        with registry.connection() as db:
            db.execute('UPDATE native_topic_jobs SET checked=? WHERE target=? AND workspace=? AND thread=?',
                       (updated,target,workspace,thread))
        return 'not_visible'
    state=json.loads(raw)
    if not state.get('cursor'):
        state['start']=updated
        state['new_head']=None
        state['full']=True
        state['walked']=0
    batch=rpc.call('thread/turns/list',{'threadId':thread,'limit':8,'cursor':state.get('cursor'),
                                       'sortDirection':'desc','itemsView':'full'})
    turns=[turn for turn in batch['data'] if turn.get('status')!='inProgress' and identifier(turn.get('id'))]
    state['full'] &= not turns or full(turns)
    if turns and not state['new_head']:
        state['new_head']=turns[0]['id']
    stop=next((i for i,t in enumerate(turns) if t['id']==state.get('head')),None)
    selected=turns if stop is None else turns[:stop]
    cursor=batch['nextCursor'] if stop is None else None
    if cursor and cursor==state.get('cursor'):
        raise ValueError('history turn cursor did not advance')
    scope=json.loads(key)
    topic='native-'+digest(thread)
    branch='fork' if visible[0].get('forkedFromId') else 'main'
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        selected_scope,project=topics.current(db,target,key)
        current=db.execute('SELECT id,branch FROM evolution_topics WHERE scope=? AND project=? AND session=?',
                           (selected_scope,project,session)).fetchone()
        if current:
            topic,branch=current
        signed=db.execute('''SELECT 1 FROM plugin_checkpoints WHERE scope=? AND project=? AND session=?
                             AND basis='observed' AND result NOT LIKE 'SKIP_%' LIMIT 1''',
                          (key,project,session)).fetchone()
        actual={t['id']:attribution(t,home,scope,market) for t in selected}
        matched=bool(state.get('matched') or signed or any(actual.values()))
        if matched:
            db.execute('''INSERT OR IGNORE INTO evolution_topics(id,target,branch,session,scope,project)
                          VALUES (?,?,?,?,?,?)''',(topic,target,branch,session,key,project))
        for offset,turn in enumerate(selected,state['walked']):
            found=lead(turn,scope,workspace)
            if found:
                fact=actual[turn['id']]
                found['historical_attribution']=fact or {'kind':'associated_topic_context'}
                found['reconciliation']='REVALIDATION_REQUIRED' if fact else 'INSUFFICIENT_EVIDENCE'
                found['sequence']=state['start']*1_000_000-offset
                db.execute('INSERT OR REPLACE INTO topic_history_leads VALUES (?,?,?,?,?)',
                           (target,topic,branch,found['turn'],encode(found)))
        state['walked']+=len(selected)
        if matched:
            coverage='full_accessible' if not cursor and state['full'] else 'partial'
            db.execute('''INSERT INTO topic_history VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(target,topic,branch) DO UPDATE SET coverage=excluded.coverage,
                source=excluded.source,updated=excluded.updated,cursor=NULL
                WHERE topic_history.thread=excluded.thread AND topic_history.workspace=excluded.workspace''',
                       (target,topic,branch,thread,workspace,'native_discovery',None,coverage,now()))
        if not cursor and not matched:
            db.execute('DELETE FROM topic_history_leads WHERE target=? AND topic=? AND branch=?',(target,topic,branch))
        completed=state['start'] if not cursor else checked
        state.update(cursor=cursor,matched=matched)
        if not cursor:
            state['head']=state['new_head'] if matched else None
        db.execute('UPDATE native_topic_jobs SET checked=?,state=? WHERE target=? AND workspace=? AND thread=?',
                   (completed,encode(state),target,workspace,thread))
    if matched:
        topics.learn(registry,target,topic,branch,full=True)
    return 'attributed' if matched else 'unattributed'


def step(registry):
    """A bounded pass in the existing collector. No native requests from task hooks."""
    instant=int(time())
    with registry.connection() as db:
        source=db.execute('''SELECT n.target,n.workspace,n.scope,n.marketplace,n.home,n.archived,n.cursor,n.next_scan
            FROM native_topic_sources n JOIN evolution_targets t ON t.id=n.target AND t.scope=n.scope
            WHERE t.mode IN ('observe','evolve') AND t.paused=0 AND t.removed=0
            AND (n.next_scan<=? OR(n.status='ready' AND EXISTS(SELECT 1 FROM native_topic_jobs j WHERE j.target=n.target
                 AND j.workspace=n.workspace AND j.updated>j.checked)))
            ORDER BY n.next_scan,n.workspace LIMIT 1''',(instant,)).fetchone()
        if not source:
            return {'stage':'idle'}
        due=source[-1]<=instant
        source=source[:-1]
        try:
            topics.current(db,source[0],source[2])
        except ValueError:
            db.execute("UPDATE native_topic_sources SET status='unavailable',next_scan=? WHERE target=? AND workspace=?",
                       (instant+600,*source[:2]))
            return {'stage':'scope_inactive'}
    from scripts.deploy_macos import DESKTOP
    try:
        with RPC(DESKTOP,source[1],source[4]) as rpc:
            rpc.call('initialize',{'clientInfo':{'name':'cee-scoped-history','version':'1'}})
            rpc.call('initialized')
            count=discover(registry,rpc,source,instant) if due else 0
            with registry.connection() as db:
                job=db.execute('''SELECT thread,session,updated,archived,checked,state FROM native_topic_jobs
                                  WHERE target=? AND workspace=? AND updated>checked
                                  ORDER BY updated,thread LIMIT 1''',source[:2]).fetchone()
            if not job:
                return {'stage':'indexed','listed':count}
            try:
                observed=process_job(registry,rpc,source,job,instant)
            except (ValueError,OSError,KeyError,TypeError,sqlite3.Error):
                with registry.connection() as db:
                    state=json.loads(job[-1])
                    state['coverage']='unavailable_or_partial'
                    db.execute('UPDATE native_topic_jobs SET checked=updated,state=? WHERE target=? AND workspace=? AND thread=?',
                               (encode(state),*source[:2],job[0]))
                observed='thread_unavailable'
            return {'stage':observed,'listed':count}
    except (ValueError,OSError,KeyError,TypeError,sqlite3.Error):
        with registry.connection() as db:
            db.execute("""UPDATE native_topic_sources SET status='unavailable',next_scan=?
                          WHERE target=? AND workspace=?""",(instant+600,*source[:2]))
        return {'stage':'native_history_unavailable'}


def status(db):
    return {'sources':db.execute('SELECT target,workspace,status FROM native_topic_sources ORDER BY target,workspace').fetchall(),
            'topics':db.execute('SELECT target,count(*),sum(CASE WHEN updated<=checked THEN 1 ELSE 0 END) '
                                'FROM native_topic_jobs GROUP BY target').fetchall(),
            'attributed':db.execute("SELECT target,coverage,count(*) FROM topic_history WHERE source='native_discovery' "
                                    "GROUP BY target,coverage ORDER BY target,coverage").fetchall(),
            'unavailable_threads':db.execute("""SELECT target,count(*) FROM native_topic_jobs
                       WHERE json_extract(state,'$.coverage')='unavailable_or_partial' GROUP BY target""").fetchall()}


def sweep(registry, rounds):
    """Drain existing scheduled work in an authorized foreground process."""
    from collections import Counter
    if type(rounds) is not int or not 1<=rounds<=80:
        raise ValueError('choose between 1 and 80 bounded history passes')
    counts=Counter()
    deadline=monotonic()+40
    with service.lock(registry,'collector.lock'):
        for _ in range(rounds):
            if monotonic()>=deadline:
                break
            result=step(registry)
            counts[result['stage']]+=1
            if result['stage']=='idle':
                break
    return {'passes':dict(counts),'model_calls':0}


def reconciliation(db, target):
    """Project established lesson states without approving ambiguous history."""
    from . import evolution, targets
    from .store import scope_key
    item=targets.status(db,target)
    if item['effective_mode'] not in ('evolve','observe'):
        return {'target':target,'state':'target_off','lessons':[]}
    scope=item['descriptor']['scope']
    key=scope_key(scope)
    prior=db.execute('''SELECT id,state,scope,(SELECT scope_level FROM selective_constraints WHERE lesson=l.id)
                        FROM lessons l WHERE json_extract(scope,'$.package')=? AND json_extract(scope,'$.skill')=?
                        ORDER BY updated DESC LIMIT 100''',(scope['package'],scope['skill'])).fetchall()
    integrated={entry[0]:entry[1] for entry in db.execute('''SELECT lesson,disposition FROM evolution_inheritance
                                                            WHERE scope=? AND disposition IN ('INTEGRATED','ACTIVE')''',(key,))
                } if evolution.active_version(db,key) else {}
    result=[]
    for lesson,state,edition,authority in prior:
        if state in ('reopened','regressed'):
            disposition='REGRESSION'
        elif state in ('retired','superseded'):
            disposition='SUPERSEDED'
        elif state not in ('validated','approved'):
            disposition='INSUFFICIENT_EVIDENCE'
        elif integrated.get(lesson)=='INTEGRATED':
            disposition='ALREADY_INTEGRATED'
        elif edition!=key or authority in ('PROJECT_SPECIFIC','ARTIFACT_SPECIFIC'):
            disposition=('PROJECT_SPECIFIC' if authority in ('PROJECT_SPECIFIC','ARTIFACT_SPECIFIC')
                         else 'REVALIDATION_REQUIRED')
        elif db.execute('SELECT 1 FROM evolution_opportunities WHERE target=? AND lesson=?',(target,lesson)).fetchone():
            disposition='IMPROVEMENT_REQUIRED'
        else:
            disposition='REUSABLE_GUIDANCE'
        result.append({'lesson':lesson,'state':state,'edition':json.loads(edition)['version'],'disposition':disposition})
    return {'target':target,'edition':scope['version'],'lessons':result}


def finalize(config, cwd, payload):
    session,turn=payload.get('session_id'),payload.get('turn_id')
    if not identifier(session) or not identifier(turn) or payload.get('stop_hook_active') is not False:
        return {}
    with runtime.engine(config) as db:
        if db is None:
            return {}
        candidates=db.execute('''SELECT DISTINCT n.target,n.scope,p.project,p.evidence,p.result FROM native_topic_sources n
                                JOIN plugin_checkpoints p ON p.scope=n.scope AND p.session=? AND p.turn=?
                                WHERE n.workspace=? AND p.basis='observed' ORDER BY p.evidence LIMIT 12''',
                              (session,turn,str(cwd))).fetchall()
        valid=[(target,scope,project,evidence) for target,scope,project,evidence,result in candidates
               if result in OUTCOMES and runtime.admitted(db,{'scope':json.loads(scope),'project':project})]
    if not valid:
        return {}
    # The runtime read connection is intentionally read-only. Record the exact
    # finalization on the existing receipt journal, independent of the learner.
    database=Path(config['registry'])/'registry.sqlite'
    from contextlib import closing
    runtime.private_file(database)
    with closing(sqlite3.connect(database.as_uri()+'?mode=rw',uri=True,timeout=.05)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        for target,scope,project,evidence in valid:
            if not runtime.admitted(db,{'scope':json.loads(scope),'project':project}):
                continue
            if db.execute('INSERT OR IGNORE INTO native_topic_finalizations VALUES (?,?,?,?,?,?)',
                          (target,scope,digest(session),digest(turn),evidence,now())).rowcount:
                return {'systemMessage':runtime.MESSAGES['evaluated']}
    return {}
