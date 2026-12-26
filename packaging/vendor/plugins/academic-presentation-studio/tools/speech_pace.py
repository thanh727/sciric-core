"""Pitch-preserving post-processing for the approved Vietnamese voice."""
import hashlib
import math
from pathlib import Path

import narrated_media as media

DEFAULT_RATE = .80
INTER_SLIDE_SECONDS = 1.0
METHOD = 'ffmpeg_atempo_pitch_preserving_v1'
IMPLEMENTATION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def validate(voice):
    if 'pace' not in voice:
        return
    value=voice['pace']
    if (voice.get('backend')!='vieneu' or type(value) not in (float,int)
            or not math.isfinite(value) or not .80<=value<=1.0):
        raise ValueError('Set an explicit VieNeu delivery pace from 0.80 to 1.00.')


def planned(voice, unit):
    if voice.get('backend')!='vieneu':
        return None
    if 'pace' in voice:
        return {'rate':voice['pace'],'reason':'explicit delivery pace'}
    return {'rate':DEFAULT_RATE,'reason':'owner-approved fixed pace'}


def stretch(samples,rate,scratch,cache=None):
    if rate==1 or not samples:
        return samples
    raw=scratch/'pace-in.pcm'
    output=scratch/'pace-out.pcm'
    def create(path):
        raw.write_bytes(samples)
        media.ffmpeg('-y','-f','s16le','-ar',media.SAMPLE_RATE,'-ac','1','-i',raw,
                     '-af',f'atempo={rate:.6f}','-f','s16le','-c:a','pcm_s16le',path)
    fields={'pcm_sha256':hashlib.sha256(samples).hexdigest(),'rate':rate,'method':METHOD,
            'implementation':IMPLEMENTATION}
    if cache:
        cache.materialize('pace',fields,output,create)
    else:
        create(output)
    paced=output.read_bytes()
    # Atempo's tail can differ by more than one video frame on short speech units.
    # Allow two frames for filter alignment and continue timing from the measured PCM.
    tolerance=max(2 * media.SAMPLES_PER_FRAME * 2, len(samples) * .03)
    if len(paced)%2 or not paced or abs(len(paced)-len(samples)/rate)>tolerance:
        raise ValueError('Measured output duration is inconsistent with the pitch-preserving pace adjustment.')
    return paced


def frames(samples):
    return (len(samples)//2+media.SAMPLES_PER_FRAME-1)//media.SAMPLES_PER_FRAME


def overlay_interval(start,end,source_start,source_frames,final_frames):
    """Map a native-timing overlay onto this measured, retimed speech unit."""
    a=max(start,source_start)-source_start
    b=min(end,source_start+source_frames)-source_start
    if a>=b or not source_frames:
        return None
    left=min(final_frames-1,round(a*final_frames/source_frames))
    right=min(final_frames,round(b*final_frames/source_frames))
    return left,max(left+1,right)
