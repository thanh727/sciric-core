"""Incremental topic learning from existing authenticated plugin checkpoints."""

import json

from . import targets
from .selective import opted_out
from .store import digest, encode, identifier, now


DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_topics (
        id TEXT NOT NULL, target TEXT NOT NULL, branch TEXT NOT NULL, session TEXT NOT NULL,
        scope TEXT NOT NULL, project TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
        retrospective INTEGER NOT NULL DEFAULT 0, checkpoint_at TEXT, evolved_at TEXT,
        PRIMARY KEY(target,id,branch), UNIQUE(scope,project,session))""",
    """CREATE TABLE IF NOT EXISTS evolution_experience (
        target TEXT NOT NULL, topic TEXT NOT NULL, branch TEXT NOT NULL, evidence TEXT NOT NULL,
        seq INTEGER NOT NULL, event TEXT NOT NULL, result TEXT NOT NULL, pending INTEGER NOT NULL,
        lineage TEXT NOT NULL, PRIMARY KEY(target,topic,branch,evidence))""",
    "CREATE INDEX IF NOT EXISTS evolution_experience_order ON evolution_experience(target,topic,branch,seq)",
    "CREATE INDEX IF NOT EXISTS evolution_experience_evidence ON evolution_experience(evidence)",
    "CREATE INDEX IF NOT EXISTS plugin_checkpoint_topic ON plugin_checkpoints(scope,project,session,evidence)",
    """CREATE TABLE IF NOT EXISTS evolution_consolidations (
        id TEXT PRIMARY KEY, target TEXT NOT NULL, scope TEXT NOT NULL,
        proposal TEXT NOT NULL, at TEXT NOT NULL)""",
)
TOPIC_COLUMNS = 'id,target,branch,session,scope,project,cursor,retrospective,checkpoint_at,evolved_at'
SKIP = {'workspace_opted_out','target_off','SKIP_NO_SKILL_USED','SKIP_DUPLICATE_EVIDENCE',
        'SKIP_NO_NEW_EVIDENCE','SKIP_NO_IMPROVEMENT_OPPORTUNITY','revision_duplicate',
        'plugin_guidance_application_duplicate'}
MATERIAL = {'LEARNING_CANDIDATE', 'EXISTING_LESSON_UPDATED', 'CAPABILITY_REGRESSION', 'INSUFFICIENT_EVIDENCE'}
LINEAGE = {'task', 'artifact', 'revision', 'predecessor', 'artifact_sha256', 'defect', 'attempt', 'outcome',
           'requested_change', 'attempted_modification', 'validation_method', 'lesson', 'delivery', 'decision',
           'feedback_class'}


def current(db, target, selection=None):
    row = db.execute('SELECT scope,project FROM evolution_targets WHERE id=?', (target,)).fetchone()
    if row and selection is not None and selection != row[0]:
        from .evolution import active_version
        alias = active_version(db, selection)
        if alias is None or alias[0] != target:
            raise ValueError('the topic version is outside the selected target')
        row = (selection,row[1])
    if not row or targets.scope_mode(db, *row) not in ('observe', 'evolve') or opted_out(db, json.loads(row[0])):
        raise ValueError('learning requires an active selected target and workspace')
    binding = db.execute('SELECT project FROM plugin_projects WHERE scope=?', (row[0],)).fetchone()
    if binding != (row[1],):
        raise ValueError('topic requires the existing producer project binding')
    return row


def bind(registry, target, topic, branch, session, *, scope=None):
    if not all(identifier(part) for part in (target, topic, branch, session)):
        raise ValueError('target, topic, branch and native producer session must be explicit identifiers')
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        from .store import scope_key
        scope, project = current(db, target, scope_key(scope) if scope is not None else None)
        previous = db.execute('SELECT session,scope,project FROM evolution_topics WHERE target=? AND id=? AND branch=?',
                              (target, topic, branch)).fetchone()
        if previous is not None and previous != (session, scope, project):
            raise ValueError('the existing topic branch is pinned to another session or source version')
        if previous is None:
            db.execute('INSERT INTO evolution_topics(id,target,branch,session,scope,project) VALUES (?,?,?,?,?,?)',
                       (topic, target, branch, session, scope, project))
        return {'target': target, 'topic': topic, 'branch': branch, 'coverage': 'explicit_producer_session'}


def checkpoint(db, target, topic, branch):
    return db.execute(f'SELECT {TOPIC_COLUMNS} FROM evolution_topics WHERE target=? AND id=? AND branch=?',
                      (target, topic, branch)).fetchone()


def retain(db, context, seq, evidence, event, result, payload):
    topic, target, branch = context[:3]
    relevant = event != 'usage' or result in MATERIAL or result.endswith('_pending')
    if relevant and result not in SKIP:
        body = payload['body']
        assessment = body.get('assessment')
        classification = assessment.get('feedback_class') if isinstance(assessment, dict) else body.get('feedback_class')
        meta = {name: value for name, value in body.items() if name in LINEAGE and value is not None}
        if classification is not None and event == 'feedback':
            meta['owner_feedback_class'] = classification
        meta['source_reference'] = payload['reference']
        db.execute('''INSERT INTO evolution_experience VALUES (?,?,?,?,?,?,?,?,?)
                      ON CONFLICT(target,topic,branch,evidence) DO UPDATE SET result=excluded.result,
                      pending=excluded.pending,lineage=excluded.lineage''',
                   (target, topic, branch, evidence, seq, event, result,
                    int(result.endswith('_pending') or result == 'INSUFFICIENT_EVIDENCE' or result.endswith('_unresolved')),
                    encode(meta)))
        return 1
    return 0


def on_event(db, seq, evidence, key, event, result, payload):
    session = payload['body'].get('session')
    project = payload['project']
    if not session or targets.scope_mode(db, key, project) not in ('observe', 'evolve'):
        return
    context = db.execute(f'''SELECT {TOPIC_COLUMNS} FROM evolution_topics
                             WHERE scope=? AND project=? AND session=? AND retrospective=1''',
                         (key, project, session)).fetchone()
    if context is None:
        return
    retain(db, context, seq, evidence, event, result, payload)
    db.execute('''UPDATE evolution_topics SET cursor=max(cursor,?),checkpoint_at=?
                  WHERE id=? AND target=? AND branch=?''', (seq, now(), *context[:3]))


def learn(registry, target, topic, branch, *, full=False, limit=128):
    if type(limit) is not int or not 1 <= limit <= 256:
        raise ValueError('a bounded batch of 1 to 256 events is required')
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        context = checkpoint(db, target, topic, branch)
        if context is None:
            raise ValueError('choose an explicit topic branch bound to the active target version')
        current(db,target,context[4])
        if context[7] and full:
            return {'status': 'retrospective_already_completed', 'cursor': context[6]}
        if not context[7] and not full:
            raise ValueError('explicit initial retrospective is required for this topic branch')
        rows = db.execute('''SELECT e.seq,p.evidence,p.event,p.result,e.payload FROM plugin_checkpoints p
                             JOIN evidence e ON e.identity=p.evidence WHERE p.scope=? AND p.project=?
                             AND p.session=? AND e.seq>? ORDER BY e.seq LIMIT ?''',
                          (*context[4:6], context[3], context[6], limit + 1)).fetchall()
        more = len(rows) > limit
        cursor = context[6]
        retained = 0
        for seq, evidence, event, result, raw in rows[:limit]:
            retained += retain(db, context, seq, evidence, event, result, json.loads(raw))
            cursor = seq
        completed = not more or bool(context[7])
        if rows or not context[7] and completed:
            db.execute('''UPDATE evolution_topics SET cursor=?,retrospective=?,checkpoint_at=?
                          WHERE id=? AND target=? AND branch=?''', (cursor, int(completed), now(), *context[:3]))
        return {'status': 'more' if more else 'complete', 'processed': min(len(rows), limit), 'retained': retained,
                'cursor': cursor, 'coverage': 'authenticated_plugin_checkpoints_only', 'model_calls': 0}


def status(db, target, topic, branch):
    from .topic_history import status as history_status
    row = checkpoint(db, target, topic, branch)
    if not row:
        raise ValueError('unknown topic branch')
    experience = db.execute('''SELECT evidence,event,result,pending,lineage FROM evolution_experience
                               WHERE target=? AND topic=? AND branch=? ORDER BY seq DESC LIMIT 100''',
                            (target, topic, branch)).fetchall()
    return {'target': target, 'topic': topic, 'branch': branch, 'cursor': row[6], 'retrospective_complete': bool(row[7]),
            'last_learning_checkpoint': row[8], 'last_skill_evolution': row[9],
            'coverage': 'authenticated_plugin_checkpoints_only',
            'history':history_status(db,(target,topic,branch)),
            'experience': [{'evidence': key, 'event': event, 'result': result, 'pending': bool(pending),
                            'lineage': json.loads(raw)} for key, event, result, pending, raw in reversed(experience)]}


def consolidate(registry, target, *, source_target=None, lesson=None, applicability=None):
    with registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        key, project = current(db, target)
        if source_target is not None:
            if source_target == target or not all(identifier(part) for part in (source_target, lesson, applicability)):
                raise ValueError('cross-skill consolidation requires an explicit lesson and applicability evidence')
            source_key, source_project = current(db, source_target)
            row = db.execute('''SELECT l.revision,l.state,c.scope_level FROM lessons l
                                LEFT JOIN selective_constraints c ON c.lesson=l.id
                                WHERE l.id=? AND l.scope=?''', (lesson, source_key)).fetchone()
            if (not row or row[1] != 'approved' or row[2] not in ('CROSS_PACKAGE', 'GLOBAL_OWNER_POLICY')
                    or source_project != project and row[2] != 'GLOBAL_OWNER_POLICY'):
                raise ValueError('lesson has no compatible cross-skill authority')
            groups = [{'source_target': source_target, 'lesson': lesson, 'revision': row[0],
                       'applicability_evidence': applicability, 'status': 'applicability_review_required'}]
        else:
            rows = db.execute('''SELECT DISTINCT l.topic,l.id,l.revision,l.basis,l.proposal,x.topic,x.branch
                                  FROM evolution_experience x JOIN lesson_sources s ON s.evidence=x.evidence
                                  JOIN lessons l ON l.id=s.lesson
                                  WHERE x.target=? AND l.scope=? AND l.state IN ('validated','approved')
                                  AND (l.kind NOT IN ('owner_policy','owner_preference') OR l.state='approved')
                                  ORDER BY l.topic,l.id,x.topic,x.branch LIMIT 501''', (target, key)).fetchall()
            if len(rows) > 500:
                raise ValueError('consolidation requires a narrower selected target')
            by_topic = {}
            for subject, lesson_id, revision, basis, proposal, topic, branch in rows:
                group = by_topic.setdefault((subject, basis), {})
                method = group.setdefault(proposal, {'lessons': {}, 'topics': set()})
                method['lessons'][lesson_id] = revision
                method['topics'].add((topic, branch))
            groups = []
            for (subject, basis), methods in by_topic.items():
                topics = {t for method in methods.values() for t in method['topics']}
                if len(topics) >= 2:
                    groups.append({'subject': subject, 'basis': basis, 'topics': sorted(topics),
                                   'lessons': {i: r for m in methods.values() for i, r in m['lessons'].items()},
                                   'status': 'compatible' if len(methods) == 1 else 'conflict_pending'})
        for group in groups:
            group['id'] = digest([target, key, group])
            db.execute('INSERT OR IGNORE INTO evolution_consolidations VALUES (?,?,?,?,?)',
                       (group['id'], target, key, encode(group), now()))
        return {'candidates': groups, 'model_calls': 0}


def daily_counts(db, start, end):
    experience = dict(db.execute('''SELECT x.result,count(*) FROM evidence e JOIN evolution_experience x
                                    ON x.evidence=e.identity WHERE e.at>=? AND e.at<? GROUP BY x.result''', (start,end)))
    evolutions = dict(db.execute('''SELECT action,count(*) FROM evolution_target_history WHERE at>=? AND at<?
                                    AND action IN ('improvement_proposed','candidate_validated','activated','rolled_back')
                                    GROUP BY action''',(start,end)))
    return {'retained_experience_outcomes':experience,'skill_evolution_events':evolutions}
