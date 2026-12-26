"""Native file and lock operations for CRO private state."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat


# Windows CreateFileW flags from the Windows SDK. Older pywin32 builds do
# not expose FILE_FLAG_OPEN_REPARSE_POINT in win32con.
OPEN_REPARSE_POINT = 0x00200000
BACKUP_SEMANTICS = 0x02000000
FILE_READ_ATTRIBUTES = 0x80
WINDOWS_ADMINISTRATORS = "S-1-5-32-544"


def _windows_acl(path=None, fd=None):
    import msvcrt
    import win32api
    import win32con
    import win32security

    flags = win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION
    if fd is None:
        descriptor = win32security.GetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT, flags)
    else:
        descriptor = win32security.GetSecurityInfo(msvcrt.get_osfhandle(fd), win32security.SE_FILE_OBJECT, flags)
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        default_owner = win32security.GetTokenInformation(token, win32security.TokenOwner)
    finally:
        token.Close()
    owner = descriptor.GetSecurityDescriptorOwner()
    acl = descriptor.GetSecurityDescriptorDacl()
    if acl is None or owner is None:
        raise PermissionError("Windows state requires an owner and a discretionary ACL")
    admin_owned = (owner == default_owner
                   and win32security.ConvertSidToStringSid(owner) == WINDOWS_ADMINISTRATORS
                   and win32security.CheckTokenMembership(None, owner))
    if owner != user and not admin_owned:
        raise PermissionError("Windows state owner differs from the current user and active token owner")
    trusted = {win32security.ConvertSidToStringSid(user), "S-1-5-18", WINDOWS_ADMINISTRATORS}
    for index in range(acl.GetAceCount()):
        header, _, *fields = acl.GetAce(index)
        if header[0] == win32security.ACCESS_DENIED_ACE_TYPE:
            continue
        if (header[0] != win32security.ACCESS_ALLOWED_ACE_TYPE or
                win32security.ConvertSidToStringSid(fields[-1]) not in trusted):
            raise PermissionError("Windows state grants access outside the owner and system administrators")


def reject_reparse(path):
    if os.name == "nt":
        path = Path(os.path.abspath(path))
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PermissionError("Windows reparse points are outside CRO private state")


def private_directory(path):
    reject_reparse(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError("expected a real CRO state directory")
    if os.name == "nt":
        _windows_acl(path=path)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("expected an owner-only CRO state directory")
    return path


def private_regular(path, fd=None, *, single_link=True):
    if fd is None:
        reject_reparse(path)
    info = os.fstat(fd) if fd is not None else path.lstat()
    if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
        raise PermissionError("expected a private regular file without hard links")
    if os.name == "nt":
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("expected a real private file")
        _windows_acl(path=path, fd=fd)
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("expected an owner-only regular file")
    return path


def open_regular(path, flags=os.O_RDONLY, mode=0o600):
    if os.name != "nt":
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)

    import msvcrt
    import pywintypes
    import win32con
    import win32file

    reject_reparse(path.parent)
    write = flags & (os.O_RDWR | os.O_WRONLY)
    access = win32con.GENERIC_WRITE if write else 0
    if not flags & os.O_WRONLY:
        access |= win32con.GENERIC_READ
    access |= win32con.READ_CONTROL
    if flags & os.O_CREAT:
        disposition = win32con.CREATE_NEW if flags & os.O_EXCL else win32con.OPEN_ALWAYS
    else:
        disposition = win32con.OPEN_EXISTING
    try:
        handle = win32file.CreateFile(
            str(path), access, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None, disposition, OPEN_REPARSE_POINT, None,
        )
    except pywintypes.error as exc:
        if exc.winerror in (2, 3):
            raise FileNotFoundError(path) from exc
        if exc.winerror in (80, 183):
            raise FileExistsError(path) from exc
        raise OSError("Windows could not open regular file") from exc
    fd = msvcrt.open_osfhandle(handle.Detach(), flags & (os.O_RDONLY | os.O_RDWR | os.O_WRONLY) | os.O_BINARY)
    try:
        flags = win32file.GetFileInformationByHandle(msvcrt.get_osfhandle(fd))[0]
        if not stat.S_ISREG(os.fstat(fd).st_mode) or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("expected a real regular file")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def exclusive_lock(path):
    """A nonblocking kernel lock held for the lifetime of the file descriptor."""
    fd = open_regular(path, os.O_RDWR | os.O_CREAT)
    try:
        private_regular(path, fd)
        if os.name == "nt":
            import errno
            import msvcrt

            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                raise BlockingIOError("CRO lock is already held") from exc
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def hold_windows_directories(path):
    """Pin the directory chain against replacement while opening an input."""
    import pywintypes
    import win32con
    import win32file

    path = Path(os.path.abspath(path))
    with ExitStack() as handles:
        for part in (*reversed(path.parents), path):
            try:
                handle = win32file.CreateFile(
                    str(part), FILE_READ_ATTRIBUTES,
                    win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE, None,
                    win32con.OPEN_EXISTING, OPEN_REPARSE_POINT | BACKUP_SEMANTICS, None,
                )
            except pywintypes.error as exc:
                if exc.winerror in (2, 3):
                    raise FileNotFoundError(part) from exc
                raise OSError("Windows could not pin the input directory") from exc
            handles.callback(handle.Close)
            attrs = win32file.GetFileInformationByHandle(handle)[0]
            if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT or not attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
                raise PermissionError("expected a real directory in the workspace chain")
        yield
