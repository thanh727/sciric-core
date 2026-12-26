"""Prepare blind audience material and record bounded revision decisions."""
from pathlib import Path
import shutil
import tempfile

from director import ROLES, read_json, required_text, safe_file, sha, write_new
from presenter import cue_label, cue_view, labels, read_validated_manifest
import rehearsal


def binding_narration(report, deck_hash):
    progressive = bool(report.get('final_progressive_sha256') and deck_hash == report['final_progressive_sha256'])
    if not progressive and deck_hash != report['final_deck_sha256']:
        raise ValueError('The spoken script is not bound to these slide renders.')
    narration = []
    messages = labels(report)
    for slide in report['slides']:
        groups = [[s for s in slide['segments'] if s['state'] == state]
                  for state in range(1, len(slide['delivery_slide_numbers']) + 1)] if progressive else [slide['segments']]
        for state, group in enumerate(groups, 1):
            narration.append({'slide': len(narration)+1, 'narration': '\n\n'.join(s['speech'] for s in group),
                              'delivery_state': f'{state}/{len(groups)}' if progressive else 'static',
                              'logical_slide':slide['slide'],
                              'cues': [cue_label(c, messages) for s in group for c in cue_view(s, slide['slide'], progressive)],
                              'planned_seconds': round(sum(s['speech_seconds'] + sum(
                                  c['seconds'] for c in cue_view(s, slide['slide'], progressive)) for s in group), 2)})
    return narration


def packet(workspace, render, script, out, presenter_manifest=None, *, playback=None,
           capabilities=None, transcript=None, targets=(), director_plan=None):
    """Copy only approved slide renders and the intended spoken script."""
    if len(set(targets))!=len(targets) or any(type(target) is not int or target<1 for target in targets):
        raise ValueError('Targeted review requires distinct logical slide numbers.')
    if (playback and not presenter_manifest) or (not playback and (transcript or targets)):
        raise ValueError('Rehearsal review requires a bound Presenter Script and rehearsal artifact.')
    profile = read_json(safe_file(workspace, script))
    required_text(profile, 'background', 'venue', 'role')
    if profile['role'] not in ROLES:
        raise ValueError('Choose a supported audience role.')
    duration = profile.get('duration_minutes')
    if type(duration) not in (int, float) or not 0 < duration <= 480:
        raise ValueError('Provide a valid duration.')
    render_dir = (workspace / render).resolve()
    if not render_dir.is_relative_to(workspace):
        raise ValueError('Render folder must stay inside the workspace.')
    manifest = read_json(safe_file(workspace, render_dir / 'render-manifest.json'))
    presenter_path = safe_file(workspace, presenter_manifest) if presenter_manifest else None
    bound = read_validated_manifest(read_json(presenter_path)) if presenter_path else None
    spoken = binding_narration(bound, manifest['deck_sha256']) if bound else profile['slides']
    context=None
    if director_plan:
        import briefing
        plan_file=safe_file(workspace,director_plan)
        plan=read_json(plan_file)
        approval=plan['briefing']
        if (not bound or bound['brief'].get('context_plan_sha256')!=sha(plan_file) or
                sha(safe_file(workspace,approval['path']))!=approval['sha256']):
            raise ValueError('Bind the context-aware review to the final Presenter Script and briefing.')
        adapted=briefing.verified(workspace,approval['path'])
        values=adapted['values']
        if profile['role'] not in plan['audience_roles']:
            raise ValueError('Select an approved reviewer role for this communication plan.')
        context={key:values[key] for key in ('purpose','audience','expertise','prior_knowledge','event','outcome',
                                             'venue','slide_language','spoken_language','branding')}
        context['criteria']=adapted['strategy']['review_criteria']+[
            'Assess readability within the approved layout and actual venue.',
            'Check scientific accuracy, material uncertainty, pace and observation time.',
        ]
    if bound and abs(duration - bound['budget_seconds'] / 60) > .001:
        raise ValueError('Audience duration must match the timed presenter plan.')
    images = manifest['slides']
    if not spoken or len(spoken) != len(images):
        raise ValueError('Each rendered page needs one narration entry.')
    target = (workspace / out).resolve()
    if not target.is_relative_to(workspace) or target.exists():
        raise ValueError('Use a new audience packet folder inside the workspace.')
    target.parent.mkdir(parents=True, exist_ok=True)
    if playback:
        playback=(workspace/playback).resolve()
        if not playback.is_relative_to(workspace):
            raise ValueError('Keep the rehearsal artifact within the workspace.')
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        stage = Path(scratch) / 'packet'
        stage.mkdir()
        pages = []
        experience = rehearsal.packet_evidence(workspace,stage,playback,render_dir/'render-manifest.json',
                                               presenter_path,capabilities,transcript,targets) if playback else {
            'modality':rehearsal.FALLBACK,'speech_source':'approved_script_only',
            'speech_limit':'No verified rehearsal audio or visual timing is included.'}
        physical = set()
        if playback:
            physical = {event['delivery_slide'] for event in read_json(stage/'delivery-events.json')['events']}
        for number, (state, image) in enumerate(zip(spoken, images), 1):
            required_text(state, 'narration')
            if state.get('slide') != number:
                raise ValueError('The spoken script must match rendered presentation order.')
            if playback and number not in physical:
                continue
            source = safe_file(render_dir, image['path'])
            if sha(source) != image['sha256']:
                raise ValueError('A rendered slide changed after export.')
            filename = f'slide-{number:03d}.png'
            shutil.copyfile(source, stage / filename)
            if sha(stage / filename) != image['sha256']:
                raise ValueError('A rendered slide changed during packet preparation.')
            pages.append({'slide': number, 'image': filename, 'narration': state['narration'],
                          'delivery_state': state.get('delivery_state', 'static'),
                          'logical_slide':state.get('logical_slide',number),'sha256':image['sha256'],
                          **({'cues': state['cues'], 'planned_seconds': state['planned_seconds']} if bound else {})})
        write_new(stage / 'audience.json', {'role': profile['role'], 'background': profile['background'],
                                          'reviewed_deck_sha256': manifest.get('deck_sha256'),
                                          'duration_minutes': duration, 'venue': profile['venue'], 'slides': pages,
                                          'experience':experience,
                                          **({'audience_context':context} if context else {}),
                                          **({'presenter_sha256': sha(safe_file(workspace, presenter_manifest))} if bound else {})})
        stage.rename(target)
    return {'packet': str(target), 'slides': len(pages), 'role': profile['role'],'modality':experience['modality']}


def review_evidence(workspace, entry, feedback, presenter_path):
    packet_path=safe_file(workspace,entry['packet'])
    packet=read_json(packet_path)
    experience=packet['experience']
    receipt=feedback['reviewed_rehearsal']
    folder=safe_file(workspace,entry['rehearsal']).parent
    manifest,timing=rehearsal.read_rehearsal(folder)
    play=sha(folder/'Rehearsal.json')
    if (safe_file(workspace,entry['rehearsal'])!=folder/'Rehearsal.json'
        or receipt['packet_sha256']!=sha(packet_path) or receipt['rehearsal_sha256']!=play
        or experience['rehearsal_sha256']!=play or packet['presenter_sha256']!=sha(presenter_path)
        or manifest['presenter_sha256']!=sha(presenter_path) or packet['reviewed_deck_sha256']!=manifest['deck_sha256']
        or experience['duration_seconds']!=timing['duration_seconds']):
        raise ValueError('Review must bind to the exact rehearsal, packet, script and measured timing.')
    if receipt['modality']!=experience['modality'] or receipt.get('reviewer_context')!=experience['capability']['context']:
        raise ValueError('Claimed reviewer modality or context does not match verified capabilities.')
    for key,value in experience['files'].items():
        if sha(safe_file(packet_path.parent,key))!=value:
            raise ValueError('A blind rehearsal packet artifact changed after review.')
    for slide in packet['slides']:
        if sha(safe_file(packet_path.parent,slide['image']))!=slide['sha256']:
            raise ValueError('A blind rehearsal slide changed after review.')
    observed=receipt.get('consumed',[])
    available=set(experience['files'])
    frames=[name for name in observed if name.startswith('frame-')]
    obligations={rehearsal.DIRECT:{'Narrated-Presentation.mp4'},rehearsal.AUDIO:{'Narration.m4a','delivery-events.json'},
                 rehearsal.TRANSCRIPT:{'observed-speech.json','delivery-events.json'},
                 rehearsal.FALLBACK:set()}[receipt['modality']]
    if experience.get('media_ranges'):
        obligations-= {'Narrated-Presentation.mp4','Narration.m4a'}
        obligations|= {part['file'] for part in experience['media_ranges']}
    if not set(observed)<=available or not obligations<=set(observed) or (
            receipt['modality'] in (rehearsal.AUDIO,rehearsal.TRANSCRIPT) and not frames):
        raise ValueError('The reviewer did not record consuming the materials necessary for the claimed modality.')
    return packet,timing


def validate_issue(item, timing):
    required_text(item,'component')
    if item['component'] not in rehearsal.COMPONENTS:
        raise ValueError('Record the component affected by the rehearsal finding.')
    state,segment=item.get('state'),item.get('segment')
    if not any(type(index) is int and index>0 for index in (state,segment)):
        raise ValueError('Record a delivery state or narration segment for a rehearsal finding.')
    lower,upper=item['start_seconds'],item['end_seconds']
    if type(lower) not in (int,float) or type(upper) not in (int,float) or not 0<=lower<upper<=timing['duration_seconds']:
        raise ValueError('Rehearsal finding timestamp lies outside the exact playback.')
    matches=[event for event in timing['events'] if event['slide']==item['slide']
             and (state is None or state==event['state']) and (segment is None or segment==event['segment'])]
    if not matches or lower<matches[0]['start_frame']/timing['fps']-.041 or upper>matches[-1]['end_frame']/timing['fps']+.041:
        raise ValueError('Rehearsal timestamp does not match the cited slide, state or segment.')


def revision(workspace, record):
    draft = safe_file(workspace, record['draft'])
    revised = safe_file(workspace, record['revised'])
    if draft == revised or sha(draft) != record['draft_sha256']:
        raise ValueError('Preserve the reviewed draft and use a separate revision file.')
    if type(record.get('cycle')) is not int or record['cycle'] not in (1, 2):
        raise ValueError('Record one full review and at most one additional cycle.')
    review_path = safe_file(workspace, record['feedback'])
    feedback = read_json(review_path)
    if feedback.get('mode') not in ('single_model_role_simulation', 'separate_model_context', 'human'):
        raise ValueError('Disclose how the audience reviewed the presentation.')
    if feedback.get('role') not in ROLES:
        raise ValueError('Bind audience feedback to a valid role.')
    reviewed_deck = feedback.get('reviewed_deck_sha256')
    if 'presenter' not in record and reviewed_deck != sha(draft):
        raise ValueError('Bind audience feedback to the reviewed draft.')
    timed=None
    if 'presenter' in record:
        pair = record['presenter']
        p1 = safe_file(workspace, pair['draft'])
        p2 = safe_file(workspace, pair['revised'])
        draft_script = read_validated_manifest(read_json(p1))
        revised_script = read_validated_manifest(read_json(p2))
        if (draft_script['final_deck_sha256'] != sha(draft) or revised_script['final_deck_sha256'] != sha(revised)
                or feedback.get('reviewed_presenter_sha256') != sha(p1)
                or reviewed_deck not in {sha(draft), draft_script.get('final_progressive_sha256', '')}
                or not reviewed_deck):
            raise ValueError('Audience review and revision must be bound to the exact presenter drafts.')
        if revised_script['timing_status'] != 'within_budget':
            raise ValueError('Revise the presenter script within the agreed duration before closing review.')
        if record.get('targeted_rereview', {}).get('resolved') and record['targeted_rereview'].get('revised_presenter_sha256') != sha(p2):
            raise ValueError('Bind targeted re-review to the revised presenter script.')
        if 'rehearsal' in record:
            timed=review_evidence(workspace,record['rehearsal']['draft'],feedback,p1)[1]
    if ('reviewed_rehearsal' in feedback or 'rehearsal' in record) and timed is None:
        raise ValueError('A rehearsal review requires both presenter versions and exact rehearsal artifacts.')
    required_text(feedback.get('reconstruction', {}), 'question', 'importance', 'findings', 'evidence', 'take_home')
    required_text(record, 'comparison')
    issues = {}
    for item in feedback.get('issues', []):
        required_text(item, 'id', 'issue', 'evidence', 'impact', 'recommendation')
        if item['id'] in issues or item.get('severity') not in ('critical', 'major', 'minor'):
            raise ValueError('Audience issue IDs must be unique, with a valid severity.')
        if type(item.get('slide')) is not int or item['slide'] < 1:
            raise ValueError('Each issue needs a slide number.')
        if timed is not None:
            validate_issue(item,timed)
        issues[item['id']] = item
    decisions = {}
    for decision in record['decisions']:
        required_text(decision, 'id', 'decision', 'reason')
        if (decision['id'] not in issues or decision['id'] in decisions
                or decision['decision'] not in ('accepted', 'rejected', 'open')):
            raise ValueError('Record exactly one disposition per audience issue.')
        decisions[decision['id']] = decision
    if decisions.keys() != issues.keys():
        raise ValueError('Record exactly one disposition per audience issue.')
    rereview = record.get('targeted_rereview', {})
    checked = set(rereview.get('resolved', []))
    if not checked <= {key for key, decision in decisions.items() if decision['decision'] == 'accepted'}:
        raise ValueError('Targeted re-review can resolve only accepted changes.')
    if checked and (rereview.get('revised_sha256') != sha(revised) or not rereview.get('evidence')):
        raise ValueError('Bind each targeted re-review to the revised file and its evidence.')
    if timed is not None and checked:
        packet,new_timing=review_evidence(workspace,record['rehearsal']['revised'],rereview,p2)
        targets=set(packet['experience']['targets'])
        coverage=targets or {item['slide'] for item in new_timing['events']}
        if not {issues[key]['slide'] for key in checked}<=coverage:
            raise ValueError('Targeted re-review did not cover the resolved findings.')
        if new_timing['timing_status']!='within_budget':
            raise ValueError('The measured revised rehearsal exceeds its presentation time budget.')
    unverified = [key for key, d in decisions.items() if d['decision'] == 'accepted' and key not in checked]
    blockers = [key for key, item in issues.items() if item['severity'] == 'critical' and key not in checked]
    return {**record, 'status': 'blocked' if blockers else 'rereview_pending' if unverified else 'review_complete',
            'blockers': blockers, 'unverified_changes': unverified,
            'revised_sha256': sha(revised), 'feedback_sha256': sha(review_path)}
