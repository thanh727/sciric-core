"""Execute an approved APS Presenter Script. This module never authors speech."""

from contextlib import ExitStack
import hashlib
import json
import os
import re
import subprocess
import tempfile
import textwrap
import wave
from pathlib import Path

from PIL import Image
from pptx import Presentation

import academic_review
import narrated_media as media
import presenter

OUTPUT = ('Narration.m4a', 'Captions.srt', 'Narrated-Presentation.mp4')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def text_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def asset(root, record):
    path = (root / record['path']).resolve()
    if Path(record['path']).is_absolute() or not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Media inputs must resolve to local files under the execution specification directory.')
    if presenter.sha(path) != record['sha256']:
        raise ValueError(f'Media input fingerprint mismatch for {path.name}.')
    return path


def chunks(speech, limit=96):
    """Keep exact words and punctuation, preferring sentence/clause boundaries."""
    words = speech.split()
    group = []
    for word in words:
        if group and len(' '.join([*group,word])) > limit:
            yield ' '.join(group)
            group = []
        group.append(word)
        if word.endswith(('.', '!', '?', '。', '！', '？')) and len(' '.join(group)) >= 38:
            yield ' '.join(group)
            group = []
    if group:
        yield ' '.join(group)


def rectangle(value):
    if (not isinstance(value,list) or len(value)!=4 or any(type(n) not in (float,int) for n in value)):
        raise ValueError('An overlay needs four normalized coordinates.')
    x,y,w,h=value
    if not (0 <= x < x+w <= 1 and 0 <= y < y+h <= 1 and w >= .01 and h >= .01):
        raise ValueError('An overlay must fit on the slide and remain visible at video resolution.')
    return value


def shape_rectangle(deck, slide, target):
    matches = [s for s in slide.shapes if s.name == target or
               (s.name.startswith('APS:annotation:') and s.name.split(':')[4:5] == [target])]
    if len(matches) != 1:
        raise ValueError(f'Highlight target {target!r} needs a single top-level shape or an explicit overlay rectangle.')
    shape = matches[0]
    return rectangle([shape.left/deck.slide_width, shape.top/deck.slide_height,
                      shape.width/deck.slide_width, shape.height/deck.slide_height])


def overlays(entries, config_root):
    result=[]
    for row in entries:
        kind=row['kind']
        if kind not in ('pointer','highlight','annotation'):
            raise ValueError(f'Unsupported video overlay {kind!r}.')
        row={**row, 'rect':rectangle(row['rect'])}
        if kind == 'annotation':
            image=asset(config_root,row['image'])
            with Image.open(image) as picture:
                if picture.format != 'PNG' or not picture.convert('RGBA').getchannel('A').getbbox():
                    raise ValueError('Use a visible PNG for a timed annotation.')
            row['image']=str(image)
        result.append(row)
    return result


def resolve_voice(config, brief):
    voice=dict(config.get('voice',{}))
    requested=brief['language']
    if requested.split('-')[0].lower()=='vi' and voice.get('provider','aps-sse')=='aps-sse' and not voice.get('backend'):
        voice={'provider':'aps-sse','backend':'vieneu','name':'truc_ly','language':requested,
               'track_language':'vie',**voice}
    elif voice.get('backend')=='vieneu':
        voice={'provider':'aps-sse','name':'truc_ly','language':requested,'track_language':'vie',**voice}
    if not all(voice.get(k) for k in ('provider','language','track_language')):
        raise ValueError('Specify a voice execution profile for this narration language.')
    language=voice['language']
    if language.casefold()!=brief['language'].casefold():
        raise ValueError('Voice language differs from the approved script. Prepare a final script in that language first.')
    code=voice['track_language']
    if not re.fullmatch('[a-z]{3}',code):
        raise ValueError('Set a three-letter media track language code.')
    provider=voice['provider']
    if provider=='macos-say':
        name=voice['name']
        available=subprocess.check_output(['say','-v','?'],text=True,timeout=30)
        matches=re.findall(r'^'+re.escape(name)+r'\s+([a-z]+_[A-Z]+)\s+#', available, re.M)
        if not any(locale.replace('_','-').casefold().startswith(language.casefold())
                   and locale.split('_')[0] == language.split('-')[0].lower() for locale in matches):
            raise ValueError(f'Mac voice {name!r} is unavailable for {language}.')
        presenter.num(voice,'rate',20,600)
    elif provider=='aps-sse':
        import speech_engine
        speech_engine.validate(voice)
    elif provider!='recorded':
        raise ValueError('Use APS-SSE, macos-say, or an approved recording.')
    rules=voice.get('pronunciation',{})
    if not isinstance(rules,dict) or any(not k.strip() or not isinstance(v,str) or not v.strip() for k,v in rules.items()):
        raise ValueError('Pronunciation replacements must be nonempty literal strings.')
    if 'chunk_chars' in voice and (provider != 'recorded' or type(voice['chunk_chars']) is not int or
                                  not 60 <= voice['chunk_chars'] <= 160):
        raise ValueError('Use a 60 to 160 character chunk size with prepared recordings.')
    if provider=='recorded' and rules:
        raise ValueError('Pronunciation for recorded narration belongs in the approved recordings.')
    import speech_pace
    speech_pace.validate(voice)
    return voice


def capture_inputs(deck, pictures, config, root):
    native=config.get('native',{})
    if native and (not native.get('verified_by','').strip() or not native.get('engine','').strip()):
        raise ValueError('Name the reviewer and capture application for verified native footage.')
    start=native.get('initial',{})
    effects=native.get('clicks',{})
    transitions=native.get('transitions',{})
    animation_keys=set()
    for physical, slide in enumerate(deck.slides,1):
        tree=presenter.parse(slide.part.blob)
        clicks=presenter.native_clicks(slide)
        if presenter.nodes(tree,'.//a:videoFile | .//a:audioFile | .//p:video | .//p:audio'):
            raise ValueError(f'Slide {physical} contains embedded media. Supply a reviewed delivery version that represents its intended playback.')
        transition=presenter.nodes(tree,'./p:transition')
        motion=bool(transition and (len(transition[0]) or transition[0].get('advTm')))
        if motion and (str(physical) not in transitions or physical==1
                       or transition[0].get('advTm') is not None):
            raise ValueError(f'Slide {physical} requires verified native transition footage. Automatic slide advances require progressive delivery.')
        animation=bool(presenter.nodes(tree,'./p:timing/p:tnLst/*'))
        if animation and (not clicks or str(physical) not in start
                          or presenter.nodes(tree,'./p:timing//p:cTn[@nodeType="interactiveSeq"]')):
            raise ValueError(f'Slide {physical} has animation without verified initial and click states. Supply native captures or a verified APS progressive deck.')
        animation_keys.update(f'{physical}.{i}' for i in range(1,len(clicks)+1))
    if animation_keys != effects.keys():
        raise ValueError('Supply exactly one verified post-click state for each native click.')
    if any(not key.isdigit() or int(key) not in pictures for key in {*start,*transitions}):
        raise ValueError('Native capture refers to an absent delivery state.')
    for key, row in start.items():
        pictures[int(key)]=asset(root,row)
    return effects, transitions


def scientific_transition(root, motion, pictures, physical, segment, cue):
    """Bind conceptual movement to adjacent approved states and a spoken explanation."""
    from director import required_text

    required_text(motion,'purpose','speech_anchor','boundary','review_observation')
    if motion.get('kind')!='conceptual' or cue.get('scope')!='progressive_state':
        raise ValueError('Use a conceptual clip only between verified states of the same slide.')
    if motion['speech_anchor'] not in segment['speech']:
        raise ValueError('The scientific transition is not anchored to the upcoming approved speech.')
    for name in ('source','renderer'):
        asset(root,motion[name])
    if (physical<=1 or motion.get('before_sha256')!=presenter.sha(pictures[physical-1])
            or motion.get('after_sha256')!=presenter.sha(pictures[physical])):
        raise ValueError('The reviewed motion belongs to a different pair of rendered states.')
    clip=asset(root,motion['clip'])
    streams=media.probe(clip)['streams']
    if len(streams)!=1 or streams[0]['codec_type']!='video' or streams[0]['codec_name']!='h264':
        raise ValueError('Use a visually reviewed silent H.264 scientific clip.')
    stream=streams[0]
    count=int(stream.get('nb_frames') or 0)
    if (stream.get('avg_frame_rate')!=f'{media.FPS}/1' or count<3 or
            count>media.frame_count(cue['seconds']) or count>4*media.FPS or
            (stream['width'],stream['height'])!=media.SIZE):
        raise ValueError('Fit the motion to its Presenter cue, with the delivery canvas and frame rate.')
    for frame,page in ((0,physical-1),(count-1,physical)):
        if media.visual_difference(media.decode_frame(clip,frame),media.fitted(pictures[page]))>3.5:
            raise ValueError('The motion endpoints differ from the approved fallback states.')
    return clip


class Timeline:
    def __init__(self, scratch, stage, video, cache=None):
        self.scratch=scratch
        self.stage=stage
        self.video=video
        self.events=[]
        self.captions=[]
        self.frame=0
        self.clips=[]
        self.visual_checks=[]
        self.native_motion_clips=0
        self.cache=cache
        self.context={}
        self.visual_masks=[]
        self.visual_tones=[]
        self.visual_frames=[]
        self.visual_events=[]
        self.scientific_motion_checks=[]

    def add(self, wav, frames, kind, source=None, active=(), pcm=None, motion=None):
        if frames==0:
            return
        start=self.frame
        self.frame+=frames
        if self.video:
            name=f'clip-{len(self.clips):05}.mp4'
            still=self.scratch / f'frame-{len(self.clips):05}.png'
            masks=(*self.visual_masks,*self.visual_tones)
            media.paint(source,(*masks,*active),still)
            pointer_move=any('move_from' in item for item in active)
            motion_frames=0
            if motion:
                self.native_motion_clips+=1
                try:
                    clip_stream=next(s for s in media.probe(motion)['streams'] if s['codec_type']=='video')
                    motion_frames=media.frame_count(float(clip_stream['duration']))
                except (KeyError,StopIteration,ValueError) as error:
                    raise ValueError('Native action clip needs a decodable video stream with duration.') from error
                if not 1 <= motion_frames <= frames:
                    raise ValueError('Native action footage is longer than the approved cue hold or has no frames.')
            encode=lambda path: media.encode_visual(motion or still,frames,path,motion=bool(motion))
            if pointer_move:
                stem=Path(name).stem
                samples=media.pointer_frames(source,(*masks,*active),frames,self.scratch,stem)
                def encode_pointer(path):
                    media.encode_pointer(self.scratch,stem,path)
                if self.cache:
                    self.cache.materialize('video',{'animated_pointer':[presenter.sha(frame) for frame in samples]},
                                           self.scratch/name,encode_pointer)
                else:
                    encode_pointer(self.scratch/name)
                for i in sorted({0,len(samples)//2}):
                    self.visual_frames.append((start+i,samples[i]))
            elif self.cache:
                self.cache.materialize('video',{'frames':frames,'image':presenter.sha(motion or still),
                                       'motion':bool(motion)},self.scratch/name,encode)
            else:
                encode(self.scratch/name)
            self.clips.append(f"file '{name}'\nduration {frames/media.FPS:.6f}")
            self.visual_checks.append((start+frames-1,still,source,active))
        if pcm is None:
            media.silence(wav,frames)
        else:
            wav.writeframesraw(pcm)
        if active:
            actions=[{k:overlay[k] for k in ('kind','rect','plan_event','move_from') if k in overlay}
                     for overlay in active]
        else:
            actions=[]
        self.events.append({**self.context,'kind':kind,'start_frame':start,'end_frame':self.frame,
                            'overlays':actions,'native_motion':bool(motion)})

    def say(self, wav, text, samples, timing_overlays, picture, *, semantic=False):
        length=len(samples)//2
        frames=(length+media.SAMPLES_PER_FRAME-1)//media.SAMPLES_PER_FRAME
        if length<media.SAMPLE_RATE//20 or max(samples[::2], default=0)==0 and max(samples[1::2], default=0)==0:
            raise ValueError('Narration contains an empty or silent speech cue.')
        captions=textwrap.wrap(text,width=96,break_long_words=False,break_on_hyphens=False) if semantic else [text]
        if frames<len(captions):
            captions=[text]
        total_chars=sum(map(len,captions))
        used=0
        left=0
        for index,line in enumerate(captions):
            used+=len(line)
            right=min(frames-len(captions)+index+1,max(left+1,round(used*frames/total_chars)))
            self.captions.append({**self.context,'text':line,'start_frame':self.frame+left,
                                  'end_frame':self.frame+right,'audio_samples':round(length*(right-left)/frames),
                                  **({'alignment':'estimated_within_measured_unit' if len(captions)>1
                                     else 'measured_unit'} if semantic else {})})
            left=right
        audio=samples+bytes((frames*media.SAMPLES_PER_FRAME-length)*2)
        stops=sorted({0,frames,*[max(0,min(frames,edge)) for a,b,_ in timing_overlays for edge in (a,b)]})
        for a,b in zip(stops,stops[1:]):
            active=[overlay for left,right,overlay in timing_overlays if left<=a<right]
            stride=media.SAMPLES_PER_FRAME*2
            self.add(wav,b-a,'speech',picture,active,audio[a*stride:b*stride])

    def verify_visuals(self):
        video=self.stage / OUTPUT[2]
        checks=0
        for start,clip in self.scientific_motion_checks:
            stream=media.probe(clip)['streams'][0]
            count=int(stream['nb_frames'])
            for index in (0,count//2,count-1):
                observed=media.decode_frame(video,start+index)
                reference=media.decode_frame(clip,index)
                if media.visual_difference(observed,reference)>3.5:
                    raise ValueError(f'Scientific motion verification failed at video frame {start+index}.')
                checks+=1
        for frame,expected in self.visual_frames:
            if media.visual_difference(media.decode_frame(video,frame),media.fitted(expected))>3.5:
                raise ValueError(f'Motion verification failed at video frame {frame}.')
            checks+=1
        for frame, expected, source, active in self.visual_checks:
            observed=media.decode_frame(video,frame)
            desired=media.fitted(expected)
            if media.visual_difference(observed,desired)>3.5:
                raise ValueError(f'Visual verification failed at video frame {frame}.')
            if active:
                bare=media.fitted(source)
                with Image.open(source) as image:
                    dimensions=image.size
                for overlay in active:
                    x1,y1,x2,y2=media.fit_box(overlay['rect'],dimensions)
                    if overlay['kind']=='highlight':
                        center=(x1+x2)//2
                        if overlay.get('shape')=='ellipse':
                            patch=(max(x1,center-18),y1,min(x2,center+18),min(y2,y1+8))
                        else:
                            patch=(x1,y1,x2,min(y1+5,y2))
                    else:
                        patch=(x1,y1,x2,y2)
                    before=bare.crop(patch)
                    after=desired.crop(patch)
                    if (media.visual_difference(after,before)<.03 or
                        media.visual_difference(observed.crop(patch),after)>=media.visual_difference(observed.crop(patch),before)):
                        raise ValueError(f'Overlay did not visibly render at video frame {frame}.')
            checks+=1
        return checks


def spoken_text(text, pronunciation):
    if not pronunciation:
        return text
    alternatives = '|'.join(re.escape(word) for word in sorted(pronunciation, key=len, reverse=True))
    return re.sub(r'(?<!\w)(?:' + alternatives + r')(?!\w)',
                  lambda match: pronunciation[match[0]], text)


def speak(text, key, voice, root, scratch, cache=None):
    if voice['provider']=='recorded':
        recording=voice.get('clips',{}).get(key,{})
        if recording.get('text_sha256')!=text_hash(text):
            raise ValueError(f'Supply an approved audio clip for the exact caption text at {key}.')
        input_audio=asset(root,recording)
    else:
        spoken = spoken_text(text, voice.get('pronunciation', {}))
        script=scratch/'spoken.txt'
        script.write_text(spoken,encoding='utf-8')
        input_audio=scratch/'spoken.aiff'
        input_audio.unlink(missing_ok=True)
    def decode(path):
        if voice['provider']=='macos-say':
            subprocess.run(['say','-v',voice['name'],'-r',str(int(voice['rate'])),'-f',str(script),'-o',str(input_audio)],
                           check=True,timeout=120)
        path.write_bytes(media.pcm(input_audio,scratch)[0])
    raw=scratch/'clip.pcm'
    if cache:
        if voice['provider']=='recorded':
            fields={'recording':presenter.sha(input_audio),'script_text':text_hash(text)}
        else:
            fields={'spoken':spoken,'voice':voice['name'],'rate':int(voice['rate']),
                    'language':voice['language'],'voice_revision':voice.get('cache_revision')}
        cache.materialize('audio',fields,raw,decode)
    else:
        decode(raw)
    return raw.read_bytes()


def prepare_video(config, root, deck_path, render_dir):
    deck=Presentation(deck_path)
    academic_review.render_pages(render_dir, presenter.sha(deck_path),len(deck.slides),read,presenter.sha)
    render_meta=read(render_dir/'render-manifest.json')
    pictures={i:render_dir/row['path'] for i,row in enumerate(render_meta['slides'],1)}
    effects,transitions=capture_inputs(deck,pictures,config,root)
    return deck,pictures,effects,transitions


def execute(config, root, context, report, voice, timeline, sse=None, reviewer=None, visual_plan=None):
    import speech_pace
    from visual_delivery import FOCUS_POLICY, REVEALS, video_events, pointer_rect
    planned_events=video_events(visual_plan) if visual_plan else {}
    restrained=(visual_plan or {}).get('focus_policy')==FOCUS_POLICY
    video=timeline.video
    deck,pictures,effects,transitions=context if video else (None,{}, {},{})
    active=None
    used_cues=set()
    used_phrases=set()
    used_segments=set()
    used_captures=set()
    science_motion=config.get('scientific_motion',{})
    used_science_motion=set()
    speech_seconds=0
    main_frames=0
    fixed_slide_pause=voice.get('backend')=='vieneu'
    prior_slide_context=None
    include_appendix=config.get('include_appendix',False)
    if type(include_appendix) is not bool:
        raise ValueError('include_appendix must be true or false.')
    with wave.open(str(timeline.scratch/'narration.wav'),'wb') as wav:
        wav.setparams((1,2,media.SAMPLE_RATE,0,'NONE','not compressed'))
        for row in report['slides']:
            if row['section']=='appendix' and not include_appendix:
                continue
            if fixed_slide_pause and prior_slide_context is not None:
                timeline.context=prior_slide_context
                timeline.add(wav,media.frame_count(speech_pace.INTER_SLIDE_SECONDS),'inter_slide_pause',active)
            timeline.visual_tones=[]
            timeline.visual_masks=[{'kind':'reveal_mask','rect':e['target'],'color':e['background'],'plan_event':e['id']}
                                   for e in (visual_plan or {}).get('events',[])
                                   if e['slide']==row['slide'] and e['action'] in REVEALS]
            last_pointer=None
            previous=None
            for index, segment in enumerate(row['segments'],1):
                physical=row['delivery_slide_numbers'][segment['state']-1]
                key=f'{row["slide"]}.{index}'
                used_segments.add(key)
                timeline.context={'slide':row['slide'],'state':segment['state'],'segment':index,'delivery_slide':physical}
                slide=deck.slides[physical-1] if video else None
                if previous!=physical:
                    active=pictures.get(physical)
                for number,cue in enumerate(segment['cues'],1):
                    kind=cue['kind']
                    cue_key=f'{key}.{number}'
                    action=None
                    paint=[]
                    frames=media.frame_count(cue['seconds'])
                    if video and kind=='advance':
                        native=transitions.get(str(physical))
                        if native:
                            action=asset(root,native)
                            used_captures.add(('transition',str(physical)))
                        if str(physical) in science_motion:
                            if action or previous!=physical-1 or str(physical) in used_science_motion:
                                raise ValueError('Use one reviewed motion between adjacent states without a concurrent transition.')
                            action=scientific_transition(root,science_motion[str(physical)],pictures,physical,segment,cue)
                            timeline.scientific_motion_checks.append((timeline.frame,action))
                            used_science_motion.add(str(physical))
                    if (kind=='advance' and fixed_slide_pause and cue.get('scope')=='slide'
                            and action is None):
                        continue
                    elif video and kind=='animation':
                        click_key=f'{physical}.{cue["target"]}'
                        capture=effects[click_key]
                        active=asset(root,capture['after'])
                        if capture.get('clip'):
                            action=asset(root,capture['clip'])
                        used_captures.add(('click',click_key))
                    if action and not frames:
                        raise ValueError(f'Native motion at {cue_key} needs a positive Presenter Script cue hold.')
                    if video and kind in ('highlight','gesture'):
                        instructions=config.get('cue_overlays',{}).get(cue_key,[])
                        if instructions:
                            paint=overlays(instructions,root)
                            used_cues.add(cue_key)
                        elif kind=='highlight':
                            paint=[{'kind':'highlight','rect':shape_rectangle(deck,slide,cue['target'])}]
                        else:
                            raise ValueError(f'Specify the gesture overlay for cue {cue_key}.')
                        if not frames:
                            raise ValueError(f'Visual cue {cue_key} needs a positive hold or a timed speech overlay.')
                    timeline.add(wav,frames,f'{kind}:{cue_key}',active,paint,motion=action)
                narration=segment['speech']
                speech_effects=[]
                if video:
                    for overlay in overlays(config.get('speech_overlays',{}).get(key,[]),root):
                        at=media.frame_count(presenter.num(overlay,'start_seconds',0,3600))
                        length=media.frame_count(presenter.num(overlay,'duration_seconds',.04,3600))
                        speech_effects.append((at,at+length,overlay))
                elapsed=0
                source_elapsed=0
                units=sse.units[key] if sse else [{'text':text} for text in chunks(narration,voice.get('chunk_chars',96))]
                for part,unit in enumerate(units,1):
                    if sse:
                        samples,quality=sse.audio(unit,timeline.cache)
                        text=unit['text']
                    else:
                        text=unit['text']
                        samples=speak(text,f'{key}.{part}',voice,root,timeline.scratch,timeline.cache)
                    pace=speech_pace.planned(voice,unit)
                    source_frames=speech_pace.frames(samples)
                    pace_info=None
                    if pace:
                        import hashlib
                        raw_hash=hashlib.sha256(samples).hexdigest()
                        native_samples=len(samples)//2
                        samples=speech_pace.stretch(samples,pace['rate'],timeline.scratch,timeline.cache)
                        pace_info={**pace,'method':speech_pace.METHOD,'raw_pcm_sha256':raw_hash,
                                   'native_samples':native_samples,'paced_samples':len(samples)//2}
                    if reviewer:
                        identifier=f'{key}.{part}'
                        entry=unit if sse else {'id':identifier,'text':text,
                            'synthesis_text':spoken_text(text,voice.get('pronunciation',{})),
                            'language':voice['language'].split('-')[0].lower()}
                        def synthesize(attempt,action):
                            candidate=sse.audio(unit,timeline.cache,review_retry=(attempt,action))[0]
                            return (speech_pace.stretch(candidate,pace['rate'],timeline.scratch,timeline.cache)
                                    if pace else candidate)
                        provenance={'speech_pace':pace_info} if pace_info else {}
                        samples=reviewer.unit(entry,samples,synthesize if sse else None,
                            {'slide':row['slide'],'slide_title':row.get('title'),
                             'state':segment['state'],'segment':index,'purpose':segment.get('purpose'),
                             'delivery_cues':segment.get('cues',[]),'start_seconds':timeline.frame/media.FPS,
                             **provenance})
                        review_record=reviewer.records[-1]
                        review_record['context']['end_seconds']=(timeline.frame+speech_pace.frames(samples))/media.FPS
                        if sse:
                            quality=sse.reviewed_audio(samples,review_record)
                    if pace:
                        timing=[(*mapped,overlay) for start,end,overlay in speech_effects
                                if (mapped:=speech_pace.overlay_interval(start,end,source_elapsed,source_frames,
                                                                          speech_pace.frames(samples))) is not None]
                    else:
                        timing=[(start-elapsed,end-elapsed,overlay) for start,end,overlay in speech_effects]
                    for phrase_index, instruction in enumerate(config.get('phrase_overlays',{}).get(key,[])):
                        from speech_engine import phrase_for_unit
                        if not sse or not phrase_for_unit(unit,instruction['phrase']):
                            continue
                        label=(key,phrase_index)
                        if label in used_phrases:
                            raise ValueError(f'A phrase overlay matched more than one measured onset at {key}.')
                        used_phrases.add(label)
                        onset=media.frame_count(quality['leading_silence_ms']/1000)
                        length=media.frame_count(presenter.num(instruction,'duration_seconds',.04,3600))
                        if (onset+length)*media.SAMPLES_PER_FRAME>len(samples)//2:
                            raise ValueError(f'Phrase overlay exceeds its measured speech unit at {key}.')
                        timing.extend((onset,onset+length,overlay) for overlay in overlays(instruction['overlays'],root))
                    take=f'{key}.{part}'
                    for event in planned_events.get(take,()):
                        params=event['parameters']
                        if event['action'] in REVEALS:
                            timeline.visual_masks=[m for m in timeline.visual_masks if m['plan_event']!=event['id']]
                            if event['action']=='reveal':
                                timeline.visual_events.append({'id':event['id'],'start_frame':timeline.frame,
                                                               'end_frame':timeline.frame+1,'unit':take})
                                continue
                            timeline.visual_tones.append({'kind':'annotation_tone','rect':event['target'],
                                'color':params['color'],'background':event['background']})
                        end=min(speech_pace.frames(samples)-2,media.frame_count(event['duration']))
                        if end<4:
                            continue
                        is_pointer=event['action']=='pointer'
                        rect=params.get('emphasis_rect') or (pointer_rect(event['target']) if is_pointer else event['target'])
                        if restrained:
                            # Bound planned emphasis has priority over an unplanned simultaneous cue.
                            timing=[(max(a,end),b,overlay) for a,b,overlay in timing if b>end]
                        mark={'kind':'pointer' if is_pointer else 'highlight','rect':rect,'plan_event':event['id'],
                              'shape':params['shape'],'color':params.get('color','#B44F15'),
                              **({'localized':True} if restrained else {})}
                        if is_pointer and not restrained and last_pointer and len(timing)==0 and 0<=timeline.frame-last_pointer[0]<=90:
                            travel=min(9,end//2)
                            timing.append((0,travel,{**mark,'move_from':last_pointer[1]}))
                            timing.append((travel,end,mark))
                        else:
                            timing.append((0,end,mark))
                        if is_pointer:
                            last_pointer=(timeline.frame+end,rect)
                        timeline.visual_events.append({'id':event['id'],'start_frame':timeline.frame,
                                                       'end_frame':timeline.frame+end,'unit':take})
                    before=timeline.frame
                    timeline.say(wav,text,samples,timing,active,semantic=sse is not None)
                    if sse:
                        sse.records[-1].update(start_frame=before,end_frame=timeline.frame)
                    elapsed+=timeline.frame-before
                    source_elapsed+=source_frames
                overlay_reference=source_elapsed if voice.get('backend')=='vieneu' else elapsed
                if any(end>overlay_reference for _,end,_ in speech_effects):
                    raise ValueError(f'Speech overlay exceeds measured narration in segment {key}.')
                speech_seconds+=elapsed/media.FPS
                previous=physical
            prior_slide_context=timeline.context
            if row['section']=='main':
                main_frames=timeline.frame
    if video:
        if used_science_motion!=science_motion.keys():
            raise ValueError('Every approved scientific motion needs an executed Presenter state cue.')
        if used_cues != config.get('cue_overlays',{}).keys() or not config.get('speech_overlays',{}).keys() <= used_segments:
            raise ValueError('An overlay targets a missing cue, an unsupported cue kind or an excluded appendix.')
        expected={('transition',k) for k in transitions}|{('click',k) for k in effects}
        if any(item not in expected for item in used_captures):
            raise ValueError('Visual action sequence contains an unexpected native capture.')
    requested={(k,i) for k,rows in config.get('phrase_overlays',{}).items() for i,_ in enumerate(rows)}
    if requested!=used_phrases:
        raise ValueError('Phrase overlays must match the start of one measured APS-SSE speech unit.')
    return round(speech_seconds,3), len(used_captures), main_frames/media.FPS


def export(delivery, specification, out, render_dir=None, *, audio_only=False, cache=None, approve_speech_download=False, approve_review_download=False):
    delivery=Path(delivery).resolve()
    specification=Path(specification).resolve()
    root=specification.parent
    out=Path(out).resolve()
    if out.exists():
        raise ValueError('Use a new narration output directory.')
    presenter.check_delivery(delivery)
    config=read(specification)
    report=presenter.read_validated_manifest(read(delivery/'presenter.json'))
    progressive=bool(report.get('final_progressive_sha256'))
    deck_path=delivery/('progressive-presentation.pptx' if progressive else 'presentation.pptx')
    # A progressive rehearsal uses its exact output deck; audio-only keeps the same delivery timeline.
    files=[specification,delivery/'Presenter-Script.md',delivery/'presenter.json',delivery/'presentation.pptx',deck_path]
    before={str(path):presenter.sha(path) for path in files}
    if config['presenter_sha256']!=before[str(delivery/'presenter.json')] or config['deck_sha256']!=before[str(deck_path)]:
        raise ValueError('Delivery actions were approved for a different script or PowerPoint.')
    if not audio_only and not render_dir:
        raise ValueError('Video requires render evidence from APS render --evidence, bound to the exact delivery deck.')
    if not isinstance(config.get('scientific_motion',{}),dict):
        raise ValueError('Map reviewed scientific motion to physical delivery slide numbers.')
    if audio_only and any(config.get(field) for field in ('cue_overlays','speech_overlays','phrase_overlays','native','scientific_motion')):
        raise ValueError('Use an audio execution specification without visual overlays and captures.')
    static_only=report['brief'].get('animation_requirement')=='none'
    if static_only and (progressive or any(config.get(k) for k in
            ('cue_overlays','speech_overlays','phrase_overlays','native','visual_intents','scientific_motion'))):
        raise ValueError('The original request prohibits animated delivery.')
    voice=resolve_voice(config,report['brief'])
    evidence=delivery/'Evidence-Check.json'
    if evidence.is_file() and voice['provider']=='aps-sse':
        checked=read(evidence)
        if (checked.get('status')!='declared_results_verified' or
                checked.get('script_payload_sha256')!=report['script_payload_sha256'] or
                checked.get('deck_sha256')!=report['final_deck_sha256']):
            raise ValueError('Numerical evidence receipt is stale for this Presenter Script.')
        files.append(evidence)
        before[str(evidence)]=presenter.sha(evidence)
    if approve_speech_download and voice['provider']=='aps-sse':
        from speech_backend import provision
        from speech_engine import DEFAULT_CACHE
        provision(os.environ.get('APS_SSE_CACHE',DEFAULT_CACHE),voice['backend'],approved=True)
    if config.get('phrase_overlays') and voice['provider']!='aps-sse':
        raise ValueError('Phrase-aligned speech overlays require APS-SSE.')
    context=prepare_video(config,root,deck_path,Path(render_dir).resolve()) if not audio_only else None
    intent_file=None
    if 'visual_intents' in config and not audio_only:
        intent_file=asset(root,config['visual_intents'])
        files.append(intent_file)
        before[str(intent_file)]=presenter.sha(intent_file)
    design_profile=None
    if 'visual_profile' in config and context:
        from aps import profile
        profile_file=asset(root,config['visual_profile'])
        files.append(profile_file)
        before[str(profile_file)]=presenter.sha(profile_file)
        design_profile=profile(profile_file)
    for row in config.get('scientific_motion',{}).values():
        for name in ('source','renderer','clip'):
            path=asset(root,row[name])
            if str(path) not in before:
                files.append(path)
                before[str(path)]=presenter.sha(path)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.aps-narration-',dir=out.parent) as temp, ExitStack() as persistent:
        scratch=Path(temp)
        stage=scratch/'delivery'
        stage.mkdir()
        sse=None
        if voice['provider']=='aps-sse':
            import speech_engine
            from rehearsal_cache import SegmentCache
            if cache is None:
                cache=SegmentCache(out.parent/'.aps'/'speech-cache')
            sse=persistent.enter_context(speech_engine.Session(report,voice,root,scratch,config.get('include_appendix',False)))
        import speech_asr
        from speech_review import LocalASR, Review
        from rehearsal_cache import SegmentCache
        review_root=os.environ.get('APS_SPEECH_REVIEW_CACHE',speech_asr.DEFAULT_CACHE)
        if approve_review_download:
            speech_asr.provision(review_root,approved=True)
        review_cache=cache or SegmentCache(out.parent/'.aps'/'speech-review-cache')
        asr=LocalASR(review_root,scratch,review_cache)
        persistent.callback(asr.close)
        reviewer=Review(asr, acoustic_required_for_retakes=voice.get('backend')=='vieneu')
        timeline=Timeline(scratch,stage,not audio_only,cache)
        visual_plan=None
        if context and sse and not static_only and config.get('visual_delivery',True) and not progressive and not config.get('native'):
            from visual_delivery import compile_plan
            visual_plan=compile_plan(deck_path,report,context[1],read(intent_file) if intent_file else None,sse.units,
                                     design_profile=design_profile)
        try:
            speech_seconds,native_actions,main_seconds=execute(config,root,context,report,voice,timeline,sse,reviewer,visual_plan)
        except ValueError:
            if reviewer.records:
                save(out.parent/(out.name+'-Speech-Review-Failed.json'),reviewer.receipt())
            raise
        (stage/'Captions.srt').write_text(media.captions(timeline.captions),encoding='utf-8')
        (scratch/'clips.txt').write_text('\n'.join(timeline.clips)+'\n',encoding='utf-8')
        media.encode_outputs(scratch,stage,voice['track_language'],not audio_only)
        result={
            'mode':'audio' if audio_only else 'video','inputs_sha256':{Path(path).name:sha for path,sha in before.items()},
            'provider':voice['provider'],'voice':voice.get('name'),'language':voice['language'],
            'voice_origin':voice.get('origin', voice['provider']),
            'version':1,'fps':media.FPS,'estimated_seconds':report['estimated_seconds'],
            'budget_seconds':report['budget_seconds'],'include_appendix':config.get('include_appendix',False),
            'total_frames':timeline.frame,'duration_seconds':timeline.frame/media.FPS,'speech_seconds':speech_seconds,
            'main_duration_seconds':main_seconds,
            'timing_status':'within_budget' if main_seconds<=report['budget_seconds']+report['brief']['tolerance_seconds'] else 'over_budget',
            'visual_events':timeline.visual_events,'native_actions':native_actions,'native_motion_clips':timeline.native_motion_clips,'captions':timeline.captions,'events':timeline.events,
            **({'scientific_motion':config['scientific_motion']} if config.get('scientific_motion') else {}),
            'reuse':dict(cache.counts) if cache else {},
            'files':{name:presenter.sha(stage/name) for name in OUTPUT if (stage/name).is_file()},
        }
        if sse:
            synthesis, quality=sse.receipts(report['script_payload_sha256'])
            if voice.get('backend')=='vieneu':
                from speech_pace import planned
                synthesis['delivery_pace']={unit['id']:planned(voice,unit)
                                            for group in sse.units.values() for unit in group}
            for name, payload in (('Synthesis-Script.json',synthesis),('Speech-QA.json',quality)):
                save(stage/name,payload)
                result['files'][name]=presenter.sha(stage/name)
        speech_review=reviewer.receipt()
        speech_review['inputs_sha256']=result['inputs_sha256']
        speech_review['output_audio_sha256']=result['files']['Narration.m4a']
        speech_review['numerical_evidence_bound']=evidence.is_file() and voice['provider']=='aps-sse'
        speech_review['voice_configuration']={'provider':voice['provider'],'backend':voice.get('backend'),
            'name':voice.get('name'),'speaker_asset_scope':'single pinned track' if sse else 'provided media'}
        result['speech_quality_gate']=speech_review['outcome']
        result['delivery_status']=('qualified_automated_review' if speech_review['outcome']=='AUTOMATED_QA_PASSED'
                                   else 'draft_inspection_only')
        save(stage/'Speech-Review.json',speech_review)
        result['files']['Speech-Review.json']=presenter.sha(stage/'Speech-Review.json')
        media.verify_streams(stage,result)
        result['visual_frame_checks']=timeline.verify_visuals() if timeline.video else 0
        if visual_plan and (visual_plan['events'] or intent_file):
            from visual_delivery import execution_review
            checked=execution_review(visual_plan,timeline,stage)
            for name,payload in (('Visual-Delivery-Plan.json',visual_plan),('Visual-Review.json',checked)):
                save(stage/name,payload)
                result['files'][name]=presenter.sha(stage/name)
            result['visual_delivery_gate']=checked['outcome']
        if before!={str(path):presenter.sha(path) for path in files}:
            raise ValueError('The final input changed during narration production.')
        result['verification']='automated_playback_passed'
        result['listening_review_required']=True
        save(stage/'Narration-Timing.json',result)
        if out.exists():
            raise ValueError('The narration output directory was created during rendering.')
        stage.rename(out)
    return {k:result[k] for k in ('mode','duration_seconds','verification','visual_frame_checks','native_actions','speech_quality_gate','delivery_status')}


def verify(out):
    directory=Path(out)
    result=read(directory/'Narration-Timing.json')
    names=OUTPUT[:2] if result['mode']=='audio' else OUTPUT
    if result['provider']=='aps-sse':
        names+=('Synthesis-Script.json','Speech-QA.json')
    if 'Speech-Review.json' in result['files']:
        names+=('Speech-Review.json',)
        review=read(directory/'Speech-Review.json')
        if (review.get('outcome')!=result.get('speech_quality_gate')
                or review.get('output_audio_sha256')!=result['files']['Narration.m4a']
                or review.get('inputs_sha256')!=result.get('inputs_sha256')):
            raise ValueError('Speech review does not match the narration fingerprints.')
    if 'Visual-Review.json' in result['files']:
        names+=('Visual-Delivery-Plan.json','Visual-Review.json')
    if result['files']!={name:presenter.sha(directory/name) for name in names}:
        raise ValueError('Narrated output differs from its verified fingerprint.')
    media.verify_streams(directory,result)
    return {'verification':'automated_playback_passed','duration_seconds':result['duration_seconds'],
            'speech_quality_gate':result.get('speech_quality_gate'),'delivery_status':result.get('delivery_status')}
