"""Managed, independent local audio transcription for the speech reviewer."""
from hashlib import file_digest
from importlib.metadata import version
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import urlopen

HERE = Path(__file__).parent
DEFAULT_CACHE = Path.home()/'.local/share/aps/speech-review'
PIN = '5359861c739e955e79d9a303bcbc70fb988958b1'
MODEL = {'file':'ggml-base.bin','revision':PIN,'bytes':147951465,
         'sha256':'60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe',
         'source':f'https://huggingface.co/ggerganov/whisper.cpp/resolve/{PIN}/ggml-base.bin',
         'license':'MIT','runtime':'pywhispercpp==1.5.1','languages':['en','vi']}


def details(cache):
    return {**MODEL,'runtime_download_budget_bytes':20_000_000,
            'recommended_free_disk_bytes':500_000_000,'recommended_free_memory_bytes':1_000_000_000,
            'transfer':'Public dependencies and model only; no script or audio transfer.',
            'ready':(Path(cache)/'runtime/bin/python').is_file() and (Path(cache)/MODEL['file']).is_file()}


def verified_model(path):
    p=Path(path)
    if not p.is_file() or p.stat().st_size!=MODEL['bytes']:
        raise ValueError('The pinned speech-review model is missing or incomplete.')
    with p.open('rb') as stream:
        if file_digest(stream,'sha256').hexdigest()!=MODEL['sha256']:
            raise ValueError('The speech-review model fingerprint does not match.')


def provision(cache, approved=False):
    root=Path(cache).resolve()
    if details(root)['ready']:
        verified_model(root/MODEL['file'])
        return details(root)
    if not approved:
        raise ValueError('Authorize the one-time speech-review download. '+json.dumps(details(root)))
    if root.exists():
        raise ValueError('The speech-review cache is incomplete. Select a new cache or repair it first.')
    root.parent.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(root.parent).free<details(root)['recommended_free_disk_bytes']:
        raise ValueError('Not enough disk space to provision local speech review.')
    with tempfile.TemporaryDirectory(dir=root.parent,prefix='.prepare-asr-') as tmp:
        stage=Path(tmp)/'review'
        stage.mkdir()
        runtime=stage/'runtime'
        subprocess.run([sys.executable,'-m','venv',str(runtime)],timeout=120,check=True)
        subprocess.run([str(runtime/'bin/python'),'-m','pip','--isolated','--disable-pip-version-check','install',
                        '--quiet','--no-input','--only-binary=:all:','--index-url','https://pypi.org/simple',
                        '-r',str(HERE/'requirements-speech-review.lock')],timeout=600,check=True)
        with urlopen(MODEL['source']+'?download=true',timeout=120) as source, (stage/MODEL['file']).open('wb') as f:
            shutil.copyfileobj(source,f)
        verified_model(stage/MODEL['file'])
        stage.rename(root)
    return details(root)


def worker(path):
    from contextlib import redirect_stdout
    from math import isfinite
    channel=sys.stdout
    sys.path.insert(0,str(HERE))
    from speech_backend import synthesis_guard
    synthesis_guard()
    with redirect_stdout(sys.stderr):
        import numpy as np
        from pywhispercpp.model import Model
        if version('pywhispercpp')!='1.5.1':
            raise ValueError('Use the pinned local speech-review runtime.')
        model=Model(str(Path(path).resolve()),context_params={'use_gpu':False},n_threads=4,no_context=True,
                    print_realtime=False,print_progress=False,print_timestamps=False,redirect_whispercpp_logs_to=None)
    print('{"status":"ready"}',file=channel,flush=True)
    for line in sys.stdin:
        try:
            cmd=json.loads(line)
            audio=np.fromfile(cmd['pcm'],dtype='<i2').astype(np.float32)/32768
            n=len(audio)//3
            # APS emits 48 kHz mono. A short low-pass average precedes 3:1 decimation.
            audio=audio[:n*3].reshape(-1,3).mean(axis=1)
            with redirect_stdout(sys.stderr):
                rows=model.transcribe(audio, language=cmd['language'], no_context=True,
                                      temperature=cmd.get('temperature',0.0), temperature_inc=0.0,
                                      extract_probability=True)
            output={'status':'ok','segments':[{'text':r.text,'start':r.t0/100,'end':r.t1/100,
                               'confidence':round(r.probability,4) if isfinite(r.probability) else None} for r in rows]}
        except Exception as error:
            output={'status':'error','message':str(error)}
        print(json.dumps(output,ensure_ascii=False),file=channel,flush=True)


if __name__=='__main__':
    worker(sys.argv[1])
