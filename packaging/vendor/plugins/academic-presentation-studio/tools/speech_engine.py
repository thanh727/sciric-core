"""Scientific speech planning, audio integrity and local backend orchestration."""
from array import array
from contextlib import AbstractContextManager
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys

from director import sha
import narrated_media as media
import speech_backend as backend
from speech_language import digest, lexical_files, plan, synthesis_text
from speech_context import context_annotations

DEFAULT_CACHE = Path.home()/'.local/share/aps/speech-models'
IMPLEMENTATION = Path(__file__).parent


def profile(root, config):
    if not config:
        return None
    from narration import asset
    return json.loads(asset(root,config).read_text(encoding='utf-8'))


def prepared(report, voice, root, include_appendix=False):
    entries = lexical_files(profile(root,voice.get('personal_lexicon')),profile(root,voice.get('project_lexicon')))
    conventions = profile(root,voice.get('numeric_conventions')) or {}
    if not isinstance(conventions,dict):
        raise ValueError('Numeric conventions must map approved source expressions to canonical values.')
    units={}
    annotated=context_annotations(profile(root,voice.get('linguistic_context')),report)
    for row in report['slides']:
        if row['section']=='appendix' and not include_appendix:
            continue
        for index, segment in enumerate(row['segments'],1):
            key=f'{row["slide"]}.{index}'
            try:
                group=plan(segment['speech'],report['brief']['language'],entries,conventions,
                           annotations=annotated.get(key,()))
            except ValueError as error:
                raise ValueError(f'Scientific speech segment {key}: {error}') from error
            if not group or ''.join(re.sub(r'\s+','',u['text']) for u in group)!=re.sub(r'\s+','',segment['speech']):
                raise ValueError(f'Scientific speech segment {key} lost approved content.')
            for number, unit in enumerate(group,1):
                if not unit['text'].strip() or not synthesis_text(unit,voice['backend']).strip():
                    raise ValueError(f'Scientific speech segment {key}.{number} has no speakable words.')
                unit['id']=f'{key}.{number}'
                unit['prosody']={'purpose':segment['purpose'],'speed':voice.get('speed',1.0),
                                 'punctuation':unit['text'].rstrip()[-1:],
                                 'pause_control':'existing Presenter Script cues'}
                unit['synthesis_text']=synthesis_text(unit,voice['backend'])
            units[key]=group
    retry=voice.get('regenerate',{})
    if not isinstance(retry,dict) or any(
            key not in {u['id'] for g in units.values() for u in g} or not isinstance(revision,str) or not revision.strip()
            for key,revision in retry.items()):
        raise ValueError('Regeneration requires existing speech unit IDs and a nonempty revision value.')
    return units


def validate(voice):
    spec=backend.specification(voice['backend'])
    language=voice['language'].split('-')[0].lower()
    if language not in spec['languages'] or voice.get('name') not in spec['voices']:
        raise ValueError('The APS-SSE model does not support that voice or script language.')
    speed=voice.get('speed',1.0)
    steps=voice.get('steps',24)
    if voice['backend']=='vieneu' and speed!=1:
        raise ValueError('The approved VieNeu preset uses its native speaking rate.')
    if type(speed) not in (int,float) or not math.isfinite(speed) or not .65<=speed<=1.35:
        raise ValueError('Set APS-SSE speed between 0.65 and 1.35.')
    if type(steps) is not int or not 8<=steps<=32:
        raise ValueError('Set neural inference steps between 8 and 32.')
    if 'steps' in voice and voice['backend']!='korva':
        raise ValueError('This backend does not expose an iterative synthesis control.')
    if any(voice.get(k) for k in ('pronunciation','allow_network','reference_audio','voice_clone')):
        raise ValueError('Use approved lexicon profiles and an offline, prerecorded voice style.')


def technical_qc(samples):
    if not samples or len(samples)%2:
        raise ValueError('APS-SSE PCM is absent or malformed.')
    pcm=array('h')
    pcm.frombytes(samples)
    if sys.byteorder!='little':
        pcm.byteswap()
    threshold=max(100, int(max(abs(x) for x in pcm)*.025))
    active=[i for i,value in enumerate(pcm) if abs(value)>=threshold]
    if not active or len(pcm)<media.SAMPLE_RATE//20:
        raise ValueError('APS-SSE audio is silent or too short.')
    stats={'sample_rate':media.SAMPLE_RATE,'samples':len(pcm),
           'peak':round(max(abs(x) for x in pcm)/32768,5),
           'leading_silence_ms':round(active[0]*1000/media.SAMPLE_RATE),
           'trailing_silence_ms':round((len(pcm)-1-active[-1])*1000/media.SAMPLE_RATE),
           'max_internal_silence_ms':round(max((b-a for a,b in zip(active,active[1:])),default=0)*1000/media.SAMPLE_RATE)}
    stats['flags']=[]
    if any(stats[name]>1200 for name in ('leading_silence_ms','trailing_silence_ms','max_internal_silence_ms')):
        stats['flags'].append('listen_to_unexpected_silence')
    if stats['peak']>=.999:
        stats['flags'].append('inspect_peak_or_clipping')
    return stats


class Session(AbstractContextManager):
    def __init__(self, report, voice, root, scratch, include_appendix):
        validate(voice)
        self.backend=voice['backend']
        self.voice=voice
        self.root=root
        self.cache_root=Path(os.environ.get('APS_SSE_CACHE',DEFAULT_CACHE))
        try:
            self.folder,self.spec,self.hashes=backend.locate(self.cache_root,self.backend)
        except ValueError as error:
            raise ValueError(str(error)+' One-time setup terms: '+json.dumps(backend.download_terms(self.backend))) from error
        if self.backend=='vieneu':
            import speech_vieneu
            self.python=speech_vieneu.g2p_python(self.cache_root)
            self.initial_clips=None
        else:
            self.python=Path(os.environ.get('APS_SSE_PYTHON',str(self.cache_root/'runtime/bin/python')))
        if self.python is None or not self.python.is_file():
            raise ValueError('Install the APS-SSE local runtime under the model cache.')
        self.units=prepared(report,voice,root,include_appendix)
        self.scratch=scratch
        self.process=None
        self.status=None
        self.records=[]
        self.identity={'backend':self.backend,'model_revision':self.spec['revision'],'model_files':self.hashes,
            'runtime_requirements':self.spec['requirements'],'voice':voice['name'],
            'script_language':voice['language'],
            'implementation':{name:sha(IMPLEMENTATION/name) for name in
                               ('speech_context.py','speech_language.py','speech_engine.py','speech_backend.py','speech_numbers.py')}}
        if self.backend=='vieneu':
            self.identity.update(configuration=speech_vieneu.APPROVED,
                                 phoneme_assets=speech_vieneu.G2P_FILES)
            self.identity['implementation']['speech_vieneu.py']=sha(IMPLEMENTATION/'speech_vieneu.py')

    def __exit__(self, *_):
        if self.process is not None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()

    def receive(self):
        with selectors.DefaultSelector() as wait:
            wait.register(self.process.stdout,selectors.EVENT_READ)
            if not wait.select(timeout=120):
                raise ValueError('APS-SSE local backend timed out.')
            output=self.process.stdout.readline()
        if not output:
            raise ValueError('APS-SSE worker terminated. Check local model and runtime versions.')
        result=json.loads(output)
        if result['status']=='error':
            raise ValueError('APS-SSE inference failed: '+result['message'])
        return result

    def start(self):
        command=[str(self.python),'-I',str(IMPLEMENTATION/'speech_backend.py'),
                 self.backend,str(self.folder),self.voice['name']]
        self.process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                      text=True,encoding='utf-8')
        self.status=self.receive()

    def audio_fields(self, unit, review_retry):
        return {**self.identity,'unit':{k:v for k,v in unit.items() if k not in ('id','start','end')},
                'steps':self.voice.get('steps',24),'revision':self.voice.get('regenerate',{}).get(unit['id']),
                'review_retry':review_retry}

    def vieneu_audio(self, unit, cache, review_retry):
        from speech_vieneu import batch
        if review_retry:
            result,elapsed=batch(self.folder,self.python,[unit],self.scratch,
                                 seed=self.identity['configuration']['seed']+review_retry[0])
            self.status['retake_seconds']=round(self.status.get('retake_seconds',0)+elapsed,3)
            return result[unit['id']]
        if self.initial_clips is None:
            pending=[]
            for group in self.units.values():
                for planned in group:
                    if cache:
                        entry=cache.entry('audio',self.audio_fields(planned,None))
                        content,proof=entry/'segment',entry/'sha256'
                        if content.is_file() and proof.is_file() and sha(content)==proof.read_text().strip():
                            continue
                    pending.append(planned)
            self.initial_clips,elapsed=batch(self.folder,self.python,pending,self.scratch)
            self.status={'status':'ready','initial_seconds':elapsed,'initial_units':len(pending),
                         'network':'macOS network denial'}
        if unit['id'] not in self.initial_clips:
            # Another process can invalidate an entry after the precalculation.
            ready,elapsed=batch(self.folder,self.python,[unit],self.scratch)
            self.initial_clips.update(ready)
            self.status['initial_seconds']=round(self.status['initial_seconds']+elapsed,3)
            self.status['initial_units']+=1
        return self.initial_clips[unit['id']]

    def audio(self, unit, cache, *, review_retry=None):
        wav=self.scratch/'sse-unit.wav'
        pcm=self.scratch/'sse-unit.pcm'
        details=self.scratch/'sse-unit-worker.json'
        settings=unit['prosody']
        if review_retry and self.backend!='vieneu':
            attempt,action=review_retry
            speed=round(max(.65,settings['speed']*(.90 if attempt==1 else .83)),3) if action in (
                'slower_tss','contextual_retake') else settings['speed']
            unit={**unit,'prosody':{**settings,'speed':speed}}
        fields=self.audio_fields(unit,review_retry)
        fingerprint=digest(fields)

        def construct(output):
            if self.backend=='vieneu':
                audio,reading=self.vieneu_audio(unit,cache,review_retry)
                output.write_bytes(audio)
                details.write_text(json.dumps(reading,ensure_ascii=False),encoding='utf-8')
                return
            if self.process is None:
                self.start()
            group=[unit]
            if review_retry and review_retry[1]=='split_clause':
                entries=lexical_files(profile(self.root,self.voice.get('personal_lexicon')),
                                      profile(self.root,self.voice.get('project_lexicon')))
                conventions=profile(self.root,self.voice.get('numeric_conventions')) or {}
                text=unit['text']
                cuts=[m.end() for m in re.finditer(r'[,;:]\s+',text)
                      if len(text[:m.end()].split())>=5 and len(text[m.end():].split())>=5]
                if cuts:
                    cut=min(cuts,key=lambda i:abs(i-len(text)/2))
                    absolute=unit['start']+cut
                    left=[span for span in unit['spans'] if span.get('end',absolute+1)<=absolute]
                    right=[span for span in unit['spans'] if span.get('start',absolute-1)>=absolute]
                    if ''.join(s['raw'] for s in left+right)==text:
                        group=[{**unit,'text':part,'spans':spans}
                               for part,spans in ((text[:cut],left),(text[cut:],right))]
                    else:
                        group=[{**unit,'text':part,'spans':[s for clause in plan(part,unit['language'],entries,conventions)
                                                           for s in clause['spans']]}
                               for part in (text[:cut],text[cut:])]
            rendered=[]
            readings=[]
            for index,piece in enumerate(group):
                wav.unlink(missing_ok=True)
                request={'unit':piece,'output':str(wav),'steps':fields['steps'],
                         'speed':unit['prosody']['speed'],'seed':int(fingerprint[:8],16)+index}
                self.process.stdin.write(json.dumps(request,ensure_ascii=False)+'\n')
                self.process.stdin.flush()
                readings.append(self.receive())
                audio,count=media.pcm(wav,self.scratch)
                if len(audio)//2!=count:
                    raise ValueError('APS-SSE resampling lost audio samples.')
                rendered.append(audio)
            output.write_bytes(bytes(round(media.SAMPLE_RATE*.14)*2).join(rendered))
            reading=readings[0] if len(readings)==1 else {'semantic_parts':readings}
            details.write_text(json.dumps(reading,ensure_ascii=False),encoding='utf-8')

        details.unlink(missing_ok=True)
        if cache:
            cache.materialize('audio',fields,pcm,construct)
        else:
            construct(pcm)
        samples=pcm.read_bytes()
        try:
            technical=technical_qc(samples)
        except ValueError:
            technical={'samples':len(samples)//2,'sample_rate':media.SAMPLE_RATE,'leading_silence_ms':0,
                       'flags':['unusable_pcm']}
        if technical['samples']/media.SAMPLE_RATE < max(.05,len(unit['text'].split())*.065):
            technical['flags'].append('inspect_short_delivery')
        check={'id':unit['id'],'synthesis_sha256':fingerprint,
               'pcm_sha256':sha(pcm),'technical':technical,
               'generation':json.loads(details.read_text()) if details.exists() else {'status':'verified_cache_reuse'}}
        if review_retry is None:
            self.records.append(check)
        return samples,technical

    def reviewed_audio(self, samples, observation):
        final_sha=observation['final_pcm_sha256']
        record=self.records[-1]
        if record['pcm_sha256']!=final_sha:
            record.update(pcm_sha256=final_sha,technical=technical_qc(samples),
                          reviewed_audio_replaced_initial=True)
        return record['technical']

    def receipts(self, files):
        planned={unit['id'] for group in self.units.values() for unit in group}
        worked={entry['id'] for entry in self.records}
        if worked!=planned or len(worked)!=len(self.records):
            raise ValueError('Scientific speech credits have missing or repeated segments.')
        backend.check_files(self.folder,self.spec)
        return ({'schema':1,'provider':'aps-sse','engine':self.identity,
                 'presenter_payload_sha256':files,'units':self.units},
                {'schema':1,'technical':'passed_with_review_flags' if any(r['technical']['flags'] for r in self.records) else 'passed',
                 'scientific':'script spans checked; acoustic interpretation and word alignment need review',
                 'pronunciation':'owner_listening_pending','alignment':'measured speech-unit bounds; split captions estimated',
                 'network':'local assets; worker denies Python networking and child processes',
                 'runtime': self.status or {'status':'all_units_verified_from_cache'},'segments':self.records})


def phrase_for_unit(unit, phrase):
    expected=unit['text'].lstrip()
    # With no forced word alignment, only the start of a measured unit is safe.
    return bool(phrase.strip() and re.match(re.escape(phrase.strip())+r'(?!\w)',expected))
