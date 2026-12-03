"""Exclusive inter-process lock on an open file descriptor (stdlib only).

Used by the L4 single-use replay ledger (:mod:`celia_runtime.permissions`) and
by the Security Intelligence remediation audit log, so that read-validate-append
sequences on those files are atomic across processes.

* POSIX: ``fcntl.flock(LOCK_EX)``. Advisory: it serialises every writer that
  uses this helper; it cannot stop a process that writes the file directly
  (the hash chains on those files detect such edits instead).
* Windows: a ``msvcrt`` byte-range lock on one byte far beyond any real file
  size, so the (mandatory) range lock never overlaps file data.
"""

from __future__ import annotations

import os
import time

#: Byte offset of the Windows lock region (far beyond any real ledger/log size).
_WIN_LOCK_OFFSET = 1 << 40
DEFAULT_TIMEOUT_S = 60.0


def lock_fd(fd: int, timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
    """Block until ``fd`` is exclusively locked; raise ``TimeoutError`` after ``timeout_s``."""
    if os.name == "nt":
        import msvcrt

        deadline = time.monotonic() + timeout_s
        while True:
            os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for an inter-process file lock") from None
                time.sleep(0.005)
    else:
        import fcntl

        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out waiting for an inter-process file lock") from None
                time.sleep(0.002)


def unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def read_all(fd: int) -> bytes:
    """Read the whole file from offset 0 (independent of ``O_APPEND``)."""
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
