"""Topic-scoped context windows and semantic receipts for the existing CEE foreground."""

from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from . import component, discovery, evolution, runtime, service, targets
from .store import digest, encode, identifier, now, scope_key
from .topic_history import RPC


DDL = (
    """CREATE TABLE IF NOT EXISTS semantic_topics (
        id TEXT PRIMARY KEY, workspace TEXT NOT NULL, thread TEXT NOT NULL, session TEXT NOT NULL,
        anchor TEXT, summary TEXT NOT NULL, analyzed_at TEXT, pending TEXT, UNIQUE(workspace,thread))""",
    """CREATE TABLE IF NOT EXISTS semantic_runs (
        id TEXT PRIMARY KEY, topic TEXT NOT NULL, mode TEXT NOT NULL, plan TEXT NOT NULL,
        position TEXT NOT NULL, pending TEXT, summary TEXT NOT NULL, state TEXT NOT NULL,
        boundary TEXT, scopes TEXT NOT NULL, updated TEXT NOT NULL, work TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS semantic_windows (
        run TEXT NOT NULL, receipt TEXT NOT NULL, position TEXT NOT NULL, at TEXT NOT NULL,
        PRIMARY KEY(run,receipt))""",
    """CREATE TABLE IF NOT EXISTS semantic_findings (
        id TEXT PRIMARY KEY, topic TEXT NOT NULL, target TEXT NOT NULL, scope TEXT NOT NULL,
        fact TEXT NOT NULL, at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS semantic_target_checkpoints (
        topic TEXT NOT NULL, target TEXT NOT NULL, scope TEXT NOT NULL, run TEXT NOT NULL,
        anchor TEXT, analyzed_at TEXT NOT NULL, PRIMARY KEY(topic,target))""",
    """CREATE TABLE IF NOT EXISTS semantic_boundaries (
        id TEXT PRIMARY KEY, workspace TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL,
        activated INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL, UNIQUE(workspace,session,turn))""",
    """CREATE TABLE IF NOT EXISTS semantic_foreground (
        workspace TEXT NOT NULL, session TEXT NOT NULL, emitted TEXT NOT NULL, PRIMARY KEY(workspace,session))""",
)
FINDINGS = {'ALREADY_INTEGRATED','REUSABLE_GUIDANCE','IMPROVEMENT_REQUIRED','REVALIDATION_REQUIRED',
            'PROJECT_SPECIFIC','SUPERSEDED','REGRESSION','INSUFFICIENT_EVIDENCE'}
CONFIDENCE = {'confirmed','supported','possible','insufficient'}
MEANINGFUL = {'deliverable','development','review','correction','technical-workflow','consolidation'}
FIELDS = {'target','confidence','category','disposition','trajectory','evidence','current_source','source_anchor','lesson'}
TOPIC_LIMIT = 12000
READ_BOUND = 8


def admitted_routes(db, workspace):
    candidates = db.execute('''SELECT t.id,t.descriptor,t.mode,n.home,n.marketplace FROM native_topic_sources n
                               JOIN evolution_targets t ON t.id=n.target AND t.scope=n.scope
                               WHERE n.workspace=? AND t.paused=0 AND t.removed=0''',(str(workspace),)).fetchall()
    result = {}
    for name, raw, mode, home, marketplace in candidates:
        spec = json.loads(raw)
        if runtime.admitted(db, spec):
            result[name] = {'scope':spec['scope'],'project':spec['project'],'mode':mode,'home':home,
                            'marketplace':marketplace,'source':spec['source']}
    return result


def verified_topic(rpc, workspace, thread):
    for archived in (False,True):
        details = discovery.listing(rpc,workspace,archived,thread=thread)['data']
        if details:
            if len(details)!=1:
                raise ValueError('topic identity is ambiguous')
            return details[0]
    raise ValueError('topic is unavailable to the current account in this workspace')


def native(workspace, routes):
    homes={entry['home'] for entry in routes.values()}
    if len(homes)!=1:
        raise ValueError('select an unambiguous authorized Codex home')
    from scripts.deploy_macos import DESKTOP
    return RPC(DESKTOP,workspace,homes.pop())


def initialize(rpc):
    rpc.call('initialize',{'clientInfo':{'name':'cee-topic-foreground','version':'1'},
                           'capabilities':{'experimentalApi':True}})
    rpc.call('initialized')


def plan_turns(rpc, thread, anchor, active):
    """Index turn IDs only, stopping at the exact previously assessed position."""
    plan,cursor=[],None
    seen=set()
    while True:
        result=rpc.call('thread/turns/list',{'threadId':thread,'itemsView':'notLoaded','limit':40,
                                           'sortDirection':'desc','cursor':cursor})
        for turn in result['data']:
            identity=turn['id']
            if not identifier(identity) or identity in seen:
                raise ValueError('native turn order could not be verified')
            seen.add(identity)
            if identity==anchor.get('turn'):
                return [identity,*reversed(plan)]
            if turn['status']!='inProgress' or identity==active:
                plan.append(identity)
        next_cursor=result['nextCursor']
        if next_cursor is None:
            if anchor:
                raise ValueError('prior semantic position is unavailable in this topic; choose an explicit full pass')
            return list(reversed(plan))
        if cursor==next_cursor:
            raise ValueError('native turns cursor did not advance')
        cursor=next_cursor


def semantic_base(db, identity, routes, full):
    if full:
        return {},routes,{'context':'','counts':{}}
    previous={row[0]:row[1:] for row in db.execute('''
        SELECT t.target,t.anchor,t.run,t.analyzed_at FROM semantic_target_checkpoints t WHERE t.topic=?''',
                                                       (identity,))}
    missing={name:route for name,route in routes.items() if name not in previous}
    if missing:
        return {},missing,{'context':'','counts':{}}
    anchor,run,_=min((previous[name] for name in routes),key=lambda row:row[2])
    same={name:route for name,route in routes.items() if previous[name][0]==anchor}
    summary=db.execute('SELECT summary FROM semantic_runs WHERE id=?',(run,)).fetchone()
    return json.loads(anchor or '{}'),same,json.loads(summary[0]) if summary else {'context':'','counts':{}}


def visible_ticket(db, workspace, thread, ticket=None):
    if os.environ.get('CODEX_THREAD_ID')!=thread:
        raise ValueError('visible-context learning requires the active Codex foreground')
    row=db.execute('''SELECT id FROM semantic_boundaries WHERE workspace=? AND session=?
                      AND julianday(at)>=julianday('now','-2 hours') ORDER BY rowid DESC LIMIT 1''',
                   (str(workspace),thread)).fetchone()
    if not row or ticket and ticket!=row[0]:
        raise ValueError('visible-context learning has no current native completion boundary')
    return row[0]


def visible_start(registry, identity, workspace, thread, routes, ticket, work):
    """Use only context the foreground already has. This reads no stored transcript."""
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        boundary=visible_ticket(db,workspace,thread,ticket)
        run=digest([identity,boundary,'visible',sorted(routes)])
        current=db.execute('SELECT state FROM semantic_runs WHERE id=?',(run,)).fetchone()
        if current:
            return {'run':run,'mode':'visible','status':current[0],'history':'unavailable'}
        previous=db.execute('SELECT session FROM semantic_topics WHERE id=?',(identity,)).fetchone()
        if previous and previous[0]!=thread:
            raise ValueError('the visible session does not match the existing topic')
        db.execute("INSERT OR IGNORE INTO semantic_topics VALUES (?,?,?,?,NULL,'{}',NULL,NULL)",
                   (identity,str(workspace),thread,thread))
        position={'index':0,'after':None,'last':{},'origin':{},'fragment':None,'limit':None}
        db.execute('INSERT INTO semantic_runs VALUES (?,?,?,?,?,NULL,?,?,?,?,?,?)',
                   (run,identity,'visible','[]',encode(position),encode({'context':'','counts':{}}),
                    'pending',boundary,encode(routes),now(),work))
    return {'run':run,'mode':'visible','status':'ready','history':'unavailable','targets':sorted(routes)}


def start(registry, workspace, thread, *, target=None, ticket=None, full=False, foreground=False, work=None):
    workspace=Path(workspace).resolve(strict=True)
    if not identifier(thread):
        raise ValueError('select a single native topic ID')
    if work not in MEANINGFUL and (foreground or ticket or work is not None):
        raise ValueError('select the actual meaningful work boundary for foreground learning')
    identity=digest([str(workspace),thread])
    with service.lock(registry,'semantic-topic.lock'):
        with registry.connection() as db:
            routes=admitted_routes(db,workspace)
            if target:
                routes={n:r for n,r in routes.items() if n==target}
            prior=db.execute('SELECT session,anchor,summary,pending FROM semantic_topics WHERE id=?',(identity,)).fetchone()
            boundary=db.execute('SELECT workspace,session,turn FROM semantic_boundaries WHERE id=?',(ticket,)).fetchone() if ticket else None
            if not routes or ticket and (not boundary or boundary[0]!=str(workspace)):
                raise ValueError('no eligible foreground scope for the selected topic')
        with native(workspace,routes) as rpc:
            initialize(rpc)
            try:
                observed=verified_topic(rpc,str(workspace),thread)
            except ValueError:
                if foreground and not full:
                    return visible_start(registry,identity,workspace,thread,routes,ticket,work)
                raise
            session=observed.get('sessionId') or observed['id']
            if not identifier(session) or boundary and boundary[1]!=session or prior and prior[0]!=session:
                raise ValueError('native session does not match the selected foreground topic')
            if foreground and not ticket:
                with registry.connection() as db:
                    local=db.execute('''SELECT id,workspace,session,turn FROM semantic_boundaries
                        WHERE workspace=? AND session=? AND julianday(at)>=julianday('now','-2 hours')
                        ORDER BY rowid DESC LIMIT 1''',(str(workspace),session)).fetchone()
                if not local:
                    raise ValueError('no recent native foreground boundary for this topic')
                ticket,boundary=local[0],local[1:]
            if prior and prior[3]:
                with registry.connection() as db:
                    existing=db.execute('SELECT mode,scopes,boundary FROM semantic_runs WHERE id=? AND state=\'pending\'',
                                        (prior[3],)).fetchone()
                    if not existing or any(routes.get(name)!=scope for name,scope in json.loads(existing[1]).items()):
                        raise ValueError('unfinished topic work belongs to a different scope selection')
                    if ticket:
                        db.execute('UPDATE semantic_runs SET boundary=? WHERE id=?',(ticket,prior[3]))
                return {'run':prior[3],'mode':existing[0],'status':'resumed'}
            with registry.connection() as db:
                anchor,routes,summary=semantic_base(db,identity,routes,full)
            active=boundary[2] if boundary else None
            plan=plan_turns(rpc,thread,anchor,active)
            active_end=None
            if active in plan:
                try:
                    page=rpc.call('thread/items/list',item_query(thread,active)|{'sortDirection':'desc'})
                except ValueError:
                    page={'data':[]}
                if page['data'] and page['data'][0].get('turnId')==active:
                    latest=page['data'][0]['item'].get('id')
                    if not isinstance(latest,str) or not latest:
                        raise ValueError('active topic has no stable native item boundary')
                    active_end={'turn':active,'item':latest}
                else:
                    plan.remove(active)
        if not plan:
            if foreground and not full:
                return visible_start(registry,identity,workspace,thread,routes,ticket,work)
            return {'status':'no_accessible_context'}
        mode='incremental' if anchor else 'retrospective'
        run=digest([identity,anchor,plan,sorted(routes),ticket,now()])
        position={'index':0,'after':anchor.get('item'),'last':anchor,'origin':anchor,'fragment':None,'limit':active_end}
        with registry.connection() as db:
            db.execute('''INSERT INTO semantic_topics VALUES (?,?,?,?,NULL,'{}',NULL,?)
                          ON CONFLICT(id) DO UPDATE SET pending=excluded.pending''',
                       (identity,str(workspace),thread,session,run))
            db.execute('INSERT INTO semantic_runs VALUES (?,?,?,?,?,NULL,?,?,?,?,?,?)',
                       (run,identity,mode,encode(plan),encode(position),encode(summary),'pending',ticket,encode(routes),
                        now(),work or 'consolidation'))
        return {'run':run,'mode':mode,'status':'ready','targets':sorted(routes)}


def run_state(db, run):
    row=db.execute('''SELECT r.topic,r.mode,r.plan,r.position,r.pending,r.summary,r.state,r.boundary,r.scopes,
                            t.workspace,t.thread,t.session
                     FROM semantic_runs r JOIN semantic_topics t ON t.id=r.topic WHERE r.id=?''',(run,)).fetchone()
    if not row or row[6]!='pending':
        raise ValueError('no pending semantic run with that reference')
    topic,mode,plan,position,pending,summary,_,ticket,scopes,workspace,thread,session=row
    routes=json.loads(scopes)
    current=admitted_routes(db,workspace)
    if any(current.get(name)!=route for name,route in routes.items()):
        raise ValueError('the target or its authorization changed during learning')
    return topic,mode,json.loads(plan),json.loads(position),json.loads(pending or 'null'),json.loads(summary),ticket,routes,workspace,thread,session


def project_item(item):
    kind=item.get('type')
    fields={
        'userMessage':('content',),'agentMessage':('text',),'fileChange':('changes','status'),
        'commandExecution':('command','cwd','pluginId','scriptPath','exitCode','status'),
        'mcpToolCall':('server','tool','pluginId','status'),'dynamicToolCall':('namespace','tool','status'),
        'enteredReviewMode':('review',),'exitedReviewMode':('review',),'plan':('text',),
    }
    if kind=='userMessage':
        return {'type':kind,'content':[
            {k:x[k] for k in ('type','text','name','path') if k in x}
            if x.get('type') in ('text','skill','mention') else {'type':x.get('type'),'content':'deferred'}
            for x in item.get('content',[])]}
    if kind=='fileChange':
        return {'type':kind,'status':item.get('status'),'changes':[
            {k:x[k] for k in ('path','kind') if k in x} for x in item.get('changes',[])]}
    return {k:item[k] for k in ('type',*fields.get(kind,())) if k in item}


def item_query(thread,turn):
    return {'threadId':thread,'turnId':turn,'limit':1,'sortDirection':'asc',
            'deferImages':True,'deferOutput':{'commandExecution':True,'mcpToolCall':True}}


def build_window(rpc, thread, plan, position, routes):
    """Bounded item pages, with a content hash across partial-item offsets."""
    rows=[]
    native_items=[]
    consumed=0
    index=position['index']
    after=position['after']
    last=position['last']
    fragment=position['fragment']
    limit=position.get('limit')
    while index<len(plan) and len(rows)<READ_BOUND and consumed<TOPIC_LIMIT:
        turn=plan[index]
        at_limit=limit is not None and turn==limit['turn']
        if at_limit and after==limit['item']:
            index,after=index+1,None
            continue
        params=item_query(thread,turn)
        if after:
            params['cursor']={'type':'item','itemId':after}
        response=rpc.call('thread/items/list',params)
        if not response['data']:
            index,after=index+1,None
            if fragment or at_limit:
                raise ValueError('a partly reviewed item disappeared')
            continue
        entry=response['data'][0]
        item=entry['item']
        name=item.get('id')
        if entry.get('turnId')!=turn or not isinstance(name,str) or not 0<len(name)<=256 or name==after:
            raise ValueError('native item position was not verified')
        data=encode(project_item(item))
        if fragment and (fragment['item']!=name or fragment['hash']!=digest(data)):
            raise ValueError('a partially analyzed native item changed')
        offset=fragment['offset'] if fragment else 0
        section=data[offset:offset+TOPIC_LIMIT-consumed]
        references=f'{turn}:{name}:{offset}'
        rows.append({'reference':references,'length':len(data),'type':item.get('type'),'content':section})
        consumed+=len(section)
        if item.get('type') in ('userMessage','commandExecution','mcpToolCall'):
            native_items.append(item)
        if offset+len(section)<len(data):
            fragment={'item':name,'offset':offset+len(section),'hash':digest(data)}
            break
        fragment=None
        after=name
        last={'turn':turn,'item':name}
        if at_limit and name==limit['item'] or response.get('nextCursor') is None and not at_limit:
            index,after=index+1,None
        elif response.get('nextCursor') is None:
            raise ValueError('the authorized active topic boundary is unavailable')
    post={'index':index,'after':after,'last':last,'origin':position['origin'],'fragment':fragment,'limit':limit}
    observations={}
    for target,route in routes.items():
        match=discovery.attribution({'status':'completed','items':native_items},
                                    route['home'],route['scope'],route['marketplace'])
        if match:
            observations[target]=match
    return rows,post,observations


def window(registry, run):
    with service.lock(registry,'semantic-topic.lock'):
        with registry.connection() as db:
            topic,mode,plan,position,issued,summary,ticket,routes,workspace,thread,session=run_state(db,run)
            if mode=='visible':
                visible_ticket(db,workspace,thread,ticket)
        if mode=='visible':
            entries=[{'reference':f'foreground:{ticket}','type':'visible_current_work',
                      'content':'Assess only material work already visible in this foreground. Historical context was unavailable.'}]
            post,observations=position,{}
        else:
            with native(workspace,routes) as rpc:
                initialize(rpc)
                observed=verified_topic(rpc,workspace,thread)
                if (observed.get('sessionId') or observed['id'])!=session:
                    raise ValueError('the authorized topic session changed')
                entries,post,observations=build_window(rpc,thread,plan,position,routes)
        token=digest([run,position,entries,post,observations])
        confirmed=sorted(name for name,fact in observations.items() if fact['kind']=='versioned_skill_and_native_tool')
        pending={'id':token,'references':[e['reference'] for e in entries],'position':post,
                 'confirmed':confirmed,'terminal':post['index']==len(plan)}
        if issued and issued!=pending:
            raise ValueError('issued semantic context changed; keep the previous checkpoint')
        with registry.connection() as db:
            db.execute('UPDATE semantic_runs SET pending=? WHERE id=?',(encode(pending),run))
        # Only the foreground reader receives context. Nothing from entries is stored in CEE.
        return {'run':run,'mode':mode,'batch':token,'terminal':pending['terminal'],'prior':summary['context'],
                'targets':routes,'items':entries,'native_observations':observations}


def earlier(registry, run, turn, *, after=None, offset=0):
    """Read one item from an earlier turn on the same current-account topic."""
    if not identifier(turn) or not 0<=offset<=8*1024*1024:
        raise ValueError('choose an exact turn and bounded item offset')
    with registry.connection() as db:
        _,mode,_,_,_,_,_,routes,workspace,thread,session=run_state(db,run)
        if mode=='visible':
            raise ValueError('stored context is unavailable during a visible-only foreground run')
    with native(workspace,routes) as rpc:
        initialize(rpc)
        verified=verified_topic(rpc,workspace,thread)
        if (verified.get('sessionId') or verified['id'])!=session:
            raise ValueError('the authorized topic session changed')
        request=item_query(thread,turn)
        if after:
            request['cursor']={'type':'item','itemId':after}
        items=rpc.call('thread/items/list',request)['data']
    if not items:
        return {'status':'no_item'}
    if items[0].get('turnId')!=turn:
        raise ValueError('native item was outside the selected turn')
    item=items[0]['item']
    content=encode(project_item(item))
    return {'item':item['id'],'offset':offset,'length':len(content),'content':content[offset:offset+TOPIC_LIMIT]}


def review_finding(db, route, pending, finding):
    if (not isinstance(finding,dict) or set(finding)!=FIELDS
            or finding['confidence'] not in CONFIDENCE or finding['disposition'] not in FINDINGS
            or not identifier(finding['category']) or not isinstance(finding['trajectory'],str)
            or not 1<=len(finding['trajectory'])<=1200 or not isinstance(finding['evidence'],list)
            or not 1<=len(finding['evidence'])<=8 or not set(finding['evidence'])<=set(pending['references'])):
        raise ValueError('semantic finding requires a bounded trajectory and exact issued native references')
    if finding['confidence']=='confirmed' and finding['target'] not in pending['confirmed']:
        raise ValueError('exact native confirmation was not present in the issued window')
    current=scope_key(route['scope'])
    if (finding['current_source'] is not None and finding['current_source']!=route['scope']['source_digest'] or
            finding['disposition'] in ('ALREADY_INTEGRATED','IMPROVEMENT_REQUIRED','REGRESSION') and
            finding['current_source'] is None):
        raise ValueError('source conclusions require the current pinned edition')
    anchor=finding['source_anchor']
    if finding['current_source'] is not None:
        if not route['source'] or not isinstance(anchor,dict) or set(anchor)!={'path','sha256'}:
            raise ValueError('source conclusions require a reference to a pinned source file')
        path=str(targets.relative(anchor['path']))
        spec={'scope':route['scope'],'source':route['source']}
        commit=route['source']['commit']
        if int(component.git(spec,'cat-file','-s',f'{commit}:{path}'))>512*1024 or sha256_bytes(
                component.git(spec,'show',f'{commit}:{path}'))!=anchor['sha256']:
            raise ValueError('claimed source reference does not match the pinned file')
    elif anchor is not None:
        raise ValueError('a source reference requires its exact edition')
    lesson=finding['lesson']
    if lesson is not None and not identifier(lesson):
        raise ValueError('use an exact independently validated lesson ID')
    validated = db.execute('''SELECT l.revision,h.evidence FROM lessons l JOIN lesson_history h ON h.id=l.id
        JOIN evidence e ON e.identity=h.evidence AND e.scope=l.scope
        JOIN producers p ON p.id=e.actor AND p.scope=e.scope AND p.active=1
        WHERE l.id=? AND l.scope=? AND l.state IN ('validated','approved')
        AND l.basis IN ('controlled','observed') AND p.role IN ('reviewer','owner')
        AND h.event IN ('validated','approved') ORDER BY h.at DESC LIMIT 1''',(lesson,current)).fetchone() if lesson else None
    if lesson and not validated:
        raise ValueError('the referenced lesson lacks independently scoped validation')
    if (validated and route['mode']=='evolve' and finding['confidence'] in ('confirmed','supported')
            and finding['disposition'] in ('IMPROVEMENT_REQUIRED','REGRESSION')):
        if not db.execute('''SELECT 1 FROM evolution_inheritance WHERE scope=? AND lesson=?
                             AND disposition='INTEGRATED' ''',(current,lesson)).fetchone():
            evolution.queue_validated(db,lesson,validated[1])
    return bool(validated)


def sha256_bytes(data):
    return sha256(data).hexdigest()


@contextmanager
def recording(registry, run, receipt_id):
    with service.lock(registry,'semantic-topic.lock'):
        with registry.connection() as db:
            duplicate=db.execute('SELECT 1 FROM semantic_windows WHERE run=? AND receipt=?',(run,receipt_id)).fetchone()
            if not duplicate:
                _,mode,_,_,_,_,ticket,routes,workspace,thread,session=run_state(db,run)
                if mode=='visible':
                    visible_ticket(db,workspace,thread,ticket)
        if not duplicate and mode!='visible':
            with native(workspace,routes) as rpc:
                initialize(rpc)
                observed=verified_topic(rpc,workspace,thread)
                if (observed.get('sessionId') or observed['id'])!=session:
                    raise ValueError('the authorized topic session changed before recording')
        with registry.connection() as db:
            yield db


def record(registry, run, receipt):
    if (not isinstance(receipt,dict) or set(receipt)!={'schema','batch','summary','findings'}
            or receipt['schema']!='cee.semantic.v1' or not isinstance(receipt['summary'],str)
            or len(receipt['summary'])>2800 or not isinstance(receipt['findings'],list)
            or len(receipt['findings'])>12):
        raise ValueError('supply a bounded foreground semantic receipt')
    receipt_id=digest(receipt)
    with recording(registry,run,receipt_id) as db:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM semantic_windows WHERE run=? AND receipt=?',(run,receipt_id)).fetchone():
            return {'status':'duplicate','run':run}
        topic,mode,_,_,pending,summary,_,routes,_,_,_=run_state(db,run)
        if not pending or pending['id']!=receipt['batch']:
            raise ValueError('semantic receipt does not match the issued native context window')
        if pending['references'] and not receipt['summary'].strip():
            raise ValueError('completed semantic processing requires a bounded cumulative analysis')
        counts=Counter(summary['counts'])
        for finding in receipt['findings']:
            if not isinstance(finding,dict) or finding.get('target') not in routes:
                raise ValueError('semantic finding targets an unselected registered skill')
            name=finding['target']
            route=routes[name]
            validated=review_finding(db,route,pending,finding)
            scope=scope_key(route['scope'])
            # Reference order and prose changes cannot duplicate a finding for the same native evidence.
            identity=digest([topic,name,finding['category'],sorted({ref.rsplit(':',1)[0] for ref in finding['evidence']})])
            fact=finding | {'independently_validated':validated,'basis':'foreground_historical_assessment'}
            added=db.execute('INSERT OR IGNORE INTO semantic_findings VALUES (?,?,?,?,?,?)',
                             (identity,topic,name,scope,encode(fact),now())).rowcount
            if added:
                counts['findings']+=1
                counts['validated_links']+=int(validated)
        next_summary={'context':receipt['summary'],'counts':dict(counts)}
        post=pending['position']
        db.execute('INSERT INTO semantic_windows VALUES (?,?,?,?)',(run,receipt_id,encode(post),now()))
        db.execute('UPDATE semantic_runs SET position=?,pending=NULL,summary=?,state=?,updated=? WHERE id=?',
                   (encode(post),encode(next_summary),'complete' if pending['terminal'] else 'pending',now(),run))
        if mode=='visible':
            db.execute("UPDATE semantic_runs SET state='visible_complete' WHERE id=?",(run,))
            return {'status':'visible_complete','history':'unavailable','run':run,'mode':mode,**counts}
        if pending['terminal']:
            fresh=bool(post['last'] and post['origin']!=post['last'])
            if fresh:
                db.execute('UPDATE semantic_topics SET anchor=?,summary=?,analyzed_at=?,pending=NULL WHERE id=?',
                           (encode(post['last']),encode(next_summary),now(),topic))
                for target,route in routes.items():
                    db.execute('INSERT OR REPLACE INTO semantic_target_checkpoints VALUES (?,?,?,?,?,?)',
                               (topic,target,scope_key(route['scope']),run,encode(post['last']),now()))
            else:
                db.execute('UPDATE semantic_topics SET pending=NULL WHERE id=?',(topic,))
                db.execute("UPDATE semantic_runs SET state='no_new_context' WHERE id=?",(run,))
    status = ('complete' if fresh else 'no_new_context') if pending['terminal'] else 'continue'
    return {'status':status,'run':run,'mode':mode,**counts}


def status(db):
    return {'topics':db.execute('SELECT count(*) FROM semantic_topics WHERE analyzed_at IS NOT NULL').fetchone()[0],
            'pending':db.execute("SELECT count(*) FROM semantic_runs WHERE state='pending'").fetchone()[0],
            'visible_completions':db.execute("SELECT count(*) FROM semantic_runs WHERE state='visible_complete'").fetchone()[0],
            'findings':db.execute('SELECT count(*) FROM semantic_findings').fetchone()[0]}


def abandon(registry, run):
    """Release an interrupted foreground run without changing its prior checkpoint."""
    with service.lock(registry,'semantic-topic.lock'),registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute("SELECT topic FROM semantic_runs WHERE id=? AND state='pending'",(run,)).fetchone()
        if not row:
            raise ValueError('no pending semantic run with that reference')
        db.execute("UPDATE semantic_runs SET state='abandoned',pending=NULL,updated=? WHERE id=?",(now(),run))
        db.execute('UPDATE semantic_topics SET pending=NULL WHERE id=? AND pending=?',(row[0],run))
    return {'status':'abandoned','run':run}


def foreground(config, payload, cwd):
    """The registered native hook passes control to the ordinary foreground only."""
    event=payload.get('hook_event_name')
    session,turn=payload.get('session_id'),payload.get('turn_id')
    reset=event=='SessionStart' and payload.get('source') in ('resume','fork','clear')
    if not identifier(session) or not reset and not identifier(turn):
        return {}
    with runtime.engine(config) as db:
        if db is None or not admitted_routes(db,cwd):
            return {}
    boundary=digest([str(cwd),session,turn])
    database=Path(config['registry'])/'registry.sqlite'
    runtime.private_file(database)
    from contextlib import closing
    with closing(sqlite3.connect(database.as_uri()+'?mode=rw',uri=True,timeout=.05)) as db,db:
        if reset:
            db.execute('DELETE FROM semantic_foreground WHERE workspace=? AND session=?',(str(cwd),session))
            return {}
        if event=='UserPromptSubmit':
            db.execute('INSERT OR IGNORE INTO semantic_boundaries VALUES (?,?,?,?,0,?)',
                       (boundary,str(cwd),session,turn,now()))
            first=db.execute('INSERT OR IGNORE INTO semantic_foreground VALUES (?,?,?)',
                             (str(cwd),session,now())).rowcount
            if first:
                return {'hookSpecificOutput':{'hookEventName':'UserPromptSubmit','additionalContext':
                    'CEE-LAST is available in this registered workspace. Do the user task first. At meaningful '
                    'completion, use the existing cee-last skill. Run ~/.local/share/cee/bin/cee learn start with '
                    f'this workspace, --foreground and the applicable --work category. Native session {session}. '
                    'Skip trivial turns. Use only the existing foreground and this topic.'}}
            return {}
        if event=='Stop' and payload.get('stop_hook_active') is False:
            completed=db.execute('''SELECT r.id FROM semantic_runs r JOIN semantic_topics t ON t.id=r.topic
                                    WHERE r.boundary=? AND (r.state='visible_complete' OR
                                      (r.state='complete' AND t.anchor IS NOT NULL))
                                    AND t.session=? AND t.workspace=? LIMIT 1''',(boundary,session,str(cwd))).fetchone()
            if completed and db.execute('UPDATE semantic_boundaries SET activated=1 WHERE id=? AND activated=0',
                                        (boundary,)).rowcount:
                return {'systemMessage':runtime.MESSAGES['evaluated']}
    return {}
