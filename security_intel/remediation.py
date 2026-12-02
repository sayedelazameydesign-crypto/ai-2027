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
  8. ``remediation.applied`` / ``remediation.write_failed`` closes the intent.
     An intent with no closing record (crash or audit failure between 6 and 8)
     is reported by :meth:`RemediationGate.interrupted_writes` — the file may
     or may not have been replaced and must be checked by a human.

The audit log records outcomes only (ids, digests, reasons) — never content.

Residual limits (documented, not solved here):
  * The audit chain and the L4 ledger are SHA-256 hash chains, not signatures.
    They detect accidental or partial edits, but anyone who can rewrite the
    whole file can recompute a consistent chain; a truncation at a record
    boundary is likewise undetectable without an external anchor.
  * On platforms without ``dir_fd`` (Windows) the containment re-checks narrow
    but do not eliminate a race against a local process that can modify the
    target directory concurrently.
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


class _AuditLog:
    """Append-only, hash-chained (kernel2027.audit) outcome log."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _rows(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        raw = self._path.read_bytes()
        if raw and not raw.endswith(b"\n"):
            raise RemediationDenied("audit_log_incomplete_record")
        try:
            return [json.loads(line) for line in raw.decode("utf-8").splitlines()]
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemediationDenied("audit_log_malformed") from exc

    def records(self) -> list[dict[str, Any]]:
        """Verified, decoded audit payloads (raises when the chain is broken)."""
        rows = self._rows()
        ok, _, _problem = verify_chain(rows)
        if not ok:
            raise RemediationDenied("audit_log_chain_invalid")
        return [json.loads(row["payload_json"]) for row in rows]

    def verify(self) -> str:
        rows = self._rows()
        ok, _, _problem = verify_chain(rows)
        if not ok:
            raise RemediationDenied("audit_log_chain_invalid")
        return rows[-1]["sha256"] if rows else GENESIS

    def append(self, *, kind: str, task_id: str, payload: Mapping[str, Any]) -> None:
        with self._lock:
            previous = self.verify()
            body, digest = audit_link(previous_sha=previous, kind=kind, payload=payload, at=utc_now(), task_id=task_id)
            line = json.dumps({"prev_sha": previous, "payload_json": body, "sha256": digest}, sort_keys=True) + "\n"
            self._path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
            fd = os.open(self._path, flags, 0o600)
            try:
                view = memoryview(line.encode("utf-8"))
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write to remediation audit log")
                    view = view[written:]
                os.fsync(fd)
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


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write to remediation target")
        view = view[written:]


def _check_existing_target(st: os.stat_result | None) -> int | None:
    """Return the mode bits to preserve; refuse anything but a regular file."""
    if st is None:
        return None
    if stat.S_ISLNK(st.st_mode):
        raise RemediationDenied("target_is_symlink")
    if not stat.S_ISREG(st.st_mode):
        raise RemediationDenied("target_not_regular_file")
    return stat.S_IMODE(st.st_mode)


def _write_contained_dirfd(root: Path, rel_parts: tuple[str, ...], data: bytes) -> None:
    """POSIX: walk root -> parent with O_NOFOLLOW dir fds; never follows a symlink."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dfd = os.open(root, dir_flags)
    try:
        for part in rel_parts[:-1]:
            try:
                nfd = os.open(part, dir_flags, dir_fd=dfd)
            except FileNotFoundError:
                os.mkdir(part, 0o755, dir_fd=dfd)
                nfd = os.open(part, dir_flags, dir_fd=dfd)
            except OSError as exc:  # ELOOP / ENOTDIR: a symlink or file in the way
                raise RemediationDenied("parent_component_not_a_directory") from exc
            os.close(dfd)
            dfd = nfd
        name = rel_parts[-1]
        try:
            existing = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        mode = _check_existing_target(existing)
        tmp_name = f".{name}.{secrets.token_hex(16)}.secintel-tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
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
        try:
            os.fsync(dfd)
        except OSError:
            pass
    finally:
        os.close(dfd)


def _write_contained_portable(root: Path, rel_parts: tuple[str, ...], data: bytes) -> None:
    """Fallback (no dir_fd, e.g. Windows): verified parent + mkstemp + re-checks."""
    current = root
    for part in rel_parts[:-1]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, 0o755)
            st = os.lstat(current)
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
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _write_contained(root: Path, rel_parts: tuple[str, ...], data: bytes) -> None:
    if _DIR_FD_WRITES:
        _write_contained_dirfd(root, rel_parts, data)
    else:
        _write_contained_portable(root, rel_parts, data)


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
        """Write intents with no closing ``applied`` / ``write_failed`` record.

        Each entry is a write whose outcome is unknown (crash or audit failure
        between the intent and its outcome): the target may or may not have
        been replaced and must be checked by a human.
        """
        open_intents: dict[str, dict[str, Any]] = {}
        for rec in self._audit.records():
            body = rec.get("payload", {})
            approval_id = body.get("approval_id")
            if rec.get("kind") == "remediation.write_intent" and approval_id:
                open_intents[approval_id] = body
            elif rec.get("kind") in ("remediation.applied", "remediation.write_failed") and approval_id:
                open_intents.pop(approval_id, None)
        return list(open_intents.values())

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
            _write_contained(self._root, rel_parts, fix.new_content.encode("utf-8"))
        except (OSError, RemediationDenied) as exc:
            reason = exc.reason if isinstance(exc, RemediationDenied) else type(exc).__name__
            self._audit.append(
                kind="remediation.write_failed", task_id=task_id,
                payload={**record, "reason": reason},
            )
            raise
        # Phase 2: close the intent. If this append fails, the intent stays
        # open and interrupted_writes() reports it.
        self._audit.append(kind="remediation.applied", task_id=task_id, payload=record)
        return target
