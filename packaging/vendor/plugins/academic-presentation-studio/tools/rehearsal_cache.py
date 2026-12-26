"""A workspace-local cache for unchanged rehearsal PCM and video segments."""

from collections import Counter
import hashlib
import json
import platform
import subprocess
import tempfile
from pathlib import Path
from shutil import copyfile

from director import sha


class SegmentCache:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.counts = Counter()
        tools = Path(__file__).parent
        self.engine = {
            'system': platform.platform(),
            'ffmpeg': subprocess.check_output(['ffmpeg', '-version'], text=True, timeout=15).splitlines()[0],
            'implementation': [sha(tools / name) for name in ('narration.py','narrated_media.py')],
        }

    def entry(self, kind, inputs):
        signature = json.dumps([self.engine, kind, inputs], ensure_ascii=False, sort_keys=True)
        key = hashlib.sha256(signature.encode()).hexdigest()
        return self.root / key

    def materialize(self, kind, inputs, destination, create):
        entry = self.entry(kind,inputs)
        data = entry / 'segment'
        proof = entry / 'sha256'
        if data.is_file() and proof.is_file() and sha(data) == proof.read_text().strip():
            copyfile(data, destination)
            if sha(destination) == proof.read_text().strip():
                self.counts[f'{kind}_reused'] += 1
                return
        create(destination)
        self.counts[f'{kind}_rendered'] += 1
        # Invalid entries are bypassed until the project cache is cleared.
        if entry.exists():
            return
        with tempfile.TemporaryDirectory(dir=self.root) as scratch:
            stage = Path(scratch) / 'entry'
            stage.mkdir()
            copyfile(destination, stage / 'segment')
            (stage / 'sha256').write_text(sha(destination)+'\n')
            try:
                stage.rename(entry)
            except OSError:
                if not entry.is_dir():
                    raise
