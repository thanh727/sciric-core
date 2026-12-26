"""Advance one admitted evolution opportunity on an existing collector tick."""

import json
import sqlite3
import subprocess

from . import evolution, service, targets, topics
from .store import SHA, digest, encode, identifier, now, scope_key


DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_policies (
        target TEXT PRIMARY KEY, scope TEXT NOT NULL, policy TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evolution_runs (
        id TEXT PRIMARY KEY, target TEXT NOT NULL, lesson TEXT NOT NULL, revision INTEGER NOT NULL,
        policy TEXT NOT NULL, stage TEXT NOT NULL, receipt TEXT NOT NULL, updated TEXT NOT NULL)""",
)


def configure(registry, target, policy):
    fields = {'schema','lesson','revision','benefit','execution','edits','release'}
    if (not isinstance(policy,dict) or set(policy) != fields or policy['schema'] != 'cee.evolution.policy.v1'
            or not isinstance(policy['lesson'],str) or not SHA.fullmatch(policy['lesson'])
            or type(policy['revision']) is not int or policy['revision'] < 1 or not identifier(policy['benefit'])
            or policy['execution'] not in ('deterministic','cro') or not isinstance(policy['edits'],list)
            or (policy['execution'] == 'deterministic' and not 1 <= len(policy['edits']) <= 8)
            or (policy['execution'] == 'cro' and policy['edits'])):
        raise ValueError('select an exact lesson revision and a bounded authorized evolution method')
    release = policy['release']
    if release not in ('candidate','owner_workflow'):
        from .native_release import validate_policy
        validate_policy(release)
    with service.lock(registry,'target-policy.lock'),registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        spec = evolution.target(db,target)
        key = scope_key(spec['scope'])
        if release not in ('candidate','owner_workflow') and spec['scope']['package'] != release['package']:
            raise ValueError('native promotion authority belongs to another package')
        row = db.execute('SELECT scope,revision FROM lessons WHERE id=?',(policy['lesson'],)).fetchone()
        if row != (key,policy['revision']):
            raise ValueError('the selected lesson revision is outside the target')
        db.execute('INSERT OR REPLACE INTO evolution_policies VALUES (?,?,?)',(target,key,encode(policy)))
        targets.history_event(db,target,'evolution_policy_updated',{'lesson':policy['lesson'],'policy':digest(policy)})
    return {'target':target,'policy':digest(policy)}


def status(db, target):
    return [{'id':row[0],'lesson':row[1],'revision':row[2],'stage':row[3],
             'receipt':json.loads(row[4]),'updated':row[5]}
            for row in db.execute('''SELECT id,lesson,revision,stage,receipt,updated FROM evolution_runs
                                     WHERE target=? ORDER BY updated DESC LIMIT 40''',(target,))]


def step(registry):
    """The hook never builds patches. A bounded scheduler pass reuses the durable lesson queue."""
    try:
        with service.lock(registry,'evolution-orchestration.lock'):
            return advance(registry)
    except BlockingIOError:
        return {'stage':'busy'}


def finish(registry, run, stage, receipt):
    with registry.connection() as db:
        db.execute('UPDATE evolution_runs SET stage=?,receipt=?,updated=? WHERE id=?',
                   (stage,encode(receipt),now(),run))
    return {'run':run,'stage':stage,**receipt}


def advance(registry):
    with registry.connection() as db:
        row = db.execute('''SELECT t.id,p.policy,e.lesson,e.revision,e.evidence,t.scope
            FROM evolution_policies p JOIN evolution_targets t ON t.id=p.target AND t.scope=p.scope
            JOIN evolution_opportunities e ON e.target=t.id AND e.lesson=json_extract(p.policy,'$.lesson')
                AND e.revision=json_extract(p.policy,'$.revision')
            JOIN lessons l ON l.id=e.lesson AND l.revision=e.revision AND l.scope=t.scope
            LEFT JOIN evolution_runs r ON r.target=t.id AND r.lesson=e.lesson AND r.revision=e.revision AND r.policy=p.policy
            WHERE t.mode='evolve' AND t.paused=0 AND t.removed=0 AND l.state IN ('approved','validated')
            AND (r.stage IS NULL OR r.stage='planned' OR
                 (r.stage='awaiting_trusted_host' AND EXISTS(SELECT 1 FROM evolution_plans plan
                  WHERE plan.target=t.id AND plan.scope=t.scope AND json_extract(plan.descriptor,'$.lesson')=e.lesson
                  AND json_extract(plan.descriptor,'$.revision')=e.revision
                  AND json_extract(plan.descriptor,'$.host_evidence') IS NOT NULL
                  AND json_extract(plan.descriptor,'$.proposal')=json_extract(r.receipt,'$.proposal'))))
            ORDER BY e.rowid LIMIT 1''').fetchone()
        if not row:
            return {'stage':'idle'}
        name,raw,lesson,revision,evidence,key = row
        policy = json.loads(raw)
        identity = digest([name,key,lesson,revision,policy])
        db.execute('INSERT OR IGNORE INTO evolution_runs VALUES (?,?,?,?,?,?,?,?)',
                   (identity,name,lesson,revision,raw,'planned','{}',now()))
    receipt = {'verification_evidence':evidence,'model_calls':0}
    try:
        receipt['consolidation_candidates'] = len(topics.consolidate(registry,name)['candidates'])
        proposal = evolution.propose(registry,name,lesson)['id']
        receipt['proposal'] = proposal
        if policy['execution'] == 'cro':
            with registry.connection() as db:
                plan = db.execute('''SELECT id FROM evolution_plans WHERE target=? AND scope=?
                                     AND json_extract(descriptor,'$.proposal')=? AND
                                     json_extract(descriptor,'$.host_evidence') IS NOT NULL ORDER BY id LIMIT 1''',
                                  (name,key,proposal)).fetchone()
            if plan is None:
                return finish(registry,identity,'awaiting_trusted_host',receipt)
            candidate = plan[0]
        else:
            candidate = evolution.plan(registry,name,proposal,policy['edits'])['candidate']
        receipt['candidate'] = candidate
        built = evolution.build(registry,candidate)
        if built['status'] != 'validated':
            return finish(registry,identity,built['status'],receipt)
        stage = 'candidate_validated' if policy['release'] == 'candidate' else (
            'awaiting_repository_policy' if policy['release'] == 'owner_workflow'
            or built.get('release_strategy') == 'owner_workflow' else 'awaiting_release_window')
        return finish(registry,identity,stage,receipt | {'manifest':built['manifest']})
    except BlockingIOError:
        return {'stage':'busy'}
    except (ValueError,OSError,KeyError,TypeError,sqlite3.Error,subprocess.SubprocessError) as error:
        return finish(registry,identity,'blocked',receipt | {'reason':type(error).__name__})
