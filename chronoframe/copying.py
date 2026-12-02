# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy a file and verify sha256.

Nothing that already existed is overwritten or deleted. The only unlink is a
temporary ``.chronoframe-partial-*`` file this call created, or a rollback of a
file this call created with O_EXCL after verification failed.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import hmac
import logging
import os
import secrets
import stat
import sys
from pathlib import Path

logger = logging.getLogger("chronoframe")

PARTIAL_PREFIX = ".chronoframe-partial-"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_LINK_UNSUPPORTED = {errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV}


def hashes_equal(left: str, right: str) -> bool:
    if len(left) != len(right):
        return False
    return hmac.compare_digest(left.lower(), right.lower())


def hash_file(path: Path) -> str:
    """sha256 of a regular file. Symlinks are not followed."""
    fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    try:
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def safe_copy(src: Path, dst: Path, expected_sha256: str) -> None:
    """Copy ``src`` to ``dst`` and require the destination sha256 to match.

    ``dst`` must not already exist. The bytes land in a partial file, are
    hashed, and only then become ``dst`` via a hard link (or an exclusive
    create on filesystems without links).
    """
    expected = expected_sha256.lower()
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise ValueError("expected sha256 must be 64 hex characters")
    parent = dst.parent
    if parent.is_symlink() or not parent.is_dir():
        raise NotADirectoryError(parent)
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(dst)

    tmp = parent / f"{PARTIAL_PREFIX}{os.getpid()}-{secrets.token_hex(8)}"
    if tmp.parent != parent or not tmp.name.startswith(PARTIAL_PREFIX):
        raise RuntimeError("refusing to build an unsafe temporary path")

    src_fd = os.open(src, os.O_RDONLY | _NOFOLLOW)
    tmp_fd = -1
    try:
        tmp_fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        digest = hashlib.sha256()
        while True:
            chunk = os.read(src_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            _write_all(tmp_fd, chunk)
        os.fsync(tmp_fd)
    except Exception:
        if tmp_fd >= 0:
            os.close(tmp_fd)
            tmp_fd = -1
        discard_partial(tmp)
        raise
    finally:
        os.close(src_fd)
        if tmp_fd >= 0:
            os.close(tmp_fd)

    written = digest.hexdigest()
    if not hashes_equal(written, expected) or not hashes_equal(hash_file(tmp), expected):
        discard_partial(tmp)
        raise RuntimeError("copy verification failed")

    try:
        try:
            os.link(tmp, dst)
        except FileExistsError:
            raise
        except OSError as exc:
            if exc.errno not in _LINK_UNSUPPORTED:
                raise
            # The temp file is already complete and fsynced. Publish it by rename
            # so a crash cannot leave a short file at the official name.
            _rename_exclusive(tmp, dst)
    except Exception:
        discard_partial(tmp)
        raise
    try:
        discard_partial(tmp)
    except OSError as exc:
        # The destination is already published. Leaving a partial behind is safer
        # than reporting the copy as failed.
        logger.warning("could not remove partial %s: %s", tmp, exc)
    if not hashes_equal(hash_file(dst), expected):
        # The published file was created by this call, but deleting a final
        # name is intentionally not done here. The caller records a failure
        # and a later run will refuse to overwrite it.
        raise RuntimeError("destination hash mismatch after copy")
    _fsync_dir(parent)


def discard_partial(path: Path) -> None:
    """Unlink a partial this process created. Refuses any other name."""
    if not path.name.startswith(PARTIAL_PREFIX):
        raise RuntimeError(f"refusing to delete {path.name}")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"refusing to delete non-regular partial {path.name}")
    os.unlink(path)


def _rename_exclusive(src: Path, dst: Path) -> None:
    """Move ``src`` onto ``dst`` only when ``dst`` does not exist.

    ``os.rename`` replaces an existing file. Linux ``renameat2(RENAME_NOREPLACE)``
    and macOS ``renamex_np(RENAME_EXCL)`` do not.
    """
    if dst.is_symlink() or dst.exists():
        raise FileExistsError(dst)
    src_b = os.fsencode(src)
    dst_b = os.fsencode(dst)
    if sys.platform.startswith("linux"):
        _renameat2(src_b, dst_b, flags=1)  # RENAME_NOREPLACE
        return
    if sys.platform == "darwin":
        _renamex_np(src_b, dst_b, flags=0x4)  # RENAME_EXCL
        return
    raise OSError(errno.ENOTSUP, "exclusive rename is not available on this platform")


def _renameat2(src: bytes, dst: bytes, flags: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise OSError(errno.ENOTSUP, "renameat2 is not available")
    at_fdcwd = -100
    result = libc.renameat2(at_fdcwd, src, at_fdcwd, dst, flags)
    if result == 0:
        return
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        raise FileExistsError(os.fsdecode(dst))
    raise OSError(err, os.strerror(err), os.fsdecode(dst))


def _renamex_np(src: bytes, dst: bytes, flags: int) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renamex_np"):
        raise OSError(errno.ENOTSUP, "renamex_np is not available")
    result = libc.renamex_np(src, dst, flags)
    if result == 0:
        return
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        raise FileExistsError(os.fsdecode(dst))
    raise OSError(err, os.strerror(err), os.fsdecode(dst))


def _write_all(fd: int, chunk: bytes) -> None:
    view = memoryview(chunk)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
