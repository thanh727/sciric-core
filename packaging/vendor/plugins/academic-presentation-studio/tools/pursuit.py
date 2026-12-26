"""Workspace checkpoints for the APS Director. The host owns scientific judgment and execution."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import briefing
from director import read_json, rehearsal_policy, required_text, safe_file, sha, write_new

TERMINAL = {'COMPLETED', 'PARTIALLY_COMPLETED', 'BLOCKED', 'CANCELLED'}
ESCALATIONS = {'missing_source', 'unsupported_conclusion', 'conflicting_requirements',
               'authorization', 'resource_limit', 'unavailable_artifact', 'acceptance'}
DELEGATED = ('slide allocation', 'layout and hierarchy', 'figure placement', 'evidence-supported wording',
             'numerical emphasis', 'animation and transitions', 'routine correction and verification')


def inside(workspace, path):
    resolved = (workspace / path).resolve()
    if not resolved.is_relative_to(workspace) or resolved == workspace:
        raise ValueError('Use a dedicated goal directory inside the authorized workspace.')
    return resolved


def bind(workspace, path):
    file = safe_file(workspace, path)
    return {'path': str(file.relative_to(workspace)), 'sha256': sha(file)}


def changed(workspace, bindings):
    for value in bindings:
        try:
            if bind(workspace, value['path']) == value:
                continue
        except ValueError:
            pass
        yield value['path']


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


@contextmanager
def locked(directory):
    with (directory / '.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Another APS process is updating this goal. Reload its checkpoint.') from error
        yield


def save(directory, state):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory, delete=False) as temp:
        try:
            json.dump(state, temp, ensure_ascii=False, indent=2, allow_nan=False)
            temp.write('\n')
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, directory / 'Goal.json')
        finally:
            Path(temp.name).unlink(missing_ok=True)


def workflow(mode, substantial, deliverables, external, practice, human_acceptance):
    stages = {}

    def add(name, dependencies, *checks):
        stages[name] = {'requires': list(dependencies), 'checks': list(checks), 'status': 'pending'}

    full = mode == 'create' or (mode in ('refine', 'update') and substantial)
    if full:
        gates = ('source_scope','evidence_integrity')
        if external.get('bss'):
            gates += ('authorized_bss_contribution',)
        add('evidence', (), *gates)
    else:
        add('inspect', (), 'source_scope')
    if full:
        add('plan', ('evidence',), 'requirements_and_scientific_structure')
    add('slides', ('plan' if full else 'inspect',), 'deck_integrity')
    last = ['slides']
    if full or 'presenter_script' in deliverables:
        add('script', ('slides',), 'script_fidelity')
        last.append('script')
    if external.get('seb'):
        if not full:
            raise ValueError('SEB scientific revision requires a substantive presentation task.')
        add('seb', ('script',), 'integration')
        last.append('seb')
    if full or {'video', 'audio', 'animation'} & deliverables.keys():
        add('delivery', tuple(last), 'delivery_states')
        last.append('delivery')
    if practice['status']=='planned':
        add('rehearsal', ('delivery',), 'rehearsal_and_timing')
        last.append('rehearsal')
    if {'video', 'audio'} & deliverables.keys():
        add('media', ('delivery',), 'narration_playback')
        last.append('media')
    # Projection review can proceed while an external or media stage awaits authorization.
    add('projection', ('slides',), 'rendered_visual_review')
    last.append('projection')
    add('review', tuple(last), 'final_requirements', 'final_playback' if full else 'scope_preservation')
    if human_acceptance:
        add('acceptance', ('review',), 'owner_acceptance')
    return stages


def brief_from(workspace, context_path, original, sources):
    context = read_json(safe_file(workspace, context_path))
    context['original_request'] = original['path']
    if sources and not any(item['field']=='source_scope' for item in context.get('observations', [])):
        context.setdefault('observations', []).append({'field':'source_scope',
            'value':'Use the local source files bound to this presentation assignment.',
            'source':'research','confidence':'inferred','path':sources[0]['path'],'locator':'Goal source scope'})
    return briefing.resolve(workspace, context)


def start(workspace, name, spec):
    required_text(spec, 'original_request', 'brief_context', 'objective')
    directory = inside(workspace, name)
    original = bind(workspace, spec['original_request'])
    if not isinstance(spec.get('sources'), list) or (not spec['sources'] and not spec.get('missing_sources')):
        raise ValueError('Name the authorized local sources or identify the missing essential source.')
    sources = [bind(workspace, path) for path in spec['sources']]
    brief = brief_from(workspace, spec['brief_context'], original, sources)
    bounds = spec.get('bounds', {})
    limit = bounds.get('correction_cycles', 2)
    if type(limit) is not int or not 0 <= limit <= 3:
        raise ValueError('Set a correction limit between 0 and 3.')
    external = spec.get('external', {})
    if set(external) - {'seb', 'bss', 'speech', 'literature'}:
        raise ValueError('Name actual external capabilities in the stated assignment scope.')
    expert = external.get('seb')
    if expert:
        required_text(expert, 'job', 'authorization')
        inside(workspace, expert['job'])
    deliverables = spec['deliverables']
    substantial = spec.get('substantial', brief['mode'] in ('create', 'refine'))
    human = spec.get('human_acceptance', False)
    if type(substantial) is not bool or type(human) is not bool:
        raise ValueError('Declare the actual production scope and acceptance requirements.')
    full = brief['mode']=='create' or (brief['mode'] in ('refine', 'update') and substantial)
    powerpoint_stages = ('delivery','rehearsal') if full else ('slides',)
    if deliverables.get('powerpoint') not in powerpoint_stages:
        raise ValueError('Bind the final PowerPoint to slide delivery or verified native rehearsal for substantive work.')
    if full and deliverables.get('presenter_script') != 'delivery':
        raise ValueError('Bind the final Presenter Script to delivery for substantive work.')
    if any(deliverables[item] != 'media' for item in ('video','audio') if item in deliverables):
        raise ValueError('Bind specifically requested audio or video to the media stage.')
    practice = rehearsal_policy({'mode':brief['mode'], 'scope':'complete' if full else 'minor',
                                 'rehearsal':spec.get('rehearsal', True)})
    stages = workflow(brief['mode'], substantial, deliverables, external, practice, human)
    art_direction = spec.get('require_art_direction', False)
    if type(art_direction) is not bool or (art_direction and not full):
        raise ValueError('Apply the two art-direction gates to complete scientific presentations.')
    if art_direction:
        stages['review']['checks'].append('scientific_and_creative_integrity')
    if any(stage not in stages for stage in deliverables.values()):
        raise ValueError('Bind each deliverable to a stage in the agreed mode.')
    directory.mkdir(mode=0o700, parents=True)
    args = bind(workspace, spec['brief_context'])
    write_new(directory / 'Brief-0.json', brief)
    state = {'schema': 1, 'revision': 0, 'created_at': now(), 'original': original, 'objective': spec['objective'],
             'mode': brief['mode'], 'brief': bind(workspace, directory / 'Brief-0.json'), 'brief_context': args,
             'sources': sources, 'missing_sources': spec.get('missing_sources', []),
             'external': external, 'bounds': {**bounds, 'correction_cycles': limit},
             'deliverables': deliverables, 'rehearsal': practice, 'stages': stages, 'history': [], 'decisions': [],
             'delegated': list(DELEGATED), 'corrections': 0, 'terminal': None,
             'edrp_journal': (directory / 'edrp-journal.json').relative_to(workspace).as_posix()}
    save(directory, state)
    return view(workspace, state)


def snapshot(workspace, state):
    originals = [state['original'], state['brief'], state['brief_context'], *state['sources']]
    stale = list(changed(workspace, originals))
    if not stale:
        warm = read_json(safe_file(workspace, state['brief']['path']))
        links = [item for item in warm['observations'] if item.get('sha256')]
        if warm.get('institution'):
            links.append(warm['institution'])
        stale.extend(changed(workspace, ({'path': item['path'], 'sha256': item['sha256']} for item in links)))
    stale_stages = {}
    for name, step in state['stages'].items():
        if step['status'] not in ('passed', 'failed'):
            continue
        refs = [*step.get('artifacts', {}).values(), *step.get('inputs', [])]
        refs.extend(item for gate in step.get('gates', {}).values() for item in gate['evidence'])
        if step.get('owner_response'):
            refs.append(step['owner_response'])
        mismatched = list(changed(workspace, refs))
        if mismatched:
            stale_stages[name] = sorted(set(mismatched))
    return sorted(set(stale)), stale_stages


def view(workspace, state):
    stages = state['stages']
    stale_sources, stale_stages = snapshot(workspace, state)
    stale = bool(stale_sources or stale_stages)
    brief = None if state['brief']['path'] in stale_sources else read_json(safe_file(workspace, state['brief']['path']))
    ready = bool(brief and brief['status'] == 'ready')
    running = next((name for name, step in stages.items() if step['status'] == 'running'), None)
    runnable = [name for name, step in stages.items() if step['status'] == 'pending'
                and all(stages[parent]['status'] == 'passed' for parent in step['requires'])]
    failed = [name for name, step in stages.items() if step['status'] == 'failed']
    holds = {name: step['hold'] for name, step in stages.items() if step['status'] == 'blocked'}
    complete = all(step['status'] == 'passed' for step in stages.values())
    if stale:
        action = 'restore_source' if stale_sources else 'invalidate_stale_stage'
    elif state['terminal']:
        action = 'closed'
    elif not ready:
        action = 'consolidate_brief'
    elif state['missing_sources']:
        action = 'resolve_source'
    elif running:
        action = 'finish_claimed_stage'
    elif failed and state['corrections'] < state['bounds']['correction_cycles']:
        action = 'correct'
    elif runnable:
        action = 'claim'
    elif complete:
        action = 'handoff'
    else:
        action = 'escalate_if_material'
    attention = []
    if not state['terminal'] and not running:
        if action=='consolidate_brief':
            attention.extend(f'brief:{item["field"]}' for item in brief['questions'])
            attention.extend(f'brief:{item}' for item in brief['unresolved'])
        elif action=='resolve_source':
            attention.extend(f'source:{item}' for item in state['missing_sources'])
        elif action=='restore_source':
            attention.extend(f'source-integrity:{path}' for path in stale_sources)
        elif action=='escalate_if_material':
            attention.extend(f'stage:{name}:{hold["kind"]}' for name,hold in holds.items())
    reported={key for event in state['history'] if event['action']=='interrupt' for key in event.get('issues',[])}
    return {**state, 'next_action': action, 'owner_attention':[issue for issue in attention if issue not in reported], 'runnable': runnable if ready and not stale and not running
            and not state['terminal'] and not state['missing_sources'] else [], 'running': running,
            'failed': failed, 'holds': holds, 'stale_sources': stale_sources, 'stale_stages': stale_stages,
            'brief_questions': brief['questions'] if brief else [], 'brief_unresolved': brief['unresolved'] if brief else [],
            'owner_interruptions': sum(event['action'] == 'interrupt' for event in state['history']),
            'handoff_valid': state['terminal'] == 'COMPLETED' and not stale}


def status(workspace, name):
    return view(workspace, read_json(safe_file(workspace, str(inside(workspace, name) / 'Goal.json'))))


def reset(state, roots):
    stages = state['stages']
    affected = set(roots)
    for name, step in stages.items():
        if affected.intersection(step['requires']):
            affected.add(name)
    for name in affected:
        step = stages[name]
        if step['status'] != 'pending':
            stages[name] = {'requires': step['requires'], 'checks': step['checks'], 'status': 'pending'}
    return [name for name in stages if name in affected]


def checkpoint(workspace, state, stage, step, event):
    gates = event['gates']
    if set(gates) != set(step['checks']):
        raise ValueError('Record each required stage gate and its evidence.')
    results = {}
    for key, item in gates.items():
        required_text(item, 'reason')
        if item['outcome'] not in ('pass', 'fail') or not item.get('evidence'):
            raise ValueError('A gate needs pass or fail and a local evidence artifact.')
        results[key] = {**item, 'evidence': [bind(workspace, path) for path in item['evidence']]}
    artifacts = {role: bind(workspace, path) for role, path in event.get('artifacts', {}).items()}
    passed = all(gate['outcome'] == 'pass' for gate in results.values())
    required = {role for role, producer in state['deliverables'].items() if producer == stage}
    if passed and not required <= artifacts.keys():
        raise ValueError('The stage did not deliver every agreed artifact.')
    if not artifacts and stage not in ('acceptance', 'review') and passed:
        raise ValueError('Bind the artifacts produced by the completed stage.')
    if stage=='slides' and passed:
        from pptx import Presentation
        deck = artifacts.get('deck') or artifacts.get('powerpoint')
        if not deck or not len(Presentation(workspace / deck['path']).slides):
            raise ValueError('Bind the editable slide deck produced by this stage.')
    if stage=='delivery' and passed and 'script' in state['stages']:
        import presenter
        manifest = artifacts.get('presenter_manifest')
        if not manifest:
            raise ValueError('Bind the final APS Presenter manifest before certifying delivery.')
        folder = (workspace / manifest['path']).parent
        if folder/'presenter.json' != workspace/manifest['path']:
            raise ValueError('Bind the original presenter.json from the final delivery.')
        validation = presenter.check_delivery(folder)
        details = read_json(folder/'presenter.json')
        upstream = state['stages']['slides']['artifacts']
        deck = upstream.get('deck') or upstream.get('powerpoint')
        if details['source_deck_sha256']!=deck['sha256'] or validation['timing_status']!='within_budget':
            raise ValueError('The Presenter delivery does not match the current slides or timing brief.')
        if 'presenter_script' in artifacts and artifacts['presenter_script']!=bind(workspace, folder/'Presenter-Script.md'):
            raise ValueError('Deliver the checked Presenter Script from the exact PowerPoint package.')
        if 'powerpoint' in artifacts and artifacts['powerpoint']['sha256'] not in (
                details['final_deck_sha256'],details.get('final_progressive_sha256')):
            raise ValueError('Deliver the checked PowerPoint from the exact Presenter package.')
        if 'seb' in state['stages']:
            reviewed = state['stages']['seb']['artifacts']['reviewed_script']
            approved = read_json(workspace / reviewed['path'])
            spoken = lambda rows: [[segment['speech'] for segment in slide['segments']] for slide in rows]
            if spoken(approved['slides']) != spoken(details['slides']):
                raise ValueError('Final delivery must carry the exact speech accepted in the bound SEB consultation.')
        results['delivery_states']['evidence'].extend(bind(workspace, folder/path) for path in (
            'presentation.pptx','Presenter-Script.md'))
    if stage=='projection' and passed:
        manifest = artifacts.get('render_manifest')
        if not manifest:
            raise ValueError('Record the render manifest used to inspect the deck.')
        render = read_json(workspace / manifest['path'])
        upstream = state['stages']['slides']['artifacts']
        deck = upstream.get('deck') or upstream.get('powerpoint')
        if render['deck_sha256'] != deck['sha256']:
            raise ValueError('Projection review is from a different slide artifact.')
        folder=(workspace/manifest['path']).parent
        visual=[bind(workspace, folder/item['path']) for item in render['slides']]
        if [item['sha256'] for item in visual]!=[item['sha256'] for item in render['slides']]:
            raise ValueError('A reviewed slide render changed after projection review.')
        results['rendered_visual_review']['evidence'].extend(visual)
    if stage=='rehearsal' and passed:
        from rehearsal import read_rehearsal
        rehearsal = artifacts.get('rehearsal_record')
        if not rehearsal:
            raise ValueError('Bind the completed internal Rehearsal.json and its measured timing.')
        folder = (workspace / rehearsal['path']).parent
        if workspace/rehearsal['path'] != folder/'Rehearsal.json':
            raise ValueError('Bind the original Rehearsal.json.')
        recorded, timing = read_rehearsal(folder)
        manifest = state['stages']['delivery']['artifacts']['presenter_manifest']
        delivery = read_json(workspace / manifest['path'])
        if (recorded['presenter_sha256'] != manifest['sha256'] or timing['timing_status'] != 'within_budget'
                or timing['budget_seconds'] != delivery['budget_seconds']):
            raise ValueError('Rehearsal timing is over budget or from a different Presenter delivery.')
        if 'powerpoint' in artifacts:
            authored = 'Animated-Delivery.pptx'
            if (authored not in recorded.get('visual_delivery', {}) or
                    artifacts['powerpoint'] != bind(workspace, folder/authored)):
                raise ValueError('Bind the verified native PowerPoint authored from this exact rehearsal.')
        paths = [folder/'playback'/name for name in recorded['files']]
        paths.extend(folder/name for name in recorded.get('visual_delivery',{}))
        results['rehearsal_and_timing']['evidence'].extend(bind(workspace,path) for path in paths)
    if stage == 'review' and passed and state.get('edrp_journal'):
        from edrp import require_gate
        deck_stage = state['deliverables']['powerpoint']
        exact_deck = state['stages'][deck_stage]['artifacts']['powerpoint']
        require_gate(workspace, state['edrp_journal'], 'review', exact_deck['sha256'],
                     require_findings=state['corrections'] > 0)
        for result in results.values():
            result['evidence'].append(bind(workspace, state['edrp_journal']))
    if stage == 'review' and passed and 'scientific_and_creative_integrity' in step['checks']:
        report = artifacts.get('integrity_report')
        deck_stage = state['deliverables']['powerpoint']
        exact = state['stages'][deck_stage]['artifacts']['powerpoint']
        if not report:
            raise ValueError('Bind the scientific and creative gate result to the final review.')
        proof = read_json(workspace / report['path'])
        if ((proof.get('status'), proof.get('scientific'), proof.get('creative')) != ('passed', 'pass', 'pass')
                or proof.get('deck_sha256') != exact['sha256'] or proof.get('findings') != []):
            raise ValueError('Scientific and creative review must both pass for the exact final PowerPoint.')
        results['scientific_and_creative_integrity']['evidence'].append(report)
    if stage=='media' and passed:
        import narration
        manifest = artifacts.get('narration_timing')
        if not manifest:
            raise ValueError('Bind the verified narration timing and media artifacts.')
        folder = (workspace / manifest['path']).parent
        if workspace/manifest['path'] != folder/'Narration-Timing.json':
            raise ValueError('Bind the original Narration-Timing.json.')
        narration.verify(folder)
        media = read_json(folder/'Narration-Timing.json')
        delivery = state['stages']['delivery']['artifacts'].get('presenter_manifest')
        if not delivery or media['inputs_sha256'].get('presenter.json')!=delivery['sha256'] or media['timing_status']!='within_budget':
            raise ValueError('The verified media must match the final Presenter delivery and timing budget.')
        if media.get('delivery_status')!='qualified_automated_review':
            manual = artifacts.get('media_review')
            if not manual:
                raise ValueError('A material speech review limitation requires a bound manual playback review.')
            checked = read_json(workspace/manual['path'])
            required_text(checked, 'reviewer','observations')
            expected = {name:media['files'][name] for name in ('Narration.m4a','Narrated-Presentation.mp4')
                        if name in media['files']}
            if checked.get('accepted_media_sha256')!=expected or checked.get('unresolved')!=[]:
                raise ValueError('Manual review must cover the exact audio and video and resolve material issues.')
        for role,filename in (('video','Narrated-Presentation.mp4'),('audio','Narration.m4a')):
            if role in artifacts and artifacts[role] != bind(workspace, folder/filename):
                raise ValueError('The requested media artifact is not the verified file.')
        results['narration_playback']['evidence'].extend(bind(workspace,folder/name) for name in media['files'])
    owner_response = None
    if stage == 'acceptance' and passed:
        owner_response = bind(workspace, event['owner_response'])
        expected = {role:artifact['sha256'] for role,artifact in current_deliverables(state).items()}
        if event.get('accepted_sha256')!=expected:
            raise ValueError('Bind human acceptance to the exact final deliverables.')
    if stage == 'seb' and passed:
        raise ValueError('External scientific consultation is unavailable in the Open Beta.')
    step.update(status='passed' if passed else 'failed', gates=results, artifacts=artifacts)
    if owner_response:
        step['owner_response'] = owner_response
    step.pop('lease', None)


def current_deliverables(state):
    return {role: state['stages'][stage]['artifacts'][role] for role, stage in state['deliverables'].items()
            if state['stages'][stage]['status']=='passed' and role in state['stages'][stage]['artifacts']}


def advance(workspace, name, event):
    directory = inside(workspace, name)
    with locked(directory):
        state = read_json(directory / 'Goal.json')
        if event.get('revision') != state['revision']:
            raise ValueError('The checkpoint advanced. Reload goal-status before changing it.')
        current = view(workspace, state)
        action = event['action']
        if state['terminal']:
            raise ValueError('This goal has a terminal outcome. Start a new assignment to change it.')
        if (current['stale_sources'] or current['stale_stages']) and action not in ('invalidate', 'finish', 'interrupt'):
            raise ValueError('Restore changed sources or invalidate stale stage artifacts before continuing.')
        stage = event.get('stage')
        step = state['stages'].get(stage)
        history = {'action': action, 'at': now()}
        if stage:
            history['stage'] = stage
        if action == 'claim':
            required_text(event, 'host')
            if stage not in current['runnable']:
                raise ValueError('Claim an eligible stage only. Check the brief, dependencies and any ongoing claim.')
            if stage == 'review' and state.get('edrp_journal') and state['corrections']:
                from edrp import checked_file, from_file, require_progress
                journal = from_file(workspace, checked_file(workspace, state['edrp_journal']))
                active = [key for key, row in journal.findings.items()
                          if row['finding']['blocking'] and row['status'] != 'VERIFIED_CLOSED']
                exact = state['stages'][state['deliverables']['powerpoint']]['artifacts']['powerpoint']
                if active:
                    require_progress(workspace, state['edrp_journal'], active, after_sha=exact['sha256'])
                elif not journal.findings:
                    raise ValueError('A correction requires registered findings before re-review.')
            step.update(status='running', lease={'token': uuid4().hex, 'host': event['host'], 'at': now()},
                        inputs=[item for parent in step['requires'] for item in state['stages'][parent]['artifacts'].values()])
        elif action in ('checkpoint', 'recover', 'block'):
            if not step or step['status'] != 'running' or event.get('lease') != step['lease']['token']:
                raise ValueError('Use the current stage claim. Concurrent or stale stage writers cannot commit.')
            if action == 'checkpoint':
                checkpoint(workspace, state, stage, step, event)
                history.update(status=step['status'], gates=step['gates'], artifacts=step['artifacts'])
            else:
                required_text(event, 'reason')
                history['reason'] = event['reason']
                if action == 'recover':
                    if event.get('prior_worker_stopped') is not True:
                        raise ValueError('Confirm the interrupted worker has stopped before recovering its claim.')
                    step.update(status='pending')
                else:
                    if event.get('kind') not in ESCALATIONS:
                        raise ValueError('Use a material blocker and record the permitted alternatives considered.')
                    required_text(event, 'alternatives')
                    step.update(status='blocked', hold={k:event[k] for k in ('kind','reason','alternatives')})
                step.pop('lease', None)
        elif action == 'unblock':
            required_text(event, 'reason')
            if not step or step['status'] != 'blocked':
                raise ValueError('Resume a recorded blocker only after its condition changes.')
            history['resolution'] = event['reason']
            if event.get('evidence'):
                history['evidence'] = bind(workspace, event['evidence'])
            step.update(status='pending')
            del step['hold']
        elif action in ('correct', 'invalidate'):
            required_text(event, 'reason')
            if current['running'] or current['stale_sources']:
                raise ValueError('Resolve active work or changed source scope before resetting results.')
            if action == 'correct':
                if not current['failed'] or state['corrections'] >= state['bounds']['correction_cycles']:
                    raise ValueError('There is no failed quality gate with a remaining correction cycle.')
                if stage not in state['stages'] or not resettable_ancestor(state, stage, current['failed']):
                    raise ValueError('Correct an affected stage in the failed gate dependency chain.')
                if state.get('edrp_journal'):
                    from edrp import checked_file, from_file
                    journal = from_file(workspace, checked_file(workspace, state['edrp_journal']))
                    assigned = [row for row in journal.findings.values() if row['status'] == 'ASSIGNED'
                                and row['finding']['gate'] in current['failed']]
                    if not assigned:
                        raise ValueError('Assign the current failure to a specialist before correcting.')
                state['corrections'] += 1
                roots = {stage, *current['failed']}
            else:
                roots = set(current['stale_stages'])
                if not roots:
                    raise ValueError('Invalidate only recorded stale checkpoints.')
            history['invalidated'] = reset(state, roots)
            history['reason'] = event['reason']
        elif action == 'brief':
            if current['next_action'] not in ('consolidate_brief', 'resolve_source'):
                raise ValueError('Routine production does not reopen the agreed brief.')
            if current['next_action'] == 'consolidate_brief':
                candidate = brief_from(workspace, event['context'], state['original'], state['sources'])
                existing = read_json(safe_file(workspace, state['brief']['path']))
                if candidate['mode'] != state['mode']:
                    raise ValueError('Keep the agreed task mode when resolving the briefing.')
                if not set(existing.get('required_fields',[])) <= set(candidate['required_fields']):
                    raise ValueError('Resolve the material requirements already recorded in the brief.')
                explicit = dict(existing['provenance']['explicit'])
                for conflict in existing['conflicts']:
                    if conflict['confidence']=='explicit':
                        explicit.pop(conflict['field'], None)
                if any(candidate['values'].get(field) != value for field, value in explicit.items()):
                    raise ValueError('Resolving an open briefing item cannot change unrelated confirmed requirements.')
                path = directory / f"Brief-{state['revision'] + 1}.json"
                write_new(path, candidate)
                state['brief'] = bind(workspace, path)
                state['brief_context'] = bind(workspace, event['context'])
            if 'resolved_sources' in event:
                if not state['missing_sources'] or not event['resolved_sources']:
                    raise ValueError('Bind files only to resolve an already recorded source gap.')
                resolutions = event['resolved_sources']
                if not isinstance(resolutions, dict) or not set(resolutions) <= set(state['missing_sources']):
                    raise ValueError('Identify which recorded source gaps have been resolved.')
                state['sources'].extend(bind(workspace, path) for path in resolutions.values())
                state['missing_sources'] = [item for item in state['missing_sources'] if item not in resolutions]
        elif action == 'interrupt':
            required_text(event, 'reason')
            if not current['owner_attention']:
                raise ValueError('Continue eligible work or use the existing request for the unresolved Owner decision.')
            history['reason'] = event['reason']
            history['issues'] = current['owner_attention']
        elif action == 'decide':
            required_text(event,'reason','decision')
            category = event['category']
            if category not in ('OWNER_CONTROLLED','APS_DELEGATED','MATERIAL_ESCALATION_REQUIRED'):
                raise ValueError('Classify the decision according to the presentation scope.')
            entry = {k:event[k] for k in ('category','decision','reason')}
            if category == 'OWNER_CONTROLLED' or event.get('evidence'):
                entry['evidence'] = bind(workspace, event['evidence'])
            state['decisions'].append(entry)
            history['decision'] = entry
        elif action == 'native':
            required_text(event, 'thread_id', 'objective')
            if state.get('native'):
                raise ValueError('Keep the existing supported native goal binding on continuation.')
            state['native'] = {'thread_id':event['thread_id'],'objective':event['objective']}
        elif action == 'finish':
            finish(state, current, event)
        else:
            raise ValueError('Unknown APS goal action.')
        state['revision'] += 1
        state['history'].append(history)
        save(directory, state)
        return view(workspace, state)


def resettable_ancestor(state, stage, failed):
    affected = {stage}
    for name, step in state['stages'].items():
        if affected.intersection(step['requires']):
            affected.add(name)
    return bool(affected.intersection(failed))


def finish(state, current, event):
    outcome = event['outcome']
    required_text(event, 'reason')
    limitations = event.get('limitations', [])
    if current['running'] or outcome not in TERMINAL:
        raise ValueError('Finish only with an explicit terminal outcome and no running stage.')
    if outcome == 'COMPLETED' and current['next_action'] != 'handoff':
        raise ValueError('A presentation requires all applicable, current quality gates and deliverables.')
    if outcome == 'CANCELLED' and event.get('owner_cancelled') is not True:
        raise ValueError('Cancellation belongs to the Owner.')
    available = current_deliverables(state)
    if outcome in ('BLOCKED','PARTIALLY_COMPLETED'):
        if current['runnable'] or current['next_action']=='correct':
            raise ValueError('Continue ready work and bounded correction before a partial or blocked handoff.')
        material = (current['holds'] or current['stale_sources'] or current['stale_stages'] or
                    state['missing_sources'] or (current['failed'] and current['next_action']=='escalate_if_material'))
        if not material or (outcome == 'PARTIALLY_COMPLETED' and not available):
            raise ValueError('Record a genuine blocker or unresolved quality gate, and any usable partial artifacts.')
        for stage in current['stale_stages']:
            for name, producer in state['deliverables'].items():
                if resettable_ancestor(state, stage, [producer]):
                    available.pop(name, None)
        if current['stale_sources']:
            available = {}
        if outcome == 'PARTIALLY_COMPLETED' and not available:
            raise ValueError('No current deliverable is available for partial handoff.')
    state['terminal'] = outcome
    state['handoff'] = {'outcome':outcome, 'objective':state['objective'], 'reason':event['reason'],
                        'deliverables':available, 'decisions':state['decisions'], 'limitations':limitations,
                        'open_stages':[name for name, stage in state['stages'].items() if stage['status']!='passed'],
                        'owner_acceptance':state['stages'].get('acceptance',{}).get('status','not_requested'),
                        'at':now()}
