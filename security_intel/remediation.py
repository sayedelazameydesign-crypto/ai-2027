"""Remediation write gate — authenticated approval only (P3, inert by default).

Scope, stated honestly:
  * This is a write GATE, not a production remediation workflow. It applies one
    pre-computed file change for one finding, and only after every check below
    passes. There is no auto-apply path, no fix generation, no PR creation.
  * The human decision is NOT taken from a free-form name or a programmatic
    call. It must arrive as a passkey-signed approval assertion produced by the
    EXISTING governed approval path (docs/adr/0006-passkey-approval-signing.md):
    WebAuthn authenticates the human at the approval Worker, which signs
    ``approval_id|action|payload_hash|decision|exp`` with Ed25519. This module
    reuses that path's canonical message and pure-stdlib verifier from
    ``src/executors/governed_executor.py`` — it does not re-implement them.
  * Authority = possession of the passkey enrolled at the Worker whose public
    key the operator configured (``PA_APPROVAL_SIGNING_PUBKEY``, the same
    variable the GovernedExecutor uses). With no key configured, every apply is
    denied. That is the state of this repository today: until the owner deploys
    the Worker and configures its key, remediation writes are impossible.

Checks, in order (each fails closed and is audited):
  1. target path contained in the root and outside ``.git``;
  2. the hash-chained audit log verifies (no audit -> no write);
  3. the assertion: verification key configured, ``action`` equals
     :data:`REMEDIATION_ACTION`, ``payload_hash`` equals the gateway's full-spec
     digest of the exact step (task id + path + finding + content digest),
     ``decision == "grant"``, ``exp`` in the future, Ed25519 signature valid;
  4. ``celia_runtime.PermissionGateway`` approves the APPROVED_WRITE step via a
     digest-bound grant that exists only for the duration of this call;
  5. the approval is consumed single-use in the gateway's existing durable,
     crash-consistent ledger (no parallel approval store). That ledger has its
     OWN inter-process lock (``celia_runtime.permissions``), separate from the
     audit-log lock below: concurrent processes presenting the same signed
     approval consume it exactly once;
  6. under ONE locked audit transaction (serialising all remediation writes
     that share the audit log, across processes): a
     ``remediation.write_intent`` record is appended durably BEFORE the effect
     (no intent record -> no write), and the target must still be exactly the
     version the human approved (``expected_original_sha256``, part of the
     signed payload; ``None`` = must not exist) or the write is refused;
  7. the file is written without following symlinks: every path component
     below the root is opened ``O_NOFOLLOW`` relative to its parent directory
     fd (POSIX), the temp file is created ``O_CREAT|O_EXCL|O_NOFOLLOW`` with an
     unpredictable name and mode 0600, fully written and fsynced, then moved
     over the target with ``os.replace`` relative to the same directory fd. An
     existing target must be a regular file (a symlinked target is refused).
     Platforms without ``dir_fd`` support (Windows) use ``tempfile.mkstemp`` in
     the verified parent plus identity re-checks (see "Residual limits");
  8. durability is confirmed (POSIX: fsync of the parent directory, and of any
     directory created on the way; Windows: ``MoveFileExW`` with
     ``MOVEFILE_WRITE_THROUGH``). If the target was replaced but durability
     cannot be confirmed, the outcome is ``remediation.durability_uncertain``
     and :class:`RemediationDurabilityUncertain` is raised — never ``applied``.
     Any exception raised once the target has (or may have) been replaced
     (including a failed outcome append or audit-session cleanup) is reported
     as :class:`RemediationDurabilityUncertain` — never ``write_failed``;
  9. ``remediation.applied`` / ``remediation.write_failed`` closes the intent.
     An intent with no closing record (crash or audit failure between 6 and 9)
     or a durability-uncertain write is reported by
     :meth:`RemediationGate.interrupted_writes` with its ``new_content_sha256``
     so a human can check which version is on disk.

The audit log itself gets the same protection: no symlink follow, regular
single-link file only, parent directory and log identity pinned (a symlink OR
an ordinary replacement directory is refused), parent fsync on creation, and
an exclusive inter-process lock around every read-verify-append.

The audit log records outcomes only (ids, digests, reasons) — never content.

Residual limits (documented, not solved here):
  * The audit chain and the L4 ledger are SHA-256 hash chains, not signatures.
    They detect accidental or partial edits, but anyone who can rewrite the
    whole file can recompute a consistent chain; a truncation at a record
    boundary is likewise undetectable without an external anchor.
  * On platforms without ``dir_fd`` (Windows) the containment re-checks narrow
    but do not eliminate a race against a local process that can modify the
    target directory concurrently.
  * Windows: a directory created on the way to a new target cannot be fsynced,
    so such a write is reported as durability_uncertain; and the parent fsync
    of a newly created audit log is POSIX-only (NTFS journals that metadata).
  * The inter-process locks are advisory on POSIX (flock): they coordinate
    every writer that uses these classes; they cannot stop an unrelated process
    that writes a file directly (the hash chains detect such edits).
  * Remediation writes are serialised per AUDIT LOG. Two gates configured with
    different audit logs for the same root are not serialised with each other;
    the expected-original digest check still refuses a write whose target
    changed before the check, but the check-to-replace window is then only
    narrowed, not closed. Deploy one audit log per root. Likewise, a process
    that edits the target WITHOUT going through a gate can still race the
    check-to-replace window (advisory locking cannot stop it).
  * The audit-log identity pin lives for the gate's lifetime; a directory or
    log replaced BEFORE a gate starts is indistinguishable from a fresh state
    directory without an external anchor.
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from celia_runtime import (
    EnvironmentKind,
    OperatorGrant,
    PermissionGateway,
    PermissionLevel,
    TaskStep,
    compute_request_digest,
)
from celia_runtime.filelock import lock_fd, read_all, unlock_fd
from celia_runtime.permissions import CONSUME_OK, CONSUME_REPLAY
from kernel2027 import audit_link, canonical_json, sha256_text, utc_now, verify_chain
from kernel2027.audit import GENESIS

from .findings import Finding

#: The action label the approval Worker must sign for a remediation write.
REMEDIATION_ACTION = "security_intel.remediation.write"
#: Same configuration variable as GovernedExecutor (ADR-0006).
APPROVAL_PUBKEY_ENV = "PA_APPROVAL_SIGNING_PUBKEY"

_APPROVAL_ID = re.compile(r"^[A-Za-z0-9_.:\-]{8,128}$")
_EXECUTORS_DIR = Path(__file__).resolve().parent.parent / "src" / "executors"
_governed: Any = None


def _governed_executor() -> Any:
    """Load the existing ADR-0006 verification module (single source of truth)."""
    global _governed
    if _governed is None:
        name = "governed_executor"
        if name in sys.modules:
            _governed = sys.modules[name]
        else:
            path = _EXECUTORS_DIR / "governed_executor.py"
            if not path.is_file():
                raise RuntimeError("governed approval path (src/executors/governed_executor.py) is missing")
            spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise RuntimeError("cannot load governed_executor")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            _governed = module
    return _governed


@dataclass(frozen=True)
class ProposedFix:
    """A proposed change for one finding, plus the digest a human must approve."""

    finding: Finding
    path: str
    new_content: str
    diff_summary: str
    #: SHA-256 of the exact target bytes the human reviewed, or ``None`` when
    #: the fix creates a new file. Bound into the signed payload; the write is
    #: refused if the target no longer matches (no silent lost update).
    expected_original_sha256: str | None

    def __post_init__(self) -> None:
        exp = self.expected_original_sha256
        if exp is not None and (not isinstance(exp, str) or re.fullmatch(r"[0-9a-f]{64}", exp) is None):
            raise ValueError("expected_original_sha256 must be a lowercase SHA-256 hex digest or None")

    @property
    def request_digest(self) -> str:
        material = {
            "path": self.path,
            "finding_id": self.finding.finding_id,
            "rule_id": self.finding.rule_id,
            "new_content_sha256": sha256_text(canonical_json(self.new_content)),
            "expected_original_sha256": self.expected_original_sha256,
        }
        return sha256_text(canonical_json(material))

    def step(self, task_id: str) -> TaskStep:
        return TaskStep(
            task_id,
            EnvironmentKind.PYTHON,
            "write_artifact",
            required_level=PermissionLevel.APPROVED_WRITE,
            params={"path": self.path, "digest": self.request_digest},
        )

    def approval_payload_hash(self, task_id: str) -> str:
        """The ``payload_hash`` the approver signs: the gateway's full-spec digest."""
        return compute_request_digest(task_id, self.step(task_id))


class RemediationDenied(PermissionError):
    """Raised when any remediation gate fails (fail-closed)."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"remediation denied: {reason}")
        self.reason = reason


class RemediationDurabilityUncertain(RuntimeError):
    """The target WAS replaced, but its durability could not be confirmed.

    Raised after a ``remediation.durability_uncertain`` audit record has been
    written. The write is not reported as ``applied``; a human must confirm the
    on-disk state (compare the target's SHA-256 with the record's
    ``new_content_sha256``) — see :meth:`RemediationGate.interrupted_writes`.
    """

    def __init__(self, target: Path, reason: str) -> None:
        super().__init__(f"remediation durability uncertain: {reason}")
        self.target = target
        self.reason = reason


_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
#: Content-mismatch reason: the target is not the version the human approved.
TARGET_CHANGED = "target_changed_since_approval"


def _fsync_dir(path: Path) -> None:
    """fsync a directory by path so a created/renamed entry in it is durable (POSIX)."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir_fd(dir_fd: int) -> None:
    """fsync an already-open directory fd (POSIX). Raises ``OSError`` on failure."""
    os.fsync(dir_fd)


def _write_all(fd: int, data: bytes, what: str = "remediation target") -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(f"short write to {what}")
        view = view[written:]


def _sha256_fd(fd: int) -> str:
    digest = hashlib.sha256()
    while True:
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)


# -- Windows directory pinning ----------------------------------------------------
_WIN_FILE_ATTRIBUTE_DIRECTORY = 0x10
_WIN_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _win_pin_dir(path: Path) -> tuple[Any, tuple[int, int]]:
    """Open a directory handle WITHOUT ``FILE_SHARE_DELETE`` and return its identity.

    While the handle is held, no process can rename or delete the directory
    (sharing violation), so a path-based open inside it reaches exactly the
    identified directory. ``FILE_FLAG_OPEN_REPARSE_POINT`` opens a symlink /
    junction itself, which is then refused. Raises ``FileNotFoundError`` when
    the directory does not exist.
    """
    import ctypes
    from ctypes import wintypes

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ByHandleFileInformation))
    get_info.restype = wintypes.BOOL
    # FILE_LIST_DIRECTORY is required: an open requesting ONLY attribute access
    # does not take part in NTFS share-mode checks, so it would not block a rename.
    file_list_directory, file_read_attributes = 0x1, 0x80
    share_read_write, open_existing = 0x1 | 0x2, 3
    backup_semantics, open_reparse_point = 0x02000000, 0x00200000
    handle = create_file(str(path), file_list_directory | file_read_attributes, share_read_write, None,
                         open_existing,
                         backup_semantics | open_reparse_point, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        err = ctypes.get_last_error()
        if err in (2, 3):  # ERROR_FILE_NOT_FOUND / ERROR_PATH_NOT_FOUND
            raise FileNotFoundError(err, "directory not found", str(path))
        raise OSError(err, ctypes.FormatError(err), str(path))
    info = _ByHandleFileInformation()
    if not get_info(handle, ctypes.byref(info)):
        err = ctypes.get_last_error()
        _win_close(handle)
        raise OSError(err, ctypes.FormatError(err), str(path))
    attrs = info.dwFileAttributes
    if attrs & _WIN_FILE_ATTRIBUTE_REPARSE_POINT or not attrs & _WIN_FILE_ATTRIBUTE_DIRECTORY:
        _win_close(handle)
        raise RemediationDenied("audit_log_parent_not_canonical")
    return handle, (int(info.dwVolumeSerialNumber), (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow))


def _win_close(handle: Any) -> None:
    import ctypes
    from ctypes import wintypes

    close = ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    close(handle)


class _AuditTx:
    """Appends inside one locked audit-log session (see :meth:`_AuditLog.transaction`)."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def append(self, *, kind: str, task_id: str, payload: Mapping[str, Any]) -> None:
        rows = _AuditLog._parse(read_all(self._fd))
        previous = rows[-1]["sha256"] if rows else GENESIS
        body, digest = audit_link(previous_sha=previous, kind=kind, payload=payload, at=utc_now(), task_id=task_id)
        line = json.dumps({"prev_sha": previous, "payload_json": body, "sha256": digest}, sort_keys=True) + "\n"
        _write_all(self._fd, line.encode("utf-8"), "remediation audit log")
        os.fsync(self._fd)


class _AuditLog:
    """Append-only, hash-chained (kernel2027.audit) outcome log.

    Hardened like the remediation write itself:
      * the parent directory's IDENTITY is pinned (device + inode on POSIX,
        volume serial + file index on Windows) at construction — or at first
        creation — and checked on every open, so replacing the directory with
        a symlink OR with an ordinary directory of the same name is refused;
      * POSIX: the log is opened relative to an ``O_DIRECTORY|O_NOFOLLOW``
        fd of the pinned directory, so a swap between check and open cannot
        redirect it. Windows: the directory is held open without
        ``FILE_SHARE_DELETE`` for the whole session, so it cannot be renamed
        or deleted meanwhile;
      * the log is opened without following a symlink and must be a regular
        file with exactly one link; its identity is pinned too, so a log that
        is replaced or deleted after first use is refused (a fresh, empty
        chain cannot silently restart);
      * on first creation the parent directory is fsynced (POSIX); failure
        fails the append, removes the half-created log, and nothing proceeds;
      * every session holds an exclusive inter-process lock
        (:mod:`celia_runtime.filelock`) plus an in-process lock, so concurrent
        writers cannot fork the chain. :meth:`transaction` keeps that lock
        across several appends — RemediationGate uses it to serialise the
        whole intent -> compare-and-replace -> outcome sequence.
    """

    def __init__(self, path: Path) -> None:
        path = Path(path)
        self._parent = path.parent.resolve()
        self._name = path.name
        self._path = self._parent / path.name
        self._lock = threading.RLock()
        self._parent_id: tuple[int, int] | None = None
        self._file_id: tuple[int, int] | None = None
        if self._parent.is_dir():
            try:
                with self._session(create=False):
                    pass  # pins the parent (and the log, if present) now
            except RemediationDenied:
                pass  # the parent pin (if reached) stays; every later operation re-raises

    def _check_parent(self) -> None:
        if Path(os.path.realpath(self._parent)) != self._parent:
            raise RemediationDenied("audit_log_parent_not_canonical")

    def _pin(self, attr: str, ident: tuple[int, int], reason: str) -> None:
        current = getattr(self, attr)
        if current is None:
            setattr(self, attr, ident)
        elif current != ident:
            raise RemediationDenied(reason)

    def _open_file(self, pfd: int | None, *, create: bool) -> int | None:
        flags = os.O_RDWR | os.O_APPEND | _O_BINARY | _O_NOFOLLOW | _O_CLOEXEC
        kw: dict[str, Any] = {"dir_fd": pfd} if pfd is not None else {}
        target: Any = self._name if pfd is not None else self._path
        if os.name == "nt":
            try:
                pre = os.lstat(self._path)
                if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
                    raise RemediationDenied("audit_log_not_regular_file")
            except FileNotFoundError:
                pass
        created = False
        try:
            if create:
                try:
                    fd = os.open(target, flags | os.O_CREAT | os.O_EXCL, 0o600, **kw)
                    created = True
                except FileExistsError:
                    fd = os.open(target, flags, **kw)
            else:
                try:
                    fd = os.open(target, flags, **kw)
                except FileNotFoundError:
                    if self._file_id is not None:
                        raise RemediationDenied("audit_log_missing") from None
                    return None
        except RemediationDenied:
            raise
        except IsADirectoryError as exc:
            raise RemediationDenied("audit_log_not_regular_file") from exc
        except OSError as exc:  # ELOOP: a symlink at the log path (O_NOFOLLOW)
            try:
                link_st = os.stat(target, follow_symlinks=False, **kw)
            except OSError:
                raise exc from None
            if stat.S_ISLNK(link_st.st_mode) or not stat.S_ISREG(link_st.st_mode):
                raise RemediationDenied("audit_log_not_regular_file") from exc
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise RemediationDenied("audit_log_not_regular_file")
            if os.name == "nt":
                post = os.lstat(self._path)
                if stat.S_ISLNK(post.st_mode) or (post.st_dev, post.st_ino) != (st.st_dev, st.st_ino):
                    raise RemediationDenied("audit_log_swapped")
            if created and self._file_id is not None:
                raise RemediationDenied("audit_log_missing")  # it vanished after first use
            if created and pfd is not None:
                try:
                    _fsync_dir_fd(pfd)
                except OSError as exc:
                    raise RemediationDenied("audit_log_parent_sync_failed") from exc
            self._pin("_file_id", (st.st_dev, st.st_ino), "audit_log_replaced")
        except BaseException:
            os.close(fd)
            if created:
                try:
                    os.unlink(target, **kw)
                except OSError:
                    pass
            raise
        return fd

    @contextmanager
    def _session(self, *, create: bool) -> Iterator[int | None]:
        """Pinned parent + opened log + exclusive inter-process lock (or ``None`` if absent)."""
        with self._lock:
            self._check_parent()
            pfd: int | None = None
            win_handle: Any = None
            try:
                if create:
                    self._parent.mkdir(parents=True, exist_ok=True)
                try:
                    if os.name == "nt":
                        win_handle, parent_id = _win_pin_dir(self._parent)
                    else:
                        try:
                            pfd = os.open(self._parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC)
                        except FileNotFoundError:
                            raise
                        except OSError as exc:  # ELOOP / ENOTDIR
                            raise RemediationDenied("audit_log_parent_not_canonical") from exc
                        pst = os.fstat(pfd)
                        parent_id = (pst.st_dev, pst.st_ino)
                except FileNotFoundError:
                    if self._parent_id is not None:
                        raise RemediationDenied("audit_log_parent_replaced") from None
                    yield None
                    return
                self._pin("_parent_id", parent_id, "audit_log_parent_replaced")
                fd = self._open_file(pfd, create=create)
                if fd is None:
                    yield None
                    return
                try:
                    try:
                        lock_fd(fd)
                    except TimeoutError:
                        raise RemediationDenied("audit_log_lock_timeout") from None
                    try:
                        yield fd
                    finally:
                        unlock_fd(fd)
                finally:
                    os.close(fd)
            finally:
                if pfd is not None:
                    os.close(pfd)
                if win_handle is not None:
                    _win_close(win_handle)

    @staticmethod
    def _parse(raw: bytes) -> list[dict[str, Any]]:
        if raw and not raw.endswith(b"\n"):
            raise RemediationDenied("audit_log_incomplete_record")
        try:
            rows = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemediationDenied("audit_log_malformed") from exc
        ok, _, _problem = verify_chain(rows)
        if not ok:
            raise RemediationDenied("audit_log_chain_invalid")
        return rows

    def _verified_rows(self) -> list[dict[str, Any]]:
        with self._session(create=False) as fd:
            if fd is None:
                return []
            return self._parse(read_all(fd))

    def records(self) -> list[dict[str, Any]]:
        """Verified, decoded audit payloads (raises when the chain is broken)."""
        return [json.loads(row["payload_json"]) for row in self._verified_rows()]

    def verify(self) -> str:
        rows = self._verified_rows()
        return rows[-1]["sha256"] if rows else GENESIS

    @contextmanager
    def transaction(self) -> Iterator[_AuditTx]:
        """Hold the inter-process lock across several appends (and the effect between them)."""
        with self._session(create=True) as fd:
            assert fd is not None
            yield _AuditTx(fd)

    def append(self, *, kind: str, task_id: str, payload: Mapping[str, Any]) -> None:
        with self.transaction() as tx:
            tx.append(kind=kind, task_id=task_id, payload=payload)


_DIR_FD_WRITES = (
    hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "O_DIRECTORY")
    and os.open in os.supports_dir_fd
    and os.rename in os.supports_dir_fd  # os.replace shares renameat; not listed separately
    and os.unlink in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
)


@dataclass
class _WriteOutcome:
    """Mutable progress record of one contained write.

    ``replaced`` becomes True the moment the target has (or may have) been
    replaced; from then on ANY exception is classified durability_uncertain.
    """

    replaced: bool = False
    uncertain: list[str] = field(default_factory=list)


def _check_existing_target(st: os.stat_result | None) -> int | None:
    """Return the mode bits to preserve; refuse anything but a regular file."""
    if st is None:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise RemediationDenied("target_is_symlink")
    if not stat.S_ISREG(st.st_mode):
        raise RemediationDenied("target_not_regular_file")
    return stat.S_IMODE(st.st_mode)


def _check_expected_original(fd: int | None, st: os.stat_result | None, expected: str | None) -> None:
    """The on-disk target must be exactly the version the human approved.

    ``expected is None`` means "the target must not exist". ``fd`` is an
    open no-follow descriptor of the existing target whose identity was
    checked against ``st``.
    """
    if st is None:
        if expected is not None:
            raise RemediationDenied(TARGET_CHANGED)
        return
    if expected is None or fd is None:
        raise RemediationDenied(TARGET_CHANGED)
    fst = os.fstat(fd)
    if (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
        raise RemediationDenied("target_swapped")
    if not hmac.compare_digest(_sha256_fd(fd), expected):
        raise RemediationDenied(TARGET_CHANGED)


def _replace_durable_windows(src: Path, dst: Path) -> None:
    """``MoveFileExW(REPLACE_EXISTING | WRITE_THROUGH)``: returns only once the
    rename has been flushed to disk (the Windows analogue of rename + dir fsync)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    move = kernel32.MoveFileExW
    move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    move.restype = wintypes.BOOL
    movefile_replace_existing, movefile_write_through = 0x1, 0x8
    if not move(str(src), str(dst), movefile_replace_existing | movefile_write_through):
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err), str(dst))


def _write_contained_dirfd(root: Path, rel_parts: tuple[str, ...], data: bytes,
                           expected: str | None, out: _WriteOutcome) -> None:
    """POSIX: walk root -> parent with O_NOFOLLOW dir fds; never follows a symlink."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC
    dfd = os.open(root, dir_flags)
    try:
        for part in rel_parts[:-1]:
            created = False
            try:
                nfd = os.open(part, dir_flags, dir_fd=dfd)
            except FileNotFoundError:
                os.mkdir(part, 0o755, dir_fd=dfd)
                created = True
                nfd = os.open(part, dir_flags, dir_fd=dfd)
            except OSError as exc:  # ELOOP / ENOTDIR: a symlink or file in the way
                raise RemediationDenied("parent_component_not_a_directory") from exc
            if created:
                try:
                    os.fsync(dfd)  # make the new directory entry durable
                except OSError as exc:
                    out.uncertain.append(f"new_directory_fsync_failed:{type(exc).__name__}")
            os.close(dfd)
            dfd = nfd
        name = rel_parts[-1]
        try:
            existing = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        mode = _check_existing_target(existing)
        cur_fd = None
        if existing is not None:
            cur_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC, dir_fd=dfd)
        try:
            _check_expected_original(cur_fd, existing, expected)
        finally:
            if cur_fd is not None:
                os.close(cur_fd)
        tmp_name = f".{name}.{secrets.token_hex(16)}.secintel-tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _O_CLOEXEC
        fd = os.open(tmp_name, flags, 0o600, dir_fd=dfd)
        try:
            try:
                _write_all(fd, data)
                if mode is not None:
                    os.fchmod(fd, mode)
                os.fsync(fd)
            finally:
                os.close(fd)
        except BaseException:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        try:
            os.replace(tmp_name, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException as replace_exc:
            try:
                os.stat(tmp_name, dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                # The rename happened despite the reported error: uncertain.
                out.replaced = True
                if not isinstance(replace_exc, Exception):
                    raise replace_exc from None
                out.uncertain.append(f"replace_reported_failure_after_move:{type(replace_exc).__name__}")
                return
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        out.replaced = True
        # A failed directory fsync is NOT ignored: the outcome becomes uncertain.
        try:
            os.fsync(dfd)
        except OSError as exc:
            out.uncertain.append(f"parent_dir_fsync_failed:{type(exc).__name__}")
    finally:
        os.close(dfd)  # an error here after replacement is classified uncertain by apply()


def _write_contained_portable(root: Path, rel_parts: tuple[str, ...], data: bytes,
                              expected: str | None, out: _WriteOutcome) -> None:
    """Fallback (no dir_fd, e.g. Windows): verified parent + mkstemp + re-checks.

    Durability: on Windows the final move uses ``MoveFileExW`` with
    ``MOVEFILE_WRITE_THROUGH``; elsewhere ``os.replace`` + parent fsync.
    """
    current = root
    for part in rel_parts[:-1]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, 0o755)
            st = os.lstat(current)
            if os.name == "nt":
                out.uncertain.append("new_directory_not_synced_on_windows")
            else:
                try:
                    _fsync_dir(current.parent)
                except OSError as exc:
                    out.uncertain.append(f"new_directory_fsync_failed:{type(exc).__name__}")
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RemediationDenied("parent_component_not_a_directory")
    parent = current
    if Path(os.path.realpath(parent)) != parent:
        raise RemediationDenied("parent_not_canonical")
    parent_id = (os.lstat(parent).st_dev, os.lstat(parent).st_ino)
    target = parent / rel_parts[-1]
    try:
        existing = os.lstat(target)
    except FileNotFoundError:
        existing = None
    mode = _check_existing_target(existing)
    cur_fd = None
    if existing is not None:
        cur_fd = os.open(target, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW | _O_CLOEXEC)
    try:
        _check_expected_original(cur_fd, existing, expected)
    finally:
        if cur_fd is not None:
            os.close(cur_fd)
    # mkstemp: unpredictable name, O_CREAT|O_EXCL (|O_NOFOLLOW where available), 0600, binary.
    fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{rel_parts[-1]}.", suffix=".secintel-tmp")
    tmp = Path(tmp_name)
    try:
        try:
            _write_all(fd, data)
            os.fsync(fd)
            written_id = (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
        finally:
            os.close(fd)
        if mode is not None:
            os.chmod(tmp, mode)
        tmp_st = os.lstat(tmp)
        if stat.S_ISLNK(tmp_st.st_mode) or (tmp_st.st_dev, tmp_st.st_ino) != written_id:
            raise RemediationDenied("temp_file_swapped")
        if (os.lstat(parent).st_dev, os.lstat(parent).st_ino) != parent_id:
            raise RemediationDenied("parent_swapped")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        if os.name == "nt":
            _replace_durable_windows(tmp, target)
        else:
            os.replace(tmp, target)
    except BaseException as replace_exc:
        if not os.path.lexists(tmp):
            # Moved despite the error (e.g. the write-through flush failed): uncertain.
            out.replaced = True
            if not isinstance(replace_exc, Exception):
                raise
            prefix = "write_through_move_reported_failure" if os.name == "nt" else "replace_reported_failure_after_move"
            out.uncertain.append(f"{prefix}:{type(replace_exc).__name__}")
            return
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    out.replaced = True
    if os.name != "nt":
        try:
            _fsync_dir(parent)
        except OSError as exc:
            out.uncertain.append(f"parent_dir_fsync_failed:{type(exc).__name__}")


def _write_contained(root: Path, rel_parts: tuple[str, ...], data: bytes,
                     expected: str | None, out: _WriteOutcome) -> None:
    """Compare-and-replace without following symlinks; progress recorded in ``out``."""
    if _DIR_FD_WRITES:
        _write_contained_dirfd(root, rel_parts, data, expected, out)
    else:
        _write_contained_portable(root, rel_parts, data, expected, out)


class RemediationGate:
    """Applies a fix ONLY with a verified passkey-signed approval (see module doc)."""

    def __init__(
        self,
        root: str | Path,
        gateway: PermissionGateway,
        *,
        audit_log_path: str | Path,
        verification_public_key: str | None = None,
        now_fn: Any = None,
    ) -> None:
        if gateway.replay_ledger_path is None:
            raise ValueError("RemediationGate requires a gateway with a durable single-use ledger")
        self._root = Path(root).resolve()
        self._gateway = gateway
        self._audit = _AuditLog(Path(audit_log_path))
        key = verification_public_key
        if key is None:
            key = os.environ.get(APPROVAL_PUBKEY_ENV, "")
        key = key.strip()
        if key:
            try:
                raw = bytes.fromhex(key)
            except ValueError as exc:
                raise ValueError("verification public key must be hex") from exc
            if len(raw) != 32:
                raise ValueError("verification public key must be 32 bytes (Ed25519)")
        self._pubkey_hex = key
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    @property
    def signer_fingerprint(self) -> str | None:
        """Short fingerprint of the trusted approval key (never the key itself)."""
        if not self._pubkey_hex:
            return None
        return hashlib.sha256(bytes.fromhex(self._pubkey_hex)).hexdigest()[:16]

    # -- checks ----------------------------------------------------------------
    def _target(self, fix: ProposedFix) -> tuple[Path, tuple[str, ...]]:
        """Lexically contained target: no absolute paths, ``..``, or ``.git``.

        Symlinks are not resolved here on purpose: the write itself refuses to
        follow any symlink below the root (see :func:`_write_contained`).
        """
        rel = Path(fix.path)
        parts = rel.parts
        if (
            not parts
            or rel.is_absolute()
            or rel.drive
            or any(p in ("", ".", "..") for p in parts)
            or "\\" in fix.path
        ):
            raise ValueError(f"refusing to write outside the scan root: {fix.path}")
        if any(p.lower() == ".git" for p in parts):
            raise ValueError("refusing to write inside .git")
        target = self._root.joinpath(*parts)
        if self._root not in target.parents:
            raise ValueError(f"refusing to write outside the scan root: {fix.path}")
        return target, tuple(parts)

    def _verify_assertion(self, assertion: Any, expected_hash: str) -> str:
        """Return the approval_id when the assertion authorises this exact fix."""
        if not self._pubkey_hex:
            raise RemediationDenied("assertion_verification_key_missing")
        if not isinstance(assertion, Mapping):
            raise RemediationDenied("assertion_malformed")
        required = ("approval_id", "action", "payload_hash", "decision", "exp", "signature")
        if any(not isinstance(assertion.get(k), str) for k in required):
            raise RemediationDenied("assertion_malformed")
        approval_id = assertion["approval_id"]
        if not _APPROVAL_ID.match(approval_id):
            raise RemediationDenied("assertion_malformed")
        if assertion["action"] != REMEDIATION_ACTION:
            raise RemediationDenied("assertion_field_mismatch:action")
        if assertion["payload_hash"] != expected_hash:
            raise RemediationDenied("assertion_field_mismatch:payload_hash")
        if assertion["decision"] != "grant":
            raise RemediationDenied("assertion_invalid_decision")
        governed = _governed_executor()
        exp = governed.parse_iso_utc(assertion["exp"])
        if exp is None or self._now() >= exp:
            raise RemediationDenied("assertion_expired")
        try:
            signature = base64.b64decode(assertion["signature"], validate=True)
        except (ValueError, TypeError) as exc:
            raise RemediationDenied("assertion_malformed") from exc
        message = governed.canonical_assertion_message(
            approval_id, assertion["action"], assertion["payload_hash"], assertion["decision"], assertion["exp"]
        )
        if not governed.ed25519.verify(signature, message, bytes.fromhex(self._pubkey_hex)):
            raise RemediationDenied("assertion_signature_invalid")
        return approval_id

    # -- entry point -------------------------------------------------------------
    def interrupted_writes(self) -> list[dict[str, Any]]:
        """Writes whose outcome is NOT confirmed — each needs a human check.

        Every entry is the intent record plus a ``state``:

        * ``"no_outcome_recorded"`` — an intent with no closing record (crash
          or audit failure between the intent and its outcome): the target may
          or may not have been replaced;
        * ``"durability_uncertain"`` — the target was replaced but a directory
          fsync failed (or could not be performed), so the replacement may not
          survive a power loss.

        To recover manually, compare the target's SHA-256 with the entry's
        ``new_content_sha256``. Only ``applied`` and ``write_failed`` close an
        entry; a later ``applied`` for the same approval id cannot occur
        (approvals are single-use).
        """
        pending: dict[str, dict[str, Any]] = {}
        for rec in self._audit.records():
            body = rec.get("payload", {})
            approval_id = body.get("approval_id")
            if not approval_id:
                continue
            kind = rec.get("kind")
            if kind == "remediation.write_intent":
                pending[approval_id] = {**body, "state": "no_outcome_recorded"}
            elif kind == "remediation.durability_uncertain" and approval_id in pending:
                pending[approval_id] = {**pending[approval_id], "state": "durability_uncertain",
                                        "reason": body.get("reason")}
            elif kind in ("remediation.applied", "remediation.write_failed"):
                pending.pop(approval_id, None)
        return list(pending.values())

    def apply(self, fix: ProposedFix, *, task_id: str, assertion: Mapping[str, Any] | None) -> Path:
        target, rel_parts = self._target(fix)
        self._audit.verify()  # no trustworthy audit trail -> no write
        step = fix.step(task_id)
        payload_hash = fix.approval_payload_hash(task_id)
        record: dict[str, Any] = {
            "action": REMEDIATION_ACTION,
            "payload_hash": payload_hash,
            "finding_id": fix.finding.finding_id,
            "rule_id": fix.finding.rule_id,
            "path": fix.path,
            "signer_fingerprint": self.signer_fingerprint,
            "approval_id": None,
            # Digest only (never content): lets a human tell old from new on disk.
            "new_content_sha256": hashlib.sha256(fix.new_content.encode("utf-8")).hexdigest(),
            "expected_original_sha256": fix.expected_original_sha256,
        }

        def deny(reason: str) -> RemediationDenied:
            self._audit.append(kind="remediation.denied", task_id=task_id, payload={**record, "reason": reason})
            return RemediationDenied(reason)

        try:
            approval_id = self._verify_assertion(assertion, payload_hash)
        except RemediationDenied as exc:
            raise deny(exc.reason) from None
        record["approval_id"] = approval_id

        grant_key = (task_id, step.step_id, step.operation)
        self._gateway.register_operator_grant(
            OperatorGrant(
                task_id=task_id,
                step_id=step.step_id,
                operation=step.operation,
                approver=f"passkey:{self.signer_fingerprint}:{approval_id}",
                granted=True,
                note="ADR-0006 passkey-signed remediation approval",
                request_digest=payload_hash,
            )
        )
        try:
            decision = self._gateway.evaluate(task_id=task_id, step=step)
            if not decision.approved:
                raise deny(f"gateway_denied:{decision.state.value}")
            outcome = self._gateway.consume_single_use(
                namespace="security_intel.remediation",
                operation=REMEDIATION_ACTION,
                scope={"approval_id": approval_id},
            )
            if outcome == CONSUME_REPLAY:
                raise deny("approval_already_consumed")
            if outcome != CONSUME_OK:
                raise deny("single_use_ledger_unavailable")
        finally:
            self._gateway.revoke_operator_grant(*grant_key)

        # One locked audit transaction spans intent -> compare-and-replace ->
        # outcome, so remediation writes sharing this audit log are serialised
        # across processes; with the expected-original digest check this rules
        # out silent lost updates on the same target.
        outcome = _WriteOutcome()
        try:
            with self._audit.transaction() as tx:
                # Phase 1: durable intent BEFORE the effect. If this append fails the
                # approval stays consumed and nothing is written (fail-closed).
                tx.append(kind="remediation.write_intent", task_id=task_id, payload=record)
                try:
                    _write_contained(self._root, rel_parts, fix.new_content.encode("utf-8"),
                                     fix.expected_original_sha256, outcome)
                except BaseException as exc:
                    reason = exc.reason if isinstance(exc, RemediationDenied) else type(exc).__name__
                    if outcome.replaced:
                        # ANY error once the target has (or may have) been replaced is
                        # "durability uncertain" — never a plain write_failed.
                        detail = ";".join([*outcome.uncertain, f"error_after_replace:{reason}"])
                        tx.append(kind="remediation.durability_uncertain", task_id=task_id,
                                  payload={**record, "reason": detail})
                        if isinstance(exc, Exception):
                            raise RemediationDurabilityUncertain(target, detail) from exc
                        raise
                    tx.append(kind="remediation.write_failed", task_id=task_id, payload={**record, "reason": reason})
                    raise
                if outcome.uncertain:
                    # Replaced, but durability not confirmed: never reported as applied.
                    detail = ";".join(outcome.uncertain)
                    tx.append(kind="remediation.durability_uncertain", task_id=task_id,
                              payload={**record, "reason": detail})
                    raise RemediationDurabilityUncertain(target, detail)
                # Phase 2: close the intent. If this append fails, the intent stays
                # open and interrupted_writes() reports it.
                tx.append(kind="remediation.applied", task_id=task_id, payload=record)
        except RemediationDurabilityUncertain:
            raise
        except Exception as exc:
            if outcome.replaced:
                # e.g. the "applied" record could not be appended, or closing the
                # audit session failed: the target WAS replaced, so the caller is
                # told "uncertain" (interrupted_writes() still lists the intent).
                raise RemediationDurabilityUncertain(target, f"error_after_replace:{type(exc).__name__}") from exc
            raise
        return target
