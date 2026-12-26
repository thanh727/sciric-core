"""Presentation Director's internal rehearsal and blind review evidence."""

from pathlib import Path
from zipfile import ZipFile
import shutil
import tempfile

from director import rehearsal_policy, safe_file, sha, read_json, required_text, write_new
import narrated_media as media
import narration
import presenter
from rehearsal_cache import SegmentCache

DIRECT = 'DIRECT_AUDIOVISUAL_REVIEW'
AUDIO = 'TIMED_FRAME_AND_AUDIO_REVIEW'
TRANSCRIPT = 'TIMED_FRAME_AND_TRANSCRIPT_REVIEW'
FALLBACK = 'STATIC_FALLBACK_REVIEW'
COMPONENTS = {'slide_content','slide_design','presenter_script','highlight','animation','pointer',
              'speaking_pace','pause','structure','transition'}
MEDIA = ('Narration-Timing.json','Narrated-Presentation.mp4','Narration.m4a','Captions.srt')
SPEECH_RECEIPTS = ('Synthesis-Script.json','Speech-QA.json')
VISUAL_RECEIPTS = ('Visual-Delivery-Plan.json','Visual-Review.json')


def run(workspace, plan_path, delivery_path, specification, render_path, out, *, approve_review_download=False,
        approve_speech_download=False):
    plan_path = safe_file(workspace,plan_path)
    plan = read_json(plan_path)
    required_text(plan,'status')
    policy = plan['rehearsal']
    expected = rehearsal_policy({'mode':policy['mode'],'scope':policy['scope'],
                                 'rehearsal':policy['reason']!='user_disabled'})
    if expected!=policy:
        raise ValueError('Generate a consistent rehearsal policy with Presentation Director.')
    if policy['status']=='skipped':
        return policy
    if plan['status']!='ready_for_draft' or not plan.get('evidence_ledger'):
        raise ValueError('Finish the Director evidence plan and QA before rehearsal.')
    delivery=(workspace/delivery_path).resolve()
    if not delivery.is_relative_to(workspace):
        raise ValueError('The presenter delivery must be within this workspace.')
    manifest = safe_file(delivery,'presenter.json')
    script = presenter.read_validated_manifest(read_json(manifest))
    if script['brief'].get('mode','create') != ('create' if policy['mode']=='create' else 'refine'):
        raise ValueError('This Presenter Script does not match the Director rehearsal purpose.')
    if 'briefing' in plan and script['brief'].get('context_plan_sha256')!=sha(plan_path):
        raise ValueError('Bind the rehearsal to the context-aware Director plan.')
    spec = safe_file(workspace,specification)
    render = safe_file(workspace,Path(render_path)/'render-manifest.json').parent
    config = read_json(spec)
    from narration import resolve_voice
    if config.get('voice',{}).get('provider','aps-sse') not in ('macos-say','recorded','aps-sse'):
        raise ValueError('Internal rehearsal is limited to a local voice or authorized local recordings.')
    voice=resolve_voice(config,script['brief'])
    target=(workspace/out).resolve()
    if not target.is_relative_to(workspace) or target.exists():
        raise ValueError('Use a new rehearsal directory inside the workspace.')
    target.parent.mkdir(parents=True,exist_ok=True)
    cache_root = workspace/'.aps/rehearsal-cache'
    if not cache_root.resolve().is_relative_to(workspace):
        raise ValueError('Keep the rehearsal cache inside the authorized workspace.')
    before={'presenter_sha256':sha(manifest),'execution_sha256':sha(spec),'render_sha256':sha(render/'render-manifest.json'),
            'plan_sha256':sha(plan_path)}
    with tempfile.TemporaryDirectory(prefix='.aps-rehearsal-',dir=target.parent) as scratch:
        bundle=Path(scratch)/'bundle'
        playback=bundle/'playback'
        production=narration.export(delivery,spec,playback,render,cache=SegmentCache(cache_root),
                                    approve_review_download=approve_review_download,
                                    approve_speech_download=approve_speech_download)
        if before!={'presenter_sha256':sha(manifest),'execution_sha256':sha(spec),'render_sha256':sha(render/'render-manifest.json'),
                    'plan_sha256':sha(plan_path)}:
            raise ValueError('A rehearsal input changed during execution.')
        deck_hash = script.get('final_progressive_sha256') or script['final_deck_sha256']
        artifacts=MEDIA+SPEECH_RECEIPTS if voice['provider']=='aps-sse' else MEDIA
        artifacts+=('Speech-Review.json',)
        if (playback/'Visual-Review.json').is_file():
            artifacts+=VISUAL_RECEIPTS
        visual_delivery={}
        if 'Visual-Delivery-Plan.json' in artifacts:
            from visual_delivery import author_native, write_cue_sheet
            visual=read_json(playback/'Visual-Delivery-Plan.json')
            if visual['events']:
                authored=author_native(delivery/'presentation.pptx',script,visual,bundle/'Animated-Delivery.pptx')
                write_new(bundle/'Native-Authoring.json',authored)
                write_cue_sheet(bundle/'Presenter-Delivery-Cues.md',visual,read_json(playback/'Narration-Timing.json'))
                names=('Animated-Delivery.pptx','Native-Authoring.json','Presenter-Delivery-Cues.md')
                visual_delivery={name:sha(bundle/name) for name in names}
        record={'purpose':'internal_rehearsal','visual_delivery':visual_delivery,**before,'deck_sha256':deck_hash,
                'files':{name:sha(playback/name) for name in artifacts}}
        write_new(bundle/'Rehearsal.json',record)
        bundle.rename(target)
    timing=read_json(target/'playback/Narration-Timing.json')
    return {'status':'rehearsed','directory':str(target),'policy':policy,
            'duration_seconds':timing['duration_seconds'],'reuse':timing['reuse'],
            'speech_quality_gate':production['speech_quality_gate'],'delivery_status':production['delivery_status']}


def read_rehearsal(folder):
    if not folder.is_dir():
        raise ValueError('A rehearsal directory is required.')
    record=read_json(safe_file(folder,'Rehearsal.json'))
    if record.get('purpose')!='internal_rehearsal':
        raise ValueError('This artifact is not a Director rehearsal.')
    for name,expected in record.get('visual_delivery',{}).items():
        if sha(safe_file(folder,name))!=expected:
            raise ValueError(f'Stale authored visual delivery: {name}.')
    for name in MEDIA:
        actual=sha(safe_file(folder,Path('playback')/name))
        if record['files'].get(name)!=actual:
            raise ValueError(f'Stale rehearsal artifact: {name}.')
    timing=read_json(folder/'playback/Narration-Timing.json')
    if timing.get('provider')=='aps-sse':
        for name in SPEECH_RECEIPTS:
            actual=sha(safe_file(folder,Path('playback')/name))
            if actual!=record['files'].get(name) or actual!=timing['files'].get(name):
                raise ValueError(f'Stale rehearsal speech receipt: {name}.')
    if 'Speech-Review.json' in timing['files']:
        name='Speech-Review.json'
        actual=sha(safe_file(folder,Path('playback')/name))
        if actual!=record['files'].get(name) or actual!=timing['files'][name]:
            raise ValueError('Stale rehearsal speech review.')
    if any(name in timing['files'] or name in record['files'] for name in VISUAL_RECEIPTS):
        for name in VISUAL_RECEIPTS:
            actual=sha(safe_file(folder,Path('playback')/name))
            if actual!=record['files'].get(name) or actual!=timing['files'].get(name):
                raise ValueError(f'Stale rehearsal visual receipt: {name}.')
    inputs=timing.get('inputs_sha256',{})
    deck_name='progressive-presentation.pptx' if 'progressive-presentation.pptx' in inputs else 'presentation.pptx'
    if (timing['mode']!='video' or timing['verification']!='automated_playback_passed'
            or inputs.get('presenter.json')!=record['presenter_sha256']
            or inputs.get(deck_name)!=record['deck_sha256']
            or any(timing['files'].get(name)!=record['files'][name] for name in MEDIA[1:])
            or record['execution_sha256'] not in inputs.values()):
        raise ValueError('Timing is not bound to this rehearsal deck, script and execution spec.')
    return record,timing


def capability(workspace, file):
    if not file:
        return {'context':'undeclared','verified':[],'limitations':['Reviewer media capabilities were not established.']}
    directory=safe_file(workspace,file)
    data=read_json(directory)
    required_text(data,'context')
    verified=[]
    limits=[]
    probes=data.get('probes',{})
    for name in ('video','audio','frames'):
        probe=probes.get(name, {})
        status=probe.get('status','unavailable')
        if status not in ('verified','unavailable'):
            raise ValueError('Declare a verified synthetic probe or unavailable capability.')
        if status=='verified':
            required_text(probe,'evidence','sha256','observed')
            if sha(safe_file(directory.parent,probe['evidence']))!=probe['sha256']:
                raise ValueError('Reviewer capability evidence hash mismatch.')
            verified.append(name)
        else:
            limits.append({name:probe.get('observed','No verified probe.')})
    return {'context':data['context'],'verified':verified,'limitations':limits,'receipt_sha256':sha(directory)}


def transcript(workspace, path, record, duration):
    if not path:
        return None
    path=safe_file(workspace,path)
    data=read_json(path)
    required_text(data,'method','audio_sha256')
    if data['audio_sha256']!=record['files']['Narration.m4a'] or data.get('source')!='independent_audio_transcription':
        raise ValueError('A transcript must independently observe this exact rehearsal audio.')
    last=0
    items=data['cues']
    if not items:
        raise ValueError('Provide observed transcript cues.')
    for item in items:
        required_text(item,'text')
        start=item['start_seconds']
        end=item['end_seconds']
        if (type(start) not in (float,int) or type(end) not in (float,int)
                or not 0<=start<end<=duration+.04 or start<last-.04):
            raise ValueError('Observed transcript cues fall outside playback order.')
        last=end
    return {'kind':'independently_transcribed_speech','method':data['method'],'sha256':sha(path),'cues':items}


def select_modality(caps, observed):
    verified=set(caps['verified'])
    if {'video','audio'}<=verified:
        return DIRECT
    if {'audio','frames'}<=verified:
        return AUDIO
    if 'frames' in verified and observed:
        return TRANSCRIPT
    return FALLBACK


def reuse_render(previous, deck, rendered, out):
    """Rebind render evidence only when every non-notes package member is byte-identical."""
    import academic_review
    paths=lambda ppt: {name for name in ppt.namelist() if not name.startswith('ppt/notesSlides/')}
    with ZipFile(previous) as before, ZipFile(deck) as after:
        members=paths(before)
        if members!=paths(after) or any(before.read(name)!=after.read(name) for name in members):
            raise ValueError('A visible PowerPoint package part changed. Render the revised deck.')
    rendered=Path(rendered).resolve()
    proof=read_json(rendered/'render-manifest.json')
    source_hash=sha(previous)
    academic_review.render_pages(rendered,source_hash,len(presenter.Presentation(deck).slides),read_json,sha)
    target=Path(out).resolve()
    if target.exists():
        raise ValueError('Use a new directory for rebound render evidence.')
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        stage=Path(scratch)/'render'
        stage.mkdir()
        names=['preview.pdf','text-bounds.xhtml',*[item['path'] for item in proof['slides']]]
        for name in names:
            shutil.copyfile(safe_file(rendered,name),stage/name)
        write_new(stage/'render-manifest.json',{**proof,'deck_sha256':sha(deck),
                                               'reused_from_deck_sha256':source_hash})
        academic_review.render_pages(stage,sha(deck),len(proof['slides']),read_json,sha)
        stage.rename(target)
    return {'status':'render_reused','slides':len(proof['slides']),'directory':str(target)}


def targeted_media(stage, playback, events, modality):
    intervals=[]
    for event in events:
        start,end=event['start_frame'],event['end_frame']
        if intervals and intervals[-1][1]==start:
            intervals[-1]=(intervals[-1][0],end)
        else:
            intervals.append((start,end))
    result=[]
    for index,(a,b) in enumerate(intervals,1):
        video=modality==DIRECT
        output=f'excerpt-{index:02}.'+('mp4' if video else 'm4a')
        source=playback/('Narrated-Presentation.mp4' if video else 'Narration.m4a')
        visual=['-map','0:v:0','-c:v','libx264','-preset','veryfast'] if video else []
        media.ffmpeg('-ss',f'{a/media.FPS:.3f}','-i',source,'-t',f'{(b-a)/media.FPS:.3f}',
                     '-map','0:a:0','-c:a','aac',*visual,stage/output)
        result.append({'file':output,'start_seconds':a/media.FPS,'end_seconds':b/media.FPS})
    return result


def packet_evidence(workspace, stage, folder, render_manifest, presenter_path,
                    capabilities_path, transcript_path, targets=()):
    record,timing=read_rehearsal(folder)
    if (record['deck_sha256']!=read_json(render_manifest)['deck_sha256'] or
            record['presenter_sha256']!=sha(presenter_path) or record['render_sha256']!=sha(render_manifest)):
        raise ValueError('The rehearsal is stale for these renders or Presenter Script.')
    caps=capability(workspace,capabilities_path)
    observed=transcript(workspace,transcript_path,record,timing['duration_seconds'])
    modality=select_modality(caps,observed)
    events=[]
    playback=folder/'playback'
    # Each event gets an exact frame from the encoded video, including appearance and clearing of overlays.
    for index,event in enumerate(timing['events'],1):
        if targets and event['slide'] not in targets:
            continue
        middle=(event['start_frame']+event['end_frame']-1)//2
        frame=f'frame-{index:03}.png'
        media.decode_frame(playback/'Narrated-Presentation.mp4',middle).resize((960,540)).save(stage/frame)
        events.append({**event,'frame':frame,'frame_seconds':middle/media.FPS,
                       'start_seconds':event['start_frame']/media.FPS,'end_seconds':event['end_frame']/media.FPS})
    if targets and set(targets)!={event['slide'] for event in events}:
        raise ValueError('Targeted review includes a missing logical slide.')
    attachments={}
    ranges=[]
    if not targets:
        names = ('Narrated-Presentation.mp4',) if modality==DIRECT else ('Narration.m4a',) if modality==AUDIO else ()
        for name in names:
            shutil.copyfile(playback/name,stage/name)
            attachments[name]=record['files'][name]
    elif modality in (DIRECT,AUDIO):
        ranges=targeted_media(stage,playback,events,modality)
        attachments.update({item['file']:sha(stage/item['file']) for item in ranges})
    if observed:
        if targets:
            def inside_targets(cue):
                covered={event['slide'] for event in timing['events'] if cue['start_seconds']<event['end_frame']/media.FPS
                         and cue['end_seconds']>event['start_frame']/media.FPS}
                return covered and covered <= set(targets)
            observed['cues']=[cue for cue in observed['cues'] if inside_targets(cue)]
        if observed['cues']:
            write_new(stage/'observed-speech.json',observed)
            attachments['observed-speech.json']=sha(stage/'observed-speech.json')
        else:
            observed=None
            modality=select_modality(caps,None)
    json_path=stage/'delivery-events.json'
    write_new(json_path,{'frames_per_second':media.FPS,'events':events,'caption_source':'approved_script',
                         'captions':[cue for cue in timing['captions'] if not targets or cue['slide'] in targets]})
    attachments[json_path.name]=sha(json_path)
    attachments.update({event['frame']:sha(stage/event['frame']) for event in events})
    heard = modality in (DIRECT,AUDIO)
    source = 'audible_narration' if heard else observed['kind'] if observed else 'approved_script_only'
    limit = 'Record which media you actually heard or viewed.' if heard else (
        'Transcription does not establish pronunciation, prosody or audio quality.' if observed else
        'Only approved script text is available.')
    return {'modality':modality,'capability':caps,'rehearsal_sha256':sha(folder/'Rehearsal.json'),
            'files':attachments,'duration_seconds':timing['duration_seconds'],'targets':list(targets),
            'speech_source':source,'media_ranges':ranges,'speech_limit':limit}
