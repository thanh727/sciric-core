"""Evidence-led review of rendered speech. No acoustic score is a listening claim."""
from array import array
from collections import Counter
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time
import unicodedata

import narrated_media as media
import speech_asr
from speech_language import UNITS as SCIENTIFIC_UNITS
from speech_numbers import spoken

METHOD = 'aps-speech-review-v2'
MAX_RETAKES = 2
TRACK_RETAKES = 128
OPTIMIZATION_SECONDS = 1800
TOKENS = re.compile(r'[+−-]?(?:\d+(?:[.,]\d+)*|[.,]\d+)|[^\W\d_]+|[%/]',re.UNICODE)
UNITS = ('μg/ml','µg/ml','mg/l','ng/μl','cfu/ml','độ c','degree celsius','degrees celsius',
         'micrograms per milliliter','milligrams per liter','mi li gam trên lít')
RECOGNITION_LIMITS = (
    'Accent, regional pronunciation, tones, word stress and scientific-name pronunciation are not independently verified.',
    'ASR estimates text and segment bounds. It is not a pronunciation or naturalness score.',
    'Local ASR uses the script language per unit. Routing of an embedded language span is not independently confirmed.',
    'A matching transcript does not prove all speech was heard correctly. Exact spoken precision and intonation may remain unknown.',
    'Pause, clipping, timing and continuity are assessed from waveform measurements, not by simulated listening.',
)


def normalize(text):
    text=unicodedata.normalize('NFC',text.casefold())
    for source,target in (('out of','/'),('phần trăm','%'),('percent','%'),
                          ('phẩy','point'),('trên','/'),('âm','minus'),('dương','plus')):
        text=re.sub(r'(?<!\w)'+re.escape(source)+r'(?!\w)',target,text)
    return TOKENS.findall(text)


@lru_cache(maxsize=4)
def numbers(language):
    table={}
    for n in range(10000):
        key=tuple(normalize(spoken(Decimal(n),language)))
        table[key]=str(n)
    return table,max(map(len,table))


def cardinal(tokens,start,table,max_words):
    for length in range(min(len(tokens)-start,max_words),0,-1):
        key=tuple(tokens[start:start+length])
        if key in table:
            return table[key],start+length
    if start>=len(tokens):
        return None,start
    raw=tokens[start].replace('−','-')
    if not raw.lstrip('+-').lstrip('.,')[:1].isdigit():
        return None,start
    raw=re.sub(r'^([+-]?)([.,])',r'\g<1>0\2',raw)
    # A single three-digit suffix cannot safely distinguish decimals from thousands in ASR.
    # Return its literal representation and mark possible formatting later.
    if ',' in raw and '.' in raw:
        dot=raw.rfind('.')>raw.rfind(',')
        raw=raw.replace(',' if dot else '.','')
    if raw.count(',')>1 or raw.count('.')>1:
        return None,start
    return raw.replace(',','.'),start+1


def canonical(text,language):
    if language=='en':
        text=re.sub(r'(?<!\d)[1-9]\d{0,2}(?:,\d{3})+(?![\d,])',lambda m:m[0].replace(',',''),text)
    words=normalize(text)
    if language=='vi':
        words=[{'tư':'bốn','lẻ':'linh','ngàn':'nghìn'}.get(t,t) for t in words]
    table,width=numbers(language)
    i=0
    output=[]
    while i<len(words):
        sign={'minus':'-','negative':'-','plus':'+'}.get(words[i])
        at=i+1 if sign else i
        raw,end=cardinal(words,at,table,width)
        if raw is None:
            output.append(words[i])
            i+=1
            continue
        if end<len(words)-1 and words[end]=='point' and '.' not in raw:
            decimals=[]
            j=end+1
            while j<len(words):
                digit,after=cardinal(words,j,table,1)
                if not digit or not digit.isdigit() or (after==j+1 and tuple(words[j:after]) in table and len(digit)!=1):
                    break
                decimals.append(digit)
                j=after
            if decimals:
                raw+='.'+''.join(decimals)
                end=j
        output.append('#'+((sign or '')+raw if raw[0] not in '+-' else raw))
        i=end
    return output


def numeric(tokens):
    result=[]
    for i,t in enumerate(tokens):
        if t.startswith('#'):
            unit=t[1:]
            after=tokens[i+1:i+3]
            if after[:1]==['%'] or (len(after)==2 and after[0]=='/' and after[1].startswith('#')):
                unit+=tokens[i+1]
            result.append(unit)
    return result


def near_same_format(expected,actual):
    # ASR commonly writes 0.050 as .05 or 1,725 as 1.725. Do not certify precision.
    if len(expected)!=len(actual):
        return False
    try:
        for a,b in zip(expected,actual):
            if a[-1:] in ('%','/') or b[-1:] in ('%','/'):
                if a[-1:]!=b[-1:]:
                    return False
            if ('-' in a)!=('-' in b) or ('+' in a)!=('+' in b):
                return False
            x,y=Decimal(a.rstrip('%/')),Decimal(b.rstrip('%/'))
            if x!=y:
                left,right=sorted((a.rstrip('%/').lstrip('+-'),b.rstrip('%/').lstrip('+-')),key=len)
                if not re.fullmatch(r'[1-9]\d{0,2}[.,]\d{3}',right) or right.replace('.','').replace(',','')!=left:
                    return False
        return True
    except ArithmeticError:
        return False


def acoustic(samples,expected,language):
    rate=media.SAMPLE_RATE
    duration=len(samples)/2/rate
    if not samples or len(samples)%2 or duration<.05:
        return {'duration':round(duration,3),'invalid':True,'quiet':[],'active_ms':0}
    pcm=array('h')
    pcm.frombytes(samples)
    if sys.byteorder!='little':
        pcm.byteswap()
    block=rate//50
    quiet=[]
    start=None
    squaring=0
    clips=0
    for left in range(0,len(pcm),block):
        part=pcm[left:left+block]
        power=sum(x*x for x in part)
        squaring+=power
        clips+=sum(abs(x)>=32760 for x in part)
        silent=power<len(part)*95**2 and max(map(abs,part),default=0)<=270
        if silent and start is None:
            start=left
        if not silent and start is not None:
            quiet.append((start,left))
            start=None
    if start is not None:
        quiet.append((start,len(pcm)))
    active=len(pcm)-sum(b-a for a,b in quiet)
    leading=quiet[0][1] if quiet and quiet[0][0]==0 else 0
    trailing=len(pcm)-quiet[-1][0] if quiet and quiet[-1][1]==len(pcm) else 0
    internal=[(a,b) for a,b in quiet if a and b<len(pcm)]
    impulses=set()
    for a,b in internal:
        for edge in (a,b):
            for index in range(max(24,edge-block),min(len(pcm)-24,edge+block)):
                if abs(pcm[index])>17000:
                    neighbors=pcm[index-24:index]+pcm[index+1:index+25]
                    if max(map(abs,neighbors))<800:
                        impulses.add(round(index/rate,4))
    count=len(normalize(expected))
    return {'duration':round(duration,4),'invalid':False,'quiet':quiet,'active_ms':round(active*1000/rate),
            'rms_dbfs':round(10*math.log10(max(squaring,1)/len(pcm)/32768**2),2),
            'clipped_fraction':round(clips/len(pcm),5),'boundary_peak':max(abs(pcm[0]),abs(pcm[-1])),
            'leading_ms':round(leading*1000/rate),'trailing_ms':round(trailing*1000/rate),
            'internal_gap_ms':round(max((b-a for a,b in internal),default=0)*1000/rate),
            'quiet_boundary_impulses_seconds':sorted(impulses),
            'tokens_per_second':round(count/max((len(pcm)-leading-trailing)/rate,.05),2),
            'rate_threshold':7.5 if language=='vi' else 4.9}


def finding(kind,status,severity,method,observed,action):
    return {'issue':kind,'status':status,'severity':severity,'method':method,
            'observed':observed,'recommended_action':action,
            'confidence':'direct measurement' if status=='VERIFIED' else
                         'uncertain inference' if status=='SUSPECTED' else 'unavailable',
            'verification_after_correction':'not_attempted'}


def compare(samples,expected,language,transcript=None):
    signal=acoustic(samples,expected,language)
    flags=[]
    def add(*args):
        flags.append(finding(*args))
    if signal['invalid'] or signal['active_ms']<65:
        add('missing_or_silent_audio','VERIFIED','critical','pcm',{'active_ms':signal['active_ms']},'regenerate')
    else:
        if signal['clipped_fraction']>=.004:
            add('clipping','VERIFIED','critical','pcm',{'clipped_fraction':signal['clipped_fraction']},'regenerate')
        if max(signal['leading_ms'],signal['trailing_ms'])>1000 or signal['internal_gap_ms']>=1400:
            add('long_silence','VERIFIED','material','pcm',
                {k:signal[k] for k in ('leading_ms','trailing_ms','internal_gap_ms')},'trim_quiet_intervals')
        if signal['quiet_boundary_impulses_seconds']:
            add('discontinuity','VERIFIED','material','pcm',
                {'seconds':signal['quiet_boundary_impulses_seconds']},'regenerate')
        if signal['boundary_peak']>8000:
            add('abrupt_boundary','SUSPECTED','material','pcm',{'boundary_peak':signal['boundary_peak']},'boundary_fade')
        if len(normalize(expected))>=7 and signal['tokens_per_second']>signal['rate_threshold']:
            add('fast_delivery','SUSPECTED','material','pcm_and_expected_text',
                {'tokens_per_second':signal['tokens_per_second'],'threshold':signal['rate_threshold']},'slower_tss')
    if transcript is None:
        add('speech_content_unobserved','NOT_ASSESSABLE','coverage','asr_unavailable',{},'enable_local_review')
    else:
        text=' '.join(r['text'] for r in transcript)
        ref=canonical(expected,language)
        hyp=canonical(text,language)
        confidence=min((r['confidence'] for r in transcript if r.get('confidence') is not None),default=0)
        matcher=SequenceMatcher(a=ref,b=hyp,autojunk=False)
        ratio=matcher.ratio()
        lexical=sum(n for a,b,n in matcher.get_matching_blocks() if any(not v.startswith('#') for v in ref[a:a+n]))
        left,right=numeric(ref),numeric(hyp)
        if left!=right:
            same=near_same_format(left,right)
            strong=confidence>=.65 and lexical>=min(3,max(1,len(ref)//5)) and ratio>=.50 and not same
            add('numeric_reading_disagreement' if strong else 'numeric_reading_unconfirmed',
                'SUSPECTED','critical' if strong else 'coverage','independent_asr',
                {'expected':left,'recognized':right,'asr_confidence':confidence,
                 'formatting_ambiguity':same},'slower_tss' if strong else 'retain_as_uncertainty')
        elif left and any('.' in x for x in left) and confidence<.65:
            add('numeric_precision_unconfirmed','SUSPECTED','coverage','independent_asr',
                {'asr_confidence':confidence,'expected':left},'retain_as_uncertainty')
        if confidence>=.63 and len(ref)>=4:
            for op,a,b,c,d in matcher.get_opcodes():
                if op=='equal':
                    continue
                removed=[t for t in ref[a:b] if not t.startswith('#')]
                inserted=hyp[c:d]
                repeated=bool(inserted and (hyp[max(0,c-len(inserted)):c]==inserted
                              or hyp[d:d+len(inserted)]==inserted))
                if repeated:
                    add('repeated_words','SUSPECTED','material','independent_asr',
                        {'recognized':inserted,'asr_confidence':confidence},'regenerate')
                elif op=='delete' and b==len(ref) and len(removed)>=2:
                    add('possible_truncated_speech','SUSPECTED','critical','independent_asr',
                        {'expected_ending':removed,'recognized':text,'asr_confidence':confidence},'split_clause')
                elif len(removed)>=2 or len(inserted)>=2:
                    add('omitted_or_unexpected_words','SUSPECTED','material','independent_asr',
                        {'expected':removed,'recognized':inserted,'asr_confidence':confidence},'split_clause')
        if not transcript and signal['active_ms']>=65:
            add('asr_no_reliable_words','NOT_ASSESSABLE','coverage','independent_asr',{},'retain_as_uncertainty')
        metaphone_issue = language=='vi' and bool(re.search(r'(?<!\w)do(?!\w)', expected.casefold()))
        if metaphone_issue and any(t in normalize(text) for t in ('đu','du','doo')) and 'do' not in normalize(text):
            add('vi_homograph_possible_misreading','SUSPECTED','material','independent_asr',
                {'term':'do','recognized':text,'asr_confidence':confidence},'contextual_retake')
        approved_units=set(UNITS)|{s.casefold() for pair in SCIENTIFIC_UNITS.values() for s in pair if len(s)>8}
        for unit in sorted(approved_units):
            if unit in expected.casefold() and unit not in text.casefold():
                add('scientific_unit_unconfirmed','SUSPECTED','coverage','independent_asr',
                    {'expected_unit':unit,'recognized':text},'retain_as_uncertainty')
    return {'signal':{k:v for k,v in signal.items() if k!='quiet'},'quiet_intervals_samples':signal['quiet'],
            'asr':transcript,'findings':flags}


def rank(result):
    flags=result['findings']
    bins=Counter((f['severity'],f['status']) for f in flags)
    unavailable=sum(f['status']=='NOT_ASSESSABLE' for f in flags)
    pronunciation_free=all(f['issue']!='vi_homograph_possible_misreading' for f in flags)
    return (bins['critical','VERIFIED'],bins['critical','SUSPECTED'],unavailable,
            bins['material','VERIFIED'],bins['material','SUSPECTED'],not pronunciation_free)


def clip_repair(samples,result,action):
    if action=='boundary_fade':
        pcm=array('h')
        pcm.frombytes(samples)
        if sys.byteorder!='little':
            pcm.byteswap()
        span=min(len(pcm)//2,media.SAMPLE_RATE//100)
        for i in range(span):
            pcm[i]=round(pcm[i]*i/span)
            pcm[-i-1]=round(pcm[-i-1]*i/span)
        if sys.byteorder!='little':
            pcm.byteswap()
        return pcm.tobytes()
    chunks=[]
    cursor=0
    total=len(samples)//2
    for a,b in result['quiet_intervals_samples']:
        if b-a<media.SAMPLE_RATE*1.0:
            continue
        if a==0:
            left,right=0,b-int(.25*media.SAMPLE_RATE)
        elif b==total:
            left,right=a+int(.22*media.SAMPLE_RATE),b
        elif b-a>=media.SAMPLE_RATE*1.4:
            margin=int(.28*media.SAMPLE_RATE)
            left,right=a+margin,b-margin
        else:
            continue
        chunks.append(samples[cursor*2:left*2])
        cursor=right
    chunks.append(samples[cursor*2:])
    return b''.join(chunks)


def reviewer_outcome(records):
    all_findings=[f for r in records for f in r['final']['findings']]
    if any(f['severity']=='critical' and f['status']=='VERIFIED' for f in all_findings):
        return 'CRITICAL_DEFECT_UNRESOLVED'
    if any(f['severity']=='critical' and f['status']=='SUSPECTED' for f in all_findings):
        return 'CORRECTION_REQUIRED'
    # Subjective dimensions remain explicitly out of scope for this qualified local gate.
    if any(f['severity'] in ('material','coverage') for f in all_findings):
        return 'PARTIALLY_VERIFIED'
    return 'AUTOMATED_QA_PASSED'


class LocalASR:
    def __init__(self,root,scratch,cache=None):
        self.root=Path(root)
        self.scratch=scratch
        self.cache=cache
        self.process=None
        self.available=False
        self.unavailable_reason='Managed local ASR is not provisioned.'
        if speech_asr.details(root)['ready']:
            try:
                speech_asr.verified_model(self.root/speech_asr.MODEL['file'])
                self.available=True
                self.unavailable_reason=None
            except (ValueError,OSError) as error:
                self.unavailable_reason=str(error)

    def close(self):
        if self.process is not None:
            self.process.stdin.close()
            try:self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()

    def receive(self):
        with selectors.DefaultSelector() as ready:
            ready.register(self.process.stdout,selectors.EVENT_READ)
            if not ready.select(timeout=90):
                raise ValueError('Local ASR did not respond within 90 seconds.')
            data=self.process.stdout.readline()
        if not data:
            raise ValueError('Local ASR worker stopped before returning evidence.')
        msg=json.loads(data)
        if msg.get('status')=='error':
            raise ValueError(msg['message'])
        return msg

    def decode(self,samples,language):
        if not self.available or not samples or len(samples)%2:
            return None
        pcm=self.scratch/'review-asr.pcm'
        answer=self.scratch/'review-asr-result.json'
        key={'pcm':hashlib.sha256(samples).hexdigest(),'model':speech_asr.MODEL['sha256'],
             'runtime':speech_asr.MODEL['runtime'],'language':language,'method':METHOD}
        def fresh(out):
            if self.process is None:
                cmd=[str(self.root/'runtime/bin/python'),'-I',str(Path(speech_asr.__file__)),
                     str(self.root/speech_asr.MODEL['file'])]
                self.process=subprocess.Popen(cmd,text=True,encoding='utf-8',stdin=subprocess.PIPE,stdout=subprocess.PIPE)
                self.receive()
            pcm.write_bytes(samples)
            self.process.stdin.write(json.dumps({'pcm':str(pcm),'language':language})+'\n')
            self.process.stdin.flush()
            out.write_text(json.dumps(self.receive(),ensure_ascii=False))
        try:
            if self.cache:
                self.cache.materialize('asr',key,answer,fresh)
            else:
                fresh(answer)
            return json.loads(answer.read_text())['segments']
        except (OSError,ValueError,KeyError) as error:
            self.available=False
            self.unavailable_reason=str(error)
            return None


class Review:
    def __init__(self, decoder, *, acoustic_required_for_retakes=False):
        self.decoder=decoder
        self.records=[]
        self.previous_loudness=None
        self.track_attempts=0
        self.started=time.monotonic()
        self.acoustic_required_for_retakes=acoustic_required_for_retakes

    def actionable(self, result):
        eligible=[f for f in result['findings'] if f['severity'] in ('material','critical')]
        if self.acoustic_required_for_retakes:
            return [f for f in eligible if f['method'] in ('pcm','pcm_and_expected_text')]
        return eligible

    def unit(self,unit,clip,synthesize=None,context=None):
        text=unit['text']
        expected=unit.get('synthesis_text',text)
        lang=unit['language']
        def assess(pcm):
            return compare(pcm,expected,lang,self.decoder.decode(pcm,lang))
        result=assess(clip)
        initial=result
        original=hashlib.sha256(clip).hexdigest()
        attempts=[]
        actions=[]
        stop='no_actionable_findings'
        for i in range(MAX_RETAKES if synthesize else 0):
            improving=[f['recommended_action'] for f in self.actionable(result)]
            if not improving:
                break
            if self.track_attempts>=TRACK_RETAKES or time.monotonic()-self.started>=OPTIMIZATION_SECONDS:
                stop='track_optimization_budget_reached'
                break
            self.track_attempts+=1
            stop='unit_attempt_limit'
            if 'trim_quiet_intervals' in improving and not any(f['severity']=='critical' for f in result['findings']) and 'trim_quiet_intervals' not in actions:
                action='trim_quiet_intervals'
                candidate=clip_repair(clip,result,action)
            elif 'boundary_fade' in improving and not any(f['severity']=='critical' for f in result['findings']) and 'boundary_fade' not in actions:
                action='boundary_fade'
                candidate=clip_repair(clip,result,action)
            else:
                action=next((a for a in ('slower_tss','contextual_retake','split_clause')
                             if a in improving and a not in actions), 'regenerate')
                try:
                    candidate=synthesize(i+1,action)
                except (OSError,ValueError) as error:
                    attempts.append({'attempt':i+1,'action':action,'accepted':False,
                                     'generation_error':str(error)})
                    continue
            actions.append(action)
            observed=assess(candidate)
            prior_material={f['issue'] for f in result['findings'] if f['severity'] in ('material','critical')}
            new_material={f['issue'] for f in observed['findings'] if f['severity'] in ('material','critical')}
            accepted=rank(observed)<rank(result) and new_material<=prior_material
            attempts.append({'attempt':i+1,'action':action,'pcm_sha256':hashlib.sha256(candidate).hexdigest(),
                             'observed_after':observed,'accepted':accepted})
            if accepted:
                clip,result=candidate,observed
        if not any(f['severity'] in ('material','critical') for f in result['findings']):
            stop='no_actionable_findings'
        elif self.acoustic_required_for_retakes and not self.actionable(result):
            stop='retained_without_corroborating_acoustic_evidence'
        elif not synthesize:
            stop='approved_audio_preserved'
        elif stop=='unit_attempt_limit' and not any(a['accepted'] for a in attempts):
            stop='no_improving_retake_within_budget'
        unusable=result['signal']['invalid'] or result['signal']['active_ms']<65
        loudness=result['signal'].get('rms_dbfs')
        if self.previous_loudness is not None and loudness is not None and abs(loudness-self.previous_loudness)>10:
            result['findings'].append(finding('loudness_transition','SUSPECTED','material','adjacent_pcm',
                {'previous_dbfs':self.previous_loudness,'current_dbfs':loudness},'inspect_delivery_continuity'))
        self.previous_loudness=loudness
        remaining={f['issue'] for f in result['findings']}
        for f in initial['findings']:
            # Preserve the initial assessment and link its later disposition explicitly.
            f['verification_after_correction']='unresolved' if f['issue'] in remaining else 'not_reobserved'
        terms=[]
        recognized=' '.join(r['text'] for r in (result['asr'] or [])).casefold()
        for span in unit.get('spans',[]):
            if not (span.get('category') and span['language'] in ('en','la') and lang=='vi'):
                continue
            raw=span['raw'].strip()
            if not raw:
                continue
            observed=bool(re.search(r'(?<!\w)'+re.escape(raw.casefold())+r'(?!\w)',recognized))
            terms.append({'text':raw,'category':span['category'],'intended_language':span['language'],
                          'source_interval':[span.get('start'),span.get('end')],
                          'asr_lexical_evidence':'corroborated' if observed else 'unconfirmed',
                          'pronunciation_status':'NOT_ASSESSABLE'})
        self.records.append({'unit':unit['id'],'context':context or {},'expected_text':text,
                             'expected_synthesis':expected,'expected_values':numeric(canonical(expected,lang)),
                             'expected_language':lang,'expected_spans':unit.get('spans',[]),
                             'previous_unit':self.records[-1]['unit'] if self.records else None,
                             'original_pcm_sha256':original,'final_pcm_sha256':hashlib.sha256(clip).hexdigest(),
                             'initial':initial,'attempts':attempts,'final':result,'optimization_stop':stop,
                             'multilingual_terms':terms})
        if unusable:
            raise ValueError(f'Speech unit {unit.get("id")}: unusable audio remains after bounded correction.')
        return clip

    def receipt(self):
        outcome=reviewer_outcome(self.records)
        multilanguage=any(r['multilingual_terms'] for r in self.records)
        if multilanguage and outcome=='AUTOMATED_QA_PASSED':
            outcome='PARTIALLY_VERIFIED'
        return {'schema':1,'outcome':outcome,'engine':METHOD,
                'mode':'local_asr_and_pcm' if any(r['final']['asr'] is not None for r in self.records) else 'local_pcm_only',
                'asr_model':speech_asr.MODEL if any(r['final']['asr'] is not None for r in self.records) else None,
                'asr_unavailable_reason':self.decoder.unavailable_reason,'limits':list(RECOGNITION_LIMITS),
                'subjective_status':'NOT_ASSESSABLE','attempt_limit':MAX_RETAKES,'units':self.records,
                'multilingual_acoustic_validation':'NOT_ASSESSABLE' if multilanguage else 'not_applicable',
                'speaker_identity_status':'NOT_ASSESSABLE',
                'retake_policy':('keep_without_acoustic_evidence' if self.acoustic_required_for_retakes
                                 else 'review_all_material_findings'),
                'optimization_budget':{'track_attempt_limit':TRACK_RETAKES,
                    'elapsed_seconds_limit':OPTIMIZATION_SECONDS,'used_attempts':self.track_attempts}}
