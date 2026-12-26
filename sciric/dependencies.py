"""Provision public application dependencies in private, isolated directories."""
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys

PYTHON_MODULES = "import matplotlib, pptx, PIL, lxml, numpy"
HOST_TOOLS = ("codex", "node", "npm", "ffmpeg", "ffprobe")


def provision(root, release):
    directory = release / "dependencies"
    python_lock = directory / "python.lock"
    node_lock = directory / "package-lock.json"
    if not python_lock.is_file():
        return None
    missing = [tool for tool in HOST_TOOLS if shutil.which(tool) is None]
    if missing:
        raise ValueError(f"install required Mac host tools before SciRIC: {', '.join(missing)}")
    tag = f"{sys.implementation.cache_tag}-{os.uname().machine}"
    identity = sha256(python_lock.read_bytes() + node_lock.read_bytes() + tag.encode()).hexdigest()
    setup = root / "dependencies" / identity
    setup.mkdir(parents=True, mode=0o700, exist_ok=True)
    binary = setup / "python/bin/python3"
    nodes = setup / "node"
    ready = setup / "ready"
    isolated = os.environ.copy()
    for key in tuple(isolated):
        if key.startswith(("PIP_", "PYTHON", "NPM_CONFIG_", "npm_config_")):
            isolated.pop(key)
    isolated["MPLCONFIGDIR"] = str(setup / "matplotlib")
    for kind in ("user", "global"):
        config = setup / f"npm-{kind}.rc"
        config.touch(mode=0o600)
        isolated[f"NPM_CONFIG_{kind.upper()}CONFIG"] = str(config)
    isolated["NPM_CONFIG_CACHE"] = str(setup / "npm-cache")

    def run(*args, timeout=120):
        outcome = subprocess.run(args, env=isolated, text=True, capture_output=True,
                                 timeout=timeout)
        if outcome.returncode:
            raise ValueError(f"dependency command failed ({Path(args[0]).name}): {outcome.stderr[-1000:].strip()}")

    if not ready.is_file():
        run(sys.executable, "-I", "-m", "venv", str(setup / "python"))
        run(str(binary), "-Im", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple",
            "--disable-pip-version-check", "--no-input", "--only-binary=:all:",
            "-r", str(python_lock), timeout=300)
        nodes.mkdir(exist_ok=True)
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(directory / name, nodes / name)
        run("npm", "ci", "--prefix", str(nodes), "--ignore-scripts", "--no-audit", "--no-fund",
            "--registry=https://registry.npmjs.org")
    run(str(binary), "-Is", "-c", PYTHON_MODULES)
    run("node", "-e", "require(process.argv[1])", str(nodes / "node_modules/pptxgenjs"))
    run(str(binary), "-Im", "pip", "check")
    ready.touch()
    return {"python": str(binary), "node_path": str(nodes / "node_modules"),
            "matplotlib_config": isolated["MPLCONFIGDIR"]}
