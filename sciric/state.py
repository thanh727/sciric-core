"""Atomic state files shared by the command-line entry points."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

from .contracts import sha256


def state_root():
    return Path(os.environ.get("SCIRIC_STATE", Path.home() / ".local/share/sciric-open-beta")).expanduser().resolve()


@contextmanager
def locked(root, *, nonblocking=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(directory).st_uid != os.getuid():
            raise ValueError("SciRIC state directory belongs to another user")
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            fd = os.open(".lock", flags, dir_fd=directory)
        except FileNotFoundError:
            try:
                fd = os.open(".lock", flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            except FileExistsError:
                fd = os.open(".lock", flags, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ValueError("invalid SciRIC state lock")
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
            yield
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def release_pointer(root):
    path = root / "release.json"
    if not path.exists():
        return {"active": None, "previous": None}
    data = json.loads(path.read_text())
    if (type(data) is not dict or not {"active", "previous"} <= data.keys()
            or any(value is not None and not sha256(value) for value in data.values())):
        raise ValueError("invalid release pointer")
    return data


def require_active_release(root, release):
    """Call while holding the handoff lock for installed routing."""
    if release.parent != root / "releases":
        return   # Running directly from a source checkout.
    pointer = release_pointer(root)
    if (pointer["active"] != release.name or pointer.get("pending") is not None
            or (root / "native-transition.json").exists()):
        raise ValueError("the SciRIC release changed or is being repaired; retry with the active launcher")


def put_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
