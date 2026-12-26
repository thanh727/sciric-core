"""Versioned entrypoints for the bundled CEE and CRO Observe runtimes."""
import os
import sys
from pathlib import Path

from .contracts import digest
from .registry import ROOT, load_json


def launch(state, component, arguments):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex-sciric-open-beta")).expanduser().resolve()
    runtimes = ROOT / "runtime"
    if component == "cee":
        work = Path(os.environ.get("SCIRIC_CEE_STATE", state / "cee"))
        runtime = runtimes / "cee"
        if not (runtime / "cee/__main__.py").is_file():
            raise ValueError("the installed archive does not contain the CEE runtime")
        if arguments[:2] == ["builder", "sign-review"]:
            from .cee_adapter import sign_builder_review
            return sign_builder_review(runtime, work, arguments[2:])
        environment = os.environ | {"PYTHONPATH":str(runtime), "CODEX_HOME":str(home)}
        environment.pop("SCIRIC_CEE_BUNDLED_CRO", None)
        bundle = ROOT / "native/plugins/cro/tools"
        manifest = load_json(ROOT / "release-manifest.json")
        candidates = {name: expected for name, expected in manifest.items()
                      if name.startswith("native/plugins/cro/")}
        if candidates:
            if any((ROOT / name).is_symlink() or digest(ROOT / name) != expected
                   for name, expected in candidates.items()):
                raise ValueError("bundled CRO runtime differs from the installed manifest")
            environment["SCIRIC_CEE_BUNDLED_CRO"] = str(bundle)
        os.execve(sys.executable, [sys.executable, "-B", "-P", "-m", "cee", "--state", str(work),
                                    *arguments], environment)
    if component == "cro-observe":
        script = runtimes / "cro-observe/tools/cro_observe.py"
        if not script.is_file():
            raise ValueError("the installed archive does not contain the CRO Observe runtime")
        work = Path(os.environ.get("CRO_OBSERVE_STATE_DIR", state / "cro-observe"))
        os.execv(sys.executable, [sys.executable, "-B", str(script), "--state", str(work),
                                   "--codex-home", str(home), *arguments])
    raise ValueError("unknown bundled runtime")
