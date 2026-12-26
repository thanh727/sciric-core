"""Prepare Test2Speak clips for APS's existing recorded-audio execution path."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile


def test2speak(delivery, checkout, voice, out, *, track_language, speed=.98,
               allow_network=False, pronunciation=None, include_appendix=False):
    import narration
    import presenter

    root, delivery, out = Path(checkout).resolve(), Path(delivery).resolve(), Path(out).resolve()
    python = root / '.venv/bin/python'
    if not (root / 'core/kokoro_engine.py').is_file() or not python.is_file():
        raise ValueError('Choose an installed Test2Speak checkout with its existing .venv.')
    if out.exists():
        raise ValueError('Use a new voice clip folder.')
    if not .5 <= speed <= 2:
        raise ValueError('Voice speed must be between 0.5 and 2.')
    online = voice.startswith('edge_')
    if online and not allow_network:
        raise ValueError('This Test2Speak voice sends spoken text to Microsoft. Use an offline voice or explicitly authorize that transfer.')
    presenter.check_delivery(delivery)
    manifest = delivery / 'presenter.json'
    script_hash = presenter.sha(manifest)
    report = presenter.read_validated_manifest(narration.read(manifest))
    chunk_chars = 135
    approvals = pronunciation or {}
    if not isinstance(approvals, dict) or any(not k.strip() or not isinstance(v, str) or not v.strip()
                                               for k, v in approvals.items()):
        raise ValueError('Pronunciation substitutions must be nonempty literal strings.')
    language = report['brief']['language']
    deck_key = 'final_progressive_sha256' if report.get('final_progressive_sha256') else 'final_deck_sha256'
    clips, jobs = {}, []
    for slide in report['slides']:
        if slide['section'] == 'appendix' and not include_appendix:
            continue
        for number, segment in enumerate(slide['segments'], 1):
            for j, text in enumerate(narration.chunks(segment['speech'], chunk_chars), 1):
                key = f'{slide["slide"]}.{number}.{j}'
                path = key + ('.mp3' if online else '.wav')
                clips[key] = {'path': path, 'text_sha256': narration.text_hash(text)}
                jobs.append({'path': path, 'text': narration.spoken_text(text, approvals)})
    config = {'presenter_sha256': script_hash, 'deck_sha256': report[deck_key], 'include_appendix': include_appendix,
              'voice': {'provider': 'recorded', 'name': voice, 'language': language, 'track_language': track_language,
                        'origin': 'test2speak-microsoft-neural' if online else 'test2speak-kokoro-local',
                        'chunk_chars': chunk_chars, 'clips': clips}}
    narration.resolve_voice(config, report['brief'])
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / 'voice'
        stage.mkdir()
        worker_input = json.dumps({'voice': voice, 'speed': speed, 'language': language, 'jobs': jobs,
                                   'allow_network': allow_network}, ensure_ascii=False)
        subprocess.run([str(python), '-B', str(Path(__file__).resolve()), str(root), str(stage)],
                       input=worker_input, text=True, stdout=subprocess.DEVNULL, check=True, timeout=3600)
        for record in clips.values():
            path = stage / record['path']
            if not path.is_file() or path.stat().st_size < 1000:
                raise ValueError('Test2Speak returned an empty or truncated clip.')
            record['sha256'] = presenter.sha(path)
        if presenter.sha(manifest) != script_hash:
            raise ValueError('The Presenter Script changed while preparing voice clips.')
        narration.save(stage / 'execution.json', config)
        if out.exists():
            raise ValueError('The voice output appeared while preparing clips.')
        stage.rename(out)
    return {'status': 'voice_clips_prepared', 'clips': len(clips), 'language': language,
            'origin': config['voice']['origin'], 'execution': str(out / 'execution.json')}


def worker(checkout, stage, config):
    """Run the original engines in Test2Speak's Python environment."""
    sys.path.insert(0, checkout)
    voice, language, speed = config['voice'], config['language'].lower(), config['speed']
    if voice.startswith('edge_'):
        if not config.get('allow_network'):
            raise ValueError('Online voice requires explicit authorization.')
        from core.edge_engine import EDGE_VOICES, EdgeEngine
        info = EDGE_VOICES.get(voice.removeprefix('edge_'), {})
        locale = info.get('locale') or '-'.join(info.get('id', '').split('-')[:2])
        if locale.lower() != language:
            raise ValueError('The selected Microsoft voice does not match the Presenter Script locale.')
        engine = EdgeEngine.get_instance()
        for job in config['jobs']:
            engine.synthesize_to_file(job['text'], stage / job['path'], voice_key=voice, speed=speed)
    else:
        from core.kokoro_engine import KOKORO_VOICES, KokoroEngine
        from core.voice_presets import VIETNAMESE_BLENDS
        import soundfile
        if language not in ('vi', 'vi-vn') or voice not in KOKORO_VOICES and voice not in VIETNAMESE_BLENDS:
            raise ValueError('Select an installed Vietnamese Test2Speak Kokoro voice for a Vietnamese script.')
        engine = KokoroEngine.get_instance()
        for job in config['jobs']:
            waveform, sample_rate = engine.synthesize(job['text'], voice=voice, speed=speed)
            soundfile.write(stage / job['path'], waveform, sample_rate)


if __name__ == '__main__':
    worker(sys.argv[1], Path(sys.argv[2]), json.load(sys.stdin))
