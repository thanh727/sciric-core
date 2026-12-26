"""Pinned network-denied VieNeu v3 Turbo execution."""
import ctypes
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen

REVISION = '61b85e3d937fbbacb387714180e8182823512523'
CLI = 'audiocpp_cli'
ARCHIVE = 'audio-runtime.tar.gz'
ARCHIVE_URL = ('https://github.com/0xShug0/audio.cpp/releases/download/v0.9.8-mr3-acemusic/'
               'audio-v0.9.8-mr3-acemusic-bin-macos-arm64-metal.tar.gz')
ARCHIVE_HASH = 'b0c976526a46b52b37547b6f21ea81f7af2b467ab7f3a560b7dbc792521c61e7'
G2P_RELEASE = '0.11.0'
G2P_FILES = {'sea_g2p.bin':'4346e690d0711ebc5231e7a42c5c88aaf6e40377e894b4617c018fd81c6f4096',
             'sea_g2p_rs.abi3.so':'ed69faf3516721295578c2d6e3009dcac6e47c0c5be3452f91de5d6c5cb95aec'}
APPROVED = {'backend':'cpu','threads':4,'seed':32158,'text_chunk_size':300,
            'voice':'truc_ly','precision':'bf16','mode':'offline'}


def validate_platform():
    if platform.system()!='Darwin' or platform.machine()!='arm64':
        raise ValueError('The owner-approved VieNeu preset is currently packaged for Apple Silicon macOS.')


def g2p_python(cache):
    return next((p for p in (cache/'runtime/bin/python',cache/'vieneu-runtime/bin/python') if p.is_file()
                 and subprocess.run([str(p),'-I',__file__,'verify-g2p'],timeout=30,
                                    capture_output=True).returncode==0),None)


def setup(cache, spec, *, approved, source):
    from speech_backend import check_files, download_terms
    validate_platform()
    target=cache/'vieneu'/REVISION
    runtime=g2p_python(cache)
    if target.exists():
        check_files(target,spec)
        if runtime:
            return target
    if not approved:
        if source is None or runtime is None:
            raise ValueError('VieNeu one-time setup requires approval. '+json.dumps(download_terms('vieneu')))
    cache.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(cache).free<download_terms('vieneu')['recommended_free_bytes']:
        raise ValueError('Not enough free disk space for VieNeu.')
    if not runtime:
        with tempfile.TemporaryDirectory(dir=cache,prefix='.prepare-vieneu-runtime-') as temp:
            stage=Path(temp)/'runtime'
            subprocess.run([sys.executable,'-m','venv',str(stage)],check=True,timeout=120)
            subprocess.run([str(stage/'bin/python'),'-m','pip','--isolated','--disable-pip-version-check',
                'install','--quiet','--no-input','--no-deps','--only-binary=:all:',
                '--index-url','https://pypi.org/simple','sea-g2p=='+G2P_RELEASE],check=True,timeout=600)
            subprocess.run([str(stage/'bin/python'),'-I',__file__,'verify-g2p'],check=True,timeout=30)
            try:
                stage.rename(cache/'vieneu-runtime')
            except OSError:
                if not g2p_python(cache):
                    raise
    if target.exists():
        check_files(target,spec)
        return target
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent,prefix='.prepare-vieneu-') as temp:
        stage=Path(temp)/'model'
        stage.mkdir()
        binary=stage/CLI
        if source:
            shutil.copyfile(Path(source)/CLI,binary)
        else:
            archive=Path(temp)/ARCHIVE
            with urlopen(ARCHIVE_URL,timeout=180) as response, archive.open('wb') as out:
                shutil.copyfileobj(response,out)
            with archive.open('rb') as stream:
                if file_digest(stream,'sha256').hexdigest()!=ARCHIVE_HASH:
                    raise ValueError('The public audio.cpp release checksum differs.')
            with tarfile.open(archive) as tar:
                member=tar.getmember('./'+CLI)
                if not member.isfile() or member.size!=spec['files'][CLI]['size']:
                    raise ValueError('The checked archive has an invalid VieNeu executable.')
                with tar.extractfile(member) as original, binary.open('wb') as out:
                    shutil.copyfileobj(original,out)
        binary.chmod(0o700)
        for name,entry in spec['files'].items():
            if name==CLI:
                continue
            dest=stage/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            if source:
                shutil.copyfile(Path(source)/name,dest)
            else:
                with urlopen(entry['url']+'?download=true',timeout=180) as response,dest.open('wb') as out:
                    shutil.copyfileobj(response,out)
        check_files(stage,spec)
        try:
            stage.rename(target)
        except OSError:
            check_files(target,spec)
    return target


def network_denied():
    """Sandbox inspection on macOS. A child inherits the parent's denied sockets."""
    library=ctypes.CDLL('/usr/lib/libsandbox.1.dylib')
    check=library.sandbox_check
    check.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int]
    check.restype=ctypes.c_int
    return all(check(os.getpid(),option,0)>0 for option in (b'network-outbound',b'network-inbound'))


def phonemes(python, units):
    request=[unit['synthesis_text'] for unit in units]
    converted=subprocess.run([str(python),'-I',__file__,'phonemize'],input=json.dumps(request,ensure_ascii=False),
                             encoding='utf-8',capture_output=True,timeout=60)
    if converted.returncode:
        raise ValueError('The pinned local SEA G2P phoneme worker failed.')
    phones=json.loads(converted.stdout)
    if len(phones)!=len(units) or any(not isinstance(p,str) or not p.strip() or '\n' in p for p in phones):
        raise ValueError('VieNeu phoneme output did not match the requested utterances.')
    return phones


def batch(folder, python, units, scratch, *, seed=APPROVED['seed']):
    started=time.monotonic()
    pronunciations=phonemes(python, units)
    with tempfile.TemporaryDirectory(dir=scratch,prefix='vieneu-') as temp:
        root=Path(temp)
        inputs=root/'inputs'
        outputs=root/'audio'
        inputs.mkdir(mode=0o700)
        outputs.mkdir(mode=0o700)
        for index,phones in enumerate(pronunciations,1):
            (inputs/f'{index:03d}.txt').write_text(phones,encoding='utf-8')
        command=[str(folder/CLI),'--task','tts','--family','vieneu_v3_turbo','--model',
                 str(folder/'vieneu-v3-turbo-bf16.gguf'),'--backend',APPROVED['backend'],
                 '--threads',str(APPROVED['threads']),'--batch-text-dir',str(inputs),'--out-dir',str(outputs),
                 '--request-option',f'reference_codes_file={folder/"truc_ly/ref_codes.txt"}',
                 '--request-option',f'speaker_embedding_file={folder/"truc_ly/speaker.emb.txt"}',
                 '--seed',str(seed),'--text-chunk-size',str(APPROVED['text_chunk_size'])]
        if not network_denied():
            command=['/usr/bin/sandbox-exec','-p','(version 1)(allow default)(deny network*)',*command]
        result=subprocess.run(command,capture_output=True,timeout=min(2400,60+40*len(units)))
        if result.returncode:
            raise ValueError('Offline VieNeu inference failed. Check the Apple Silicon runtime and sandbox.')
        generated={}
        from narrated_media import pcm
        for index,(unit,phones) in enumerate(zip(units,pronunciations,strict=True),1):
            clip=outputs/f'{index:03d}.wav'
            if not clip.is_file():
                raise ValueError('The VieNeu batch did not produce every approved utterance.')
            audio,length=pcm(clip,root)
            if len(audio)!=length*2:
                raise ValueError('The VieNeu batch returned malformed PCM.')
            generated[unit['id']]=audio,{'phonemes':phones,'seed':seed,'speaker':APPROVED['voice'],
                                        'offline':'macOS network denial'}
        return generated,round(time.monotonic()-started,3)


def local_worker(action):
    from importlib.metadata import version
    sys.path.insert(0,str(Path(__file__).parent))
    from speech_backend import synthesis_guard
    synthesis_guard()
    import sea_g2p
    if version('sea-g2p')!=G2P_RELEASE:
        raise ValueError('Unexpected SEA G2P package version.')
    for name,digest in G2P_FILES.items():
        with Path(sea_g2p.__file__).with_name(name).open('rb') as stream:
            if file_digest(stream,'sha256').hexdigest()!=digest:
                raise ValueError('Unexpected SEA G2P wheel contents.')
    if action=='phonemize':
        converter=sea_g2p.G2P()
        print(json.dumps([converter.convert(t,punc_norm=False) for t in json.load(sys.stdin)],ensure_ascii=False))


if __name__=='__main__':
    local_worker(sys.argv[1])
