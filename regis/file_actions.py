"""Single regular files. Never replace a destination, including a dangling link."""

import ctypes
import hashlib
import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path


def location(value):
    path = Path(value)
    if (not path.is_absolute() or not path.name or not value.isprintable()
            or any(p.startswith(".") for p in path.parts)
            or path.parent.resolve(strict=True) != path.parent):
        raise ValueError("Use an absolute, visible path without symbolic links")
    return path


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _directory(info):
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o002):
        raise ValueError("Choose personal directories that are not writable by everyone")
    return [info.st_dev, info.st_ino]


def preview(action):
    source = location(action["source"])
    dest = location(action["destination"])
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Only regular personal files without other hard links can be moved")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise ValueError("The file must belong to this account")
    if os.path.lexists(dest):
        raise ValueError("Destination already exists")
    parent = dest.parent.stat()
    return {"file": identity(info), "source_directory": _directory(source.parent.stat()),
            "destination_directory": _directory(parent),
            "cross_device": info.st_dev != parent.st_dev}


def _rename(source, destination):
    if sys.platform == "win32":
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise ValueError("Atomic no-overwrite moves are unavailable")
    # AT_FDCWD, RENAME_NOREPLACE. A check followed by plain rename races.
    if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _sync_directory(directory):
    if os.name == "posix":
        fd = os.open(directory, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _copy(source, staging, expected, check):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as original:
        info = os.fstat(original.fileno())
        if identity(info) != expected:
            raise ValueError("Source changed")
        if os.name == "posix" and os.listxattr(original.fileno()):
            raise ValueError("Cross-device moves of files with extended attributes are unsupported")
        with open(staging, "xb+", opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
            digest = hashlib.sha256()
            while chunk := original.read(1024 * 1024):
                check()
                output.write(chunk)
                digest.update(chunk)
            output.flush()
            output.seek(0)
            if hashlib.file_digest(output, "sha256").digest() != digest.digest():
                raise ValueError("Copy verification failed")
            if os.name == "posix":
                os.fchmod(output.fileno(), info.st_mode & 0o777)
                os.utime(output.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
            os.fsync(output.fileno())
            return identity(os.fstat(output.fileno()))


def _pin(stack, path, expected):
    if sys.platform != "linux":
        return path
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    if _directory(os.fstat(fd)) != expected:
        raise ValueError("Directory changed since review")
    return Path("/proc/self/fd") / str(fd) / path.name


def move(action, expected, staging, check):
    if preview(action) != expected:
        raise ValueError("File or directory changed since review")
    with ExitStack() as stack:
        source = _pin(stack, location(action["source"]), expected["source_directory"])
        dest = _pin(stack, location(action["destination"]), expected["destination_directory"])
        return _move(action, source, dest, expected, staging, check)


def _move(action, source, destination, expected, staging, check):
    check()
    if identity(source.lstat()) != expected["file"]:
        raise ValueError("Source changed since review")
    if expected["cross_device"]:
        if not staging or Path(staging).name != staging or not staging.startswith(".regis-"):
            raise ValueError("Invalid staging path")
        staging = destination.parent / staging
        if os.path.lexists(staging):
            raise ValueError("Staging file already exists")
        copied = _copy(source, staging, expected["file"], check)
        check()
        if preview(action) != expected or identity(staging.lstat()) != copied:
            raise ValueError("File changed during copy")
        _rename(staging, destination)
        _sync_directory(destination.parent)
        check()
        if (identity(destination.lstat())[:4] != copied[:4]
                or identity(source.lstat()) != expected["file"]):
            raise ValueError("File changed. Check both locations before retrying.")
        # If another process replaced the source between check and rename,
        # preserve it instead of unlinking an unrelated file.
        backup = source.parent / staging.name
        _rename(source, backup)
        if identity(backup.lstat())[:4] != expected["file"][:4]:
            _rename(backup, source)
            raise ValueError("Source changed. Check both locations.")
        backup.unlink()
    else:
        _rename(source, destination)
        _sync_directory(destination.parent)
        if identity(destination.lstat())[:4] != expected["file"][:4]:
            raise ValueError("File changed during move. Inspect the destination.")
    _sync_directory(source.parent)
    return identity(destination.lstat())
