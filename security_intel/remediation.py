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
     crash-consistent ledger (no parallel approval store);
  6. a ``remediation.write_intent`` record is appended durably BEFORE the
     effect (no intent record -> no write);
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
     and :class:`RemediationDurabilityUncertain` is raised — never ``applied``;
  9. ``remediation.applied`` / ``remediation.write_failed`` closes the intent.
     An intent with no closing record (crash or audit failure between 6 and 9)
     or a durability-uncertain write is reported by
     :meth:`RemediationGate.interrupted_writes` with its ``new_content_sha256``
     so a human can check which version is on disk.

The audit log itself gets the same protection: no symlink follow, regular
single-link file only, canonical parent re-checked, parent fsync on creation,
and an exclusive inter-process lock around read-verify-append.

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
  * The inter-process lock is advisory on POSIX (flock): it coordinates every
    writer that uses this class; it cannot stop an unrelated process that
    writes the file directly (the hash chain then detects the edit).
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

import base64
import hashlib
import importlib.util
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from celia_runtime import (
    EnvironmentKind,
    OperatorGrant,
    PermissionGateway,
    PermissionLevel,
    TaskStep,
    compute_request_digest,
)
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

    @property
    def request_digest(self) -> str:
        material = {
            "path": self.path,
            "finding_id": self.finding.finding_id,
            "rule_id": self.finding.rule_id,
            "new_content_sha256": sha256_text(canonical_json(self.new_content)),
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
#: Byte offset of the Windows inter-process lock region (far beyond any real
#: log size, so the mandatory byte-range lock never overlaps log data).
_WIN_LOCK_OFFSET = 1 << 40
_WIN_LOCK_TIMEOUT_S = 60.0


def _fsync_dir(path: Path) -> None:
    """fsync a directory so a created/renamed entry in it is durable (POSIX).

    Raises ``OSError`` on failure. On Windows directories cannot be opened for
    fsync; callers must not rely on this there (see the Windows paths).
    """
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _lock_fd(fd: int) -> None:
    """Exclusive inter-process lock on an open file (blocking)."""
    if os.name == "nt":
        import msvcrt
        import time

        deadline = time.monotonic() + _WIN_LOCK_TIMEOUT_S
        while True:
            os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise RemediationDenied("audit_log_lock_timeout") from None
                time.sleep(0.01)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, _WIN_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _read_all(fd: int) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while True:
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _write_all(fd: int, data: bytes, what: str = "remediation target") -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(f"short write to {what}")
        view = view[written:]


class _AuditLog:
    """Append-only, hash-chained (kernel2027.audit) outcome log.

    Hardened like the remediation write itself:
      * the log is opened without following a symlink (``O_NOFOLLOW`` on
        POSIX; lstat + identity re-check on Windows) and must be a regular file
        with exactly one link (a planted symlink, hard link, or directory at the
        log path is refused, so an append can never land in another file);
      * the parent directory is canonicalised at construction and re-checked on
        every open (a later swap for a symlink is refused);
      * on first creation the parent directory is fsynced (POSIX); if that
        fails the append fails, so nothing downstream proceeds without a
        durable audit entry;
      * read-verify-append runs under an exclusive inter-process lock
        (``flock`` on POSIX, a ``msvcrt`` byte-range lock on Windows) plus an
        in-process lock, so concurrent writers cannot fork the hash chain.
    """

    def __init__(self, path: Path) -> None:
        path = Path(path)
        self._parent = path.parent.resolve()
        self._path = self._parent / path.name
        self._lock = threading.Lock()

    def _check_parent(self) -> None:
        if Path(os.path.realpath(self._parent)) != self._parent:
            raise RemediationDenied("audit_log_parent_not_canonical")

    def _open(self, *, create: bool) -> int | None:
        """Open the log (no symlink follow); return ``None`` if absent and not creating."""
        self._check_parent()
        if os.name == "nt":
            try:
                pre = os.lstat(self._path)
                if stat.S_ISLNK(pre.st_mode) or not stat.S_ISREG(pre.st_mode):
                    raise RemediationDenied("audit_log_not_regular_file")
            except FileNotFoundError:
                pre = None
        flags = os.O_RDWR | os.O_APPEND | _O_BINARY | _O_NOFOLLOW | _O_CLOEXEC
        created = False
        try:
            if create:
                self._parent.mkdir(parents=True, exist_ok=True)
                try:
                    fd = os.open(self._path, flags | os.O_CREAT | os.O_EXCL, 0o600)
                    created = True
                except FileExistsError:
                    fd = os.open(self._path, flags)
            else:
                try:
                    fd = os.open(self._path, flags)
                except FileNotFoundError:
                    return None
        except RemediationDenied:
            raise
        except IsADirectoryError as exc:
            raise RemediationDenied("audit_log_not_regular_file") from exc
        except OSError as exc:  # ELOOP: a symlink at the log path (O_NOFOLLOW)
            if os.path.islink(self._path):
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
            if created and os.name != "nt":
                try:
                    _fsync_dir(self._parent)
                except OSError as exc:
                    raise RemediationDenied("audit_log_parent_sync_failed") from exc
        except BaseException:
            os.close(fd)
            if created:
                try:
                    os.unlink(self._path)
                except OSError:
                    pass
            raise
        return fd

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
        with self._lock:
            fd = self._open(create=False)
            if fd is None:
                return []
            try:
                _lock_fd(fd)
                try:
                    return self._parse(_read_all(fd))
                finally:
                    _unlock_fd(fd)
            finally:
                os.close(fd)

    def records(self) -> list[dict[str, Any]]:
        """Verified, decoded audit payloads (raises when the chain is broken)."""
        return [json.loads(row["payload_json"]) for row in self._verified_rows()]

    def verify(self) -> str:
        rows = self._verified_rows()
        return rows[-1]["sha256"] if rows else GENESIS

    def append(self, *, kind: str, task_id: str, payload: Mapping[str, Any]) -> None:
        with self._lock:
            fd = self._open(create=True)
            assert fd is not None
            try:
                _lock_fd(fd)
                try:
                    rows = self._parse(_read_all(fd))
                    previous = rows[-1]["sha256"] if rows else GENESIS
                    body, digest = audit_link(
                        previous_sha=previous, kind=kind, payload=payload, at=utc_now(), task_id=task_id
                    )
                    line = json.dumps({"prev_sha": previous, "payload_json": body, "sha256": digest},
                                      sort_keys=True) + "\n"
                    _write_all(fd, line.encode("utf-8"), "remediation audit log")
                    os.fsync(fd)
                finally:
                    _unlock_fd(fd)
            finally:
                os.close(fd)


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


def _check_existing_target(st: os.stat_result | None) -> int | None:
    """Return the mode bits to preserve; refuse anything but a regular file."""
    if st is None:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise RemediationDenied("target_is_symlink")
    if not stat.S_ISREG(st.st_mode):
        raise RemediationDenied("target_not_regular_file")
    return stat.S_IMODE(st.st_mode)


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


def _write_contained_dirfd(root: Path, rel_parts: tuple[str, ...], data: bytes) -> str | None:
    """POSIX: walk root -> parent with O_NOFOLLOW dir fds; never follows a symlink.

    Returns ``None`` when the replacement is confirmed durable, otherwise the
    reason it is not (a directory fsync failed AFTER the target was replaced).
    """
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC
    uncertain: list[str] = []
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
                    uncertain.append(f"new_directory_fsync_failed:{type(exc).__name__}")
            os.close(dfd)
            dfd = nfd
        name = rel_parts[-1]
        try:
            existing = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        mode = _check_existing_target(existing)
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
            os.replace(tmp_name, name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        # The target is replaced from here on; a failed directory fsync is NOT
        # ignored — it makes the outcome "durability uncertain".
        try:
            os.fsync(dfd)
        except OSError as exc:
            uncertain.append(f"parent_dir_fsync_failed:{type(exc).__name__}")
    finally:
        os.close(dfd)
    return ";".join(uncertain) or None


def _write_contained_portable(root: Path, rel_parts: tuple[str, ...], data: bytes) -> str | None:
    """Fallback (no dir_fd, e.g. Windows): verified parent + mkstemp + re-checks.

    Durability: on Windows the final move uses ``MoveFileExW`` with
    ``MOVEFILE_WRITE_THROUGH``; elsewhere ``os.replace`` + parent fsync.
    Returns ``None`` when confirmed durable, otherwise the reason it is not.
    """
    uncertain: list[str] = []
    current = root
    for part in rel_parts[:-1]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, 0o755)
            st = os.lstat(current)
            if os.name == "nt":
                uncertain.append("new_directory_not_synced_on_windows")
            else:
                try:
                    _fsync_dir(current.parent)
                except OSError as exc:
                    uncertain.append(f"new_directory_fsync_failed:{type(exc).__name__}")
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
        if os.name == "nt":
            try:
                _replace_durable_windows(tmp, target)
            except OSError as exc:
                if os.path.lexists(tmp):
                    raise  # not moved: a plain write failure
                # Moved, but the write-through flush reported failure.
                uncertain.append(f"write_through_move_reported_failure:{type(exc).__name__}")
        else:
            os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if os.name != "nt":
        try:
            _fsync_dir(parent)
        except OSError as exc:
            uncertain.append(f"parent_dir_fsync_failed:{type(exc).__name__}")
    return ";".join(uncertain) or None


def _write_contained(root: Path, rel_parts: tuple[str, ...], data: bytes) -> str | None:
    """Write without following symlinks; ``None`` = durable, else the uncertainty reason."""
    if _DIR_FD_WRITES:
        return _write_contained_dirfd(root, rel_parts, data)
    return _write_contained_portable(root, rel_parts, data)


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

        # Phase 1: durable intent BEFORE the effect. If this append fails the
        # approval stays consumed and nothing is written (fail-closed).
        self._audit.append(kind="remediation.write_intent", task_id=task_id, payload=record)
        try:
            uncertain = _write_contained(self._root, rel_parts, fix.new_content.encode("utf-8"))
        except (OSError, RemediationDenied) as exc:
            reason = exc.reason if isinstance(exc, RemediationDenied) else type(exc).__name__
            self._audit.append(
                kind="remediation.write_failed", task_id=task_id,
                payload={**record, "reason": reason},
            )
            raise
        if uncertain:
            # Replaced, but durability not confirmed: never reported as applied.
            self._audit.append(
                kind="remediation.durability_uncertain", task_id=task_id,
                payload={**record, "reason": uncertain},
            )
            raise RemediationDurabilityUncertain(target, uncertain)
        # Phase 2: close the intent. If this append fails, the intent stays
        # open and interrupted_writes() reports it.
        self._audit.append(kind="remediation.applied", task_id=task_id, payload=record)
        return target
