"""Small filesystem predicates shared by Store host-boundary adapters."""

from __future__ import annotations

import os
import stat
from os import PathLike


def is_file_no_follow(path: str | PathLike[str]) -> bool:
    """Return whether *path* names a regular file without following symlinks.

    ``Path.is_file(follow_symlinks=False)`` is only available on newer Python
    releases. ``os.stat(..., follow_symlinks=False)`` provides the same
    no-follow check on the supported Python runtimes used by Store.
    """

    try:
        return stat.S_ISREG(os.stat(path, follow_symlinks=False).st_mode)
    except OSError:
        return False


if os.name != "nt":
    import fcntl

    def open_no_follow(path, flags, mode=0o600):
        return os.open(path, flags | os.O_NOFOLLOW, mode)

    def lock_file(fd, *, exclusive, nonblocking=False):
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, mode | (fcntl.LOCK_NB if nonblocking else 0))

    def unlock_file(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
else:
    import ctypes as ct
    import msvcrt
    from ctypes import wintypes as win

    _kernel = ct.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateFileW
    _create.argtypes = (win.LPCWSTR, win.DWORD, win.DWORD, win.LPVOID,
                        win.DWORD, win.DWORD, win.HANDLE)
    _create.restype = win.HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = (win.HANDLE,)
    _close.restype = win.BOOL

    class _Overlapped(ct.Structure):
        _fields_ = [("internal", ct.c_size_t), ("high", ct.c_size_t),
                    ("offset", win.DWORD), ("offset_high", win.DWORD),
                    ("event", win.HANDLE)]

    _lock = _kernel.LockFileEx
    _lock.argtypes = (win.HANDLE, win.DWORD, win.DWORD, win.DWORD,
                      win.DWORD, ct.POINTER(_Overlapped))
    _lock.restype = win.BOOL
    _unlock = _kernel.UnlockFileEx
    _unlock.argtypes = (win.HANDLE, win.DWORD, win.DWORD, win.DWORD, ct.POINTER(_Overlapped))
    _unlock.restype = win.BOOL
    _info = _kernel.GetFileInformationByHandleEx
    _info.argtypes = (win.HANDLE, ct.c_int, win.LPVOID, win.DWORD)
    _info.restype = win.BOOL

    def open_no_follow(path, flags, mode=0o600):
        # OPEN_REPARSE_POINT, then inspect the opened handle (FileAttributeTagInfo).
        # Deny delete sharing so another process cannot replace the guard.
        if flags & ~(os.O_RDONLY | os.O_RDWR | os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND):
            raise ValueError("unsupported Store open flags")
        access = 0x40000000 if flags & os.O_WRONLY else 0x80000000
        if flags & os.O_RDWR:
            access |= 0x40000000
        # CREATE_NEW, OPEN_ALWAYS or OPEN_EXISTING.
        disposition = 1 if flags & os.O_EXCL else (4 if flags & os.O_CREAT else 3)
        handle = _create(os.fspath(path), access, 3, None,
                         disposition, 0x00200000, None)
        if handle == win.HANDLE(-1).value:
            raise ct.WinError(ct.get_last_error())
        try:
            attrs = (win.DWORD * 2)()
            if not _info(handle, 9, attrs, ct.sizeof(attrs)):
                raise ct.WinError(ct.get_last_error())
            if attrs[0] & (0x400 | 0x10):
                raise OSError("Store guard cannot be a reparse point or directory")
            return msvcrt.open_osfhandle(handle, (flags & (os.O_RDWR | os.O_WRONLY | os.O_APPEND)) | os.O_BINARY)
        except BaseException:
            _close(handle)
            raise

    def lock_file(fd, *, exclusive, nonblocking=False):
        # Windows range locks are mandatory. Coordinate beyond the metadata
        # bytes so an independent integrity read can still inspect the file.
        pos = _Overlapped(offset_high=1)
        flags = (2 if exclusive else 0) | (1 if nonblocking else 0)
        if not _lock(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ct.byref(pos)):
            code = ct.get_last_error()
            if code == 33:
                raise BlockingIOError("Store guard is busy")
            raise ct.WinError(code)

    def unlock_file(fd):
        pos = _Overlapped(offset_high=1)
        if not _unlock(msvcrt.get_osfhandle(fd), 0, 1, 0, ct.byref(pos)):
            raise ct.WinError(ct.get_last_error())
