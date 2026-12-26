"""Pinned offline neural runtimes with a small JSON-lines worker protocol."""
from contextlib import redirect_stdout
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import subprocess
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

HERE = Path(__file__).parent

# These symbols are equivalent single-token spellings present in Kokoro's verified vocabulary.
ENGLISH_PHONES = {'tʃ':'ʧ','dʒ':'ʤ','r':'ɹ','g':'ɡ'}


def english_phones(text, convert, symbols):
    phones=convert(text)
    for source,target in ENGLISH_PHONES.items():
        phones=phones.replace(source,target)
    missing=sorted({p for p in phones if p not in symbols and not p.isspace()})
    return (phones,missing)


def models():
    return json.loads((HERE/'speech-models.json').read_text())['models']


def specification(backend):
    try:
        return models()[backend]
    except KeyError as error:
        raise ValueError(f'Unknown APS-SSE backend: {backend}') from error


def check_files(folder, spec):
    if not folder.is_dir():
        raise ValueError(f'Install the verified APS-SSE model at {folder}.')
    for name, info in spec['files'].items():
        path = folder/name
        if not path.is_file() or path.stat().st_size!=info['size']:
            raise ValueError(f'Missing or incomplete model artifact: {name}')
        if not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError(f'Model artifact must stay in the verified cache: {name}')
        with path.open('rb') as stream:
            digest=file_digest(stream,'sha256').hexdigest()
        if digest!=info['sha256']:
            raise ValueError(f'Model artifact fingerprint mismatch: {name}')
    return {name:info['sha256'] for name,info in spec['files'].items()}


def locate(cache, backend):
    spec=specification(backend)
    folder=Path(cache).resolve()/backend/spec['revision']
    return folder,spec,check_files(folder,spec)


def download_terms(backend):
    spec=specification(backend)
    if backend=='vieneu':
        return {'backend':backend,'model_and_voice_download_bytes':292030652,
                'runtime_archive_bytes':45631133,'g2p_wheel_allowance_bytes':70_000_000,
                'recommended_free_bytes':1_000_000_000,'recommended_memory':'4 GB free',
                'license':spec['license'],'terms':spec['upstream_license'],
                'transfer':'Public runtime, model and preset only. All speech inference is offline.'}
    return {'backend':backend,'model_download_bytes':sum(info['size'] for info in spec['files'].values() if 'url' in info),
            'runtime_download_estimate_bytes':80_000_000,'recommended_free_bytes':1_600_000_000,
            'recommended_memory':'4 GB free during inference; Apple Silicon CPU validated',
            'license':spec['license'],'terms':spec['upstream_license'],
            'transfer':'Only public program and model downloads. No Presenter Script or audio transfer.'}


def runtime_ready(cache, spec):
    python=Path(cache)/'runtime/bin/python'
    if not python.is_file():
        return False
    versions = subprocess.run([str(python),'-I','-c',
        'from importlib.metadata import version; import json,sys; print(json.dumps({k:version(k) for k in sys.argv[1:]}))',
        *spec['requirements']],capture_output=True,text=True,timeout=30)
    return versions.returncode==0 and json.loads(versions.stdout)==spec['requirements']


def provision(cache, backend, *, approved=False, source=None):
    cache=Path(cache).resolve()
    spec=specification(backend)
    if backend=='vieneu':
        from speech_vieneu import setup
        return setup(cache,spec,approved=approved,source=source)
    target=cache/backend/spec['revision']
    installed=target.is_dir()
    if installed:
        check_files(target,spec)
    have_runtime=runtime_ready(cache,spec)
    if installed and have_runtime:
        return target
    if not approved and (not have_runtime or source is None):
        raise ValueError('APS-SSE one-time setup requires approval. '+json.dumps(download_terms(backend)))
    cache.mkdir(parents=True,exist_ok=True)
    if not have_runtime:
        runtime=cache/'runtime'
        if runtime.exists():
            raise ValueError('Existing APS-SSE runtime has unexpected dependencies. Preserve it and repair the runtime before synthesis.')
        if shutil.disk_usage(cache).free<download_terms(backend)['recommended_free_bytes']:
            raise ValueError('Not enough local disk space to provision APS-SSE.')
        with tempfile.TemporaryDirectory(dir=cache,prefix='.prepare-runtime-') as temp:
            stage=Path(temp)/'runtime'
            subprocess.run([sys.executable,'-m','venv',str(stage)],check=True,timeout=120)
            subprocess.run([str(stage/'bin/python'),'-m','pip','--isolated','--disable-pip-version-check',
                'install','--quiet','--no-input','--only-binary=:all:','--index-url','https://pypi.org/simple',
                '-r',str(HERE/'requirements-speech.lock')],check=True,timeout=900)
            try:
                stage.rename(runtime)
            except OSError:
                if not runtime_ready(cache,spec):
                    raise
    return prepare(cache,backend,source)


def prepare(cache, backend, source=None):
    """Install an explicit model. Only this setup entry point may fetch public assets."""
    spec=specification(backend)
    dest=Path(cache).resolve()/backend/spec['revision']
    if dest.exists():
        check_files(dest,spec)
        return dest
    dest.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        stage=Path(scratch)/'model'
        for name, entry in spec['files'].items():
            output=stage/name
            output.parent.mkdir(parents=True,exist_ok=True)
            if source is not None:
                shutil.copyfile(Path(source)/name,output)
            elif 'url' in entry:
                # The pinned manifest, not narration content, decides all URLs.
                with urlopen(entry['url']+'?download=true',timeout=120) as response, output.open('wb') as stream:
                    shutil.copyfileobj(response,stream)
            else:
                parent=stage/entry['derived_from']
                expected=spec['files'][entry['derived_from']]['sha256']
                with parent.open('rb') as stream:
                    if file_digest(stream,'sha256').hexdigest()!=expected:
                        raise ValueError('Kokoro source tensor does not match the approved fingerprint.')
                subprocess.run([str(Path(cache)/'runtime/bin/python'),'-I',str(Path(__file__).resolve()),
                                'convert-kokoro',str(parent),str(output)],timeout=120,check=True)
        check_files(stage,spec)
        stage.rename(dest)
    return dest


def synthesis_guard():
    """Deny Python networking and child processes, including unexpected downloads."""
    def audit(event,args):
        if event.startswith('socket.') or event in ('subprocess.Popen','os.system','os.posix_spawn'):
            raise PermissionError('APS-SSE local inference is network and subprocess disabled.')
    sys.addaudithook(audit)


def worker(folder, backend, voice):
    synthesis_guard()
    os.environ['HF_HUB_OFFLINE']='1'
    os.environ['TRANSFORMERS_OFFLINE']='1'
    sys.path.insert(0,str(HERE))
    from speech_language import synthesis_text

    spec=specification(backend)
    for library, expected in spec['requirements'].items():
        if version(library)!=expected:
            raise ValueError(f'APS-SSE requires {library}=={expected} for {backend}.')
    try:
        import numpy as np
        import onnxruntime as ort
        import soundfile as sf
        ort.disable_telemetry_events()
        threads=min(os.cpu_count() or 1,4)
        if backend=='korva':
            from korvatts import TTS
            runner=TTS(assets_dir=folder,device='cpu',auto_download=False,num_threads=threads)
            style=runner.get_voice(voice)
            sample_rate=runner.sample_rate
        else:
            import vig2p
            from sea_g2p import G2P
            options=ort.SessionOptions()
            options.intra_op_num_threads=threads
            options.inter_op_num_threads=1
            runner=ort.InferenceSession(str(folder/'kokoro_vi.onnx'),sess_options=options,
                                        providers=['CPUExecutionProvider'])
            style=np.load(folder/'diem_trinh.npy',allow_pickle=False)
            symbols=json.loads((folder/'config.json').read_text())['vocab']
            english_g2p=G2P()
            sample_rate=24000
    except ImportError as error:
        raise ValueError('Install the pinned APS-SSE runtime independently of APS or Test2Speak.') from error

    def phonemize(unit):
        ordinary=[]
        phonemes=[]
        routing=[]
        for span in unit['spans']:
            override=span.get('entry',{}).get('backends',{}).get('kokoro_ipa')
            if span['language']=='en' and span.get('category') in (
                    'english_scientific_term','english_text','homograph','drug_name','proper_name','gene_or_protein'):
                override,missing=english_phones(span['spoken'],english_g2p.convert,symbols)
                routing.append({'text':span['raw'],'language':'en',
                                'status':'phoneme_input' if not missing else 'front_end_fallback',
                                'unsupported_symbols':missing,'phonemes':override})
                if missing:
                    override=None
            if override:
                if ordinary:
                    phonemes.append(vig2p.phonemize_text(synthesis_text({'spans':ordinary},backend)))
                    ordinary=[]
                phonemes.append(override)
            else:
                ordinary.append(span)
        if ordinary:
            phonemes.append(vig2p.phonemize_text(synthesis_text({'spans':ordinary},backend)))
        return ' '.join(phonemes),routing

    return (runner,style,sample_rate,phonemize if backend=='kokoro' else None)


def serve(backend, folder, voice):
    channel=sys.stdout
    with redirect_stdout(sys.stderr):
        runner,style,sample_rate,phonemize=worker(Path(folder),backend,voice)
        import numpy as np
        import soundfile as sf
        from speech_language import synthesis_text
        if backend=='kokoro':
            symbols=json.loads((Path(folder)/'config.json').read_text())['vocab']
            # This export accepts at most the trained 512 token context.
            limit=510
    def reply(value):
        print(json.dumps(value,ensure_ascii=False),file=channel,flush=True)
    reply({'status':'ready','sample_rate':sample_rate,'machine':platform.machine(),
           'network':'python-audit-denied; local model only'})
    for line in sys.stdin:
        try:
            request=json.loads(line)
            with redirect_stdout(sys.stderr):
                unit=request['unit']
                if backend=='korva':
                    text=synthesis_text(unit,backend)
                    sound,_=runner.synthesize(text,voice=style,lang=unit['language'],
                        total_steps=request['steps'],speed=request['speed'],
                        seed=request['seed'],silence_between_chunks=.12)
                    extra={'backend_segmentation_possible':len(text)>300,'input':'text','language':unit['language'],
                           'intra_sentence_routing':'not_supported_by_public_api'}
                else:
                    phonemes,routing=phonemize(unit)
                    ids=[symbols[p] for p in phonemes if p in symbols]
                    if not 1<=len(ids)<=limit:
                        raise ValueError('Kokoro needs a shorter approved clause within its phoneme context.')
                    sound,_=runner.run(None,{'input_ids':np.array([[0,*ids,0]],dtype=np.int64),
                              'ref_s':style[min(len(phonemes),len(style))-1],
                              'speed':np.array(request['speed'],dtype=np.float32)})
                    extra={'input':'phonemes','phonemes':phonemes,'term_routing':routing,'style_count':1}
                sound=np.asarray(sound,dtype=np.float32).reshape(-1)
                if sound.size<sample_rate//20 or not np.isfinite(sound).all() or not np.any(sound):
                    raise ValueError('Local model returned empty or invalid sound.')
                peak=float(np.max(np.abs(sound)))
                if peak>.999:
                    sound*=np.float32(.98/peak)
                sf.write(request['output'],sound,sample_rate,subtype='PCM_16')
            reply({'status':'ok','samples':sound.size,'source_peak':peak,
                   'peak_protection':peak>.999,**extra})
        except Exception as error:
            reply({'status':'error','message':str(error)})
    # All WAV files and stdout replies are closed or flushed at this point.
    # Native inference libraries can keep background threads alive at Python teardown.
    os._exit(0)


if __name__=='__main__':
    if sys.argv[1]=='convert-kokoro':
        import numpy as np
        # Only the pinned archive may reach this command. Read the raw tensor
        # storage directly and never decode or execute its pickle metadata.
        with ZipFile(sys.argv[2]) as archive:
            storage=archive.getinfo('diem_trinh/data/0')
            if storage.file_size != 510*256*4 or archive.read('diem_trinh/byteorder')!=b'little':
                raise ValueError('The pinned Kokoro tensor layout changed.')
            data=np.frombuffer(archive.read(storage),dtype='<f4').reshape(510,1,256)
        np.save(sys.argv[3],data,allow_pickle=False)
    else:
        serve(*sys.argv[1:])
