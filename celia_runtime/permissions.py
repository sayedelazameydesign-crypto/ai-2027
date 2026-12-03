"""Four-tier fail-closed Permission Gateway backed by ``kernel2027.approvals``.

Tiers (ADR 0008):
  1. READ_ONLY      (risk="low")      — default; auto-allowed under base policy
  2. SANDBOX_EXEC   (risk="medium")   — isolated sandbox execution; allowed when
                                        session ceiling >= SANDBOX_EXEC or granted
  3. APPROVED_WRITE (risk="high")     — workspace file mutations; requires an
                                        explicit OperatorGrant bound to the full
                                        approved request digest
  4. PRIVILEGED_OPS (risk="critical") — service/package/OS changes; never auto-
                                        approved; requires a single-use human
                                        PrivilegedGrant bound by effect_key and
                                        the full approved request digest

Trust-boundary invariants enforced here:
  * A grant (operator or privileged) is bound to the canonical SHA-256 of the
    FULL approved step specification (:func:`compute_request_digest`), not just
    its label fields — any post-approval mutation of params, required_level,
    preferred_target, expected_artifacts, timeout_s or continue_on_unavailable
    invalidates the approval.
  * ``TaskStep.required_level`` is never the sole authority for an operation's
    minimum tier: :data:`TRUSTED_OPERATION_MIN_LEVELS` is an explicit ALLOWLIST
    of reviewed operations and their floors. An operation that is not in the
    table is DENIED (fail-closed) — it never inherits its floor from the
    plan-provided ``required_level``. Any step with a registered
    PrivilegedGrant intent is forced through the Level 4 path even if its
    declared level was lowered.
  * Single-use L4 consumption is durable by default and crash-consistent:
      - records are hash-chained (``v2|key|prev_sha256|record_sha256``) and
        newline-terminated, so a truncated, malformed, reordered, edited or
        mid-file-deleted record is DETECTED on load;
      - an unvalidated ledger disables Level 4 entirely (fail-closed) while
        L1-L3 evaluation keeps working;
      - a key is added to the in-memory consumed set only AFTER the full
        record has been written (short writes are retried) and fsync'd (and,
        on first creation, the parent directory fsync'd on POSIX); any append
        failure disables L4 for the rest of the process instead of leaving a
        memory-only consumption that would be lost on restart.
    Explicit in-memory-only replay mode is an opt-out that must be declared
    (``replay_ledger_path=None, durable_required=False``) — the gateway refuses
    to construct silently unprotected.

Multi-process coordination: every L4 consume runs read-validate-append on the
ledger under an exclusive inter-process file lock (:mod:`celia_runtime.filelock`
— ``flock`` on POSIX, a ``msvcrt`` byte-range lock on Windows) plus an
in-process ``threading.Lock``. Under that lock the WHOLE ledger is re-read and
re-validated, so records appended by another process are adopted (a key one
process consumed is a replay for every other process), and the history this
gateway already validated must still be a prefix of the file — a rewrite that
drops or edits an earlier record (e.g. to re-enable a consumed approval) fails
closed. The lock is advisory on POSIX: it coordinates every gateway; a process
that writes the file directly is detected by the hash chain, not prevented.
Tail truncation exactly at a record boundary before a gateway has loaded the
ledger cannot be detected without an external anchor; the ledger therefore
lives in the user's 0700-scoped state directory with 0600 permissions.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from .filelock import lock_fd, read_all, unlock_fd
from kernel2027 import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalState,
    canonical_json,
    decide,
    effect_key,
    require_approval,
    require_safe_id,
    sha256_text,
    utc_now,
)

from .contracts import EnvironmentKind, PermissionLevel, TaskStep

_UNSET = object()

REPLAY_LEDGER_ENV_VAR = "AI2027_L4_REPLAY_LEDGER"
DEFAULT_REPLAY_LEDGER_RELPATH = Path("celia-runtime") / "l4_replay_ledger.log"


def resolve_replay_ledger_path(explicit: str | Path | None = None) -> Path:
    """Resolve the durable L4 replay-ledger location used by the runtime.

    Precedence: explicit argument, then ``AI2027_L4_REPLAY_LEDGER``, then the
    user state directory (``XDG_STATE_HOME`` or ``~/.local/state``). The same
    resolution is used by the default :class:`PermissionGateway` construction,
    the CLI ``authority`` view, and the orchestrator, so every component
    inspects the same configured runtime state.
    """
    if explicit is not None:
        return Path(explicit)
    env_value = os.environ.get(REPLAY_LEDGER_ENV_VAR, "").strip()
    if env_value:
        return Path(env_value)
    state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    return base / DEFAULT_REPLAY_LEDGER_RELPATH


def compute_request_digest(task_id: str, step: TaskStep) -> str:
    """Canonical SHA-256 of a step's FULL approved specification.

    The material covers every execution-relevant field of the step — task id,
    step id, environment, operation, params, required_level, preferred_target,
    expected_artifacts, timeout_s and continue_on_unavailable — serialised with
    the kernel's canonical JSON primitive. Binding grants to this digest means
    ANY post-approval mutation of the request (not just its parameter map)
    invalidates the approval, including permission-downgrade attempts.
    """
    material: dict[str, Any] = {"task_id": task_id}
    material.update(step.to_dict())
    return sha256_text(canonical_json(material))


def _is_sha256_hex(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


# Reviewed operation policy (ALLOWLIST) for the CELIA operation vocabulary.
# This table lives inside the permission boundary on purpose:
#   * a plan author cannot lower ``TaskStep.required_level`` below these floors
#     to sneak a sensitive operation through an auto-allow tier;
#   * an operation that is NOT listed here is denied outright — a new operation
#     must be added with a reviewed minimum level before any plan can run it.
# The vocabulary mirrors the operations the environment adapters actually
# implement (celia_runtime/adapters.py) plus the Level 4 operations that only
# ever run under a PrivilegedGrant.
TRUSTED_OPERATION_MIN_LEVELS: dict[str, PermissionLevel] = {
    "inspect": PermissionLevel.READ_ONLY,
    "inspect_url": PermissionLevel.READ_ONLY,
    "list_workspace": PermissionLevel.READ_ONLY,
    "interactive_dom": PermissionLevel.SANDBOX_EXEC,
    "run_code": PermissionLevel.SANDBOX_EXEC,
    "run_script": PermissionLevel.SANDBOX_EXEC,
    "run_command": PermissionLevel.SANDBOX_EXEC,
    "write_artifact": PermissionLevel.APPROVED_WRITE,
    "write_file": PermissionLevel.APPROVED_WRITE,
    "install_pkg": PermissionLevel.PRIVILEGED_OPS,
    "rotate_secret": PermissionLevel.PRIVILEGED_OPS,
}

# -- L4 replay-ledger record format ------------------------------------------
_LEDGER_VERSION = "v2"
_LEDGER_GENESIS = "0" * 64
_LEDGER_KEY_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,256}$")

# Outcomes of a single-use consume attempt.
CONSUME_OK = "consumed"
CONSUME_REPLAY = "replay"
CONSUME_LEDGER_UNAVAILABLE = "ledger_unavailable"


def _ledger_record_hash(key: str, prev_hash: str) -> str:
    return hashlib.sha256(f"{_LEDGER_VERSION}|{key}|{prev_hash}".encode("utf-8")).hexdigest()


def _ledger_record(key: str, prev_hash: str) -> tuple[str, bytes]:
    record_hash = _ledger_record_hash(key, prev_hash)
    line = f"{_LEDGER_VERSION}|{key}|{prev_hash}|{record_hash}\n"
    return record_hash, line.encode("utf-8")


_O_BINARY = getattr(os, "O_BINARY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


class _LedgerInvalid(Exception):
    """The on-disk ledger failed validation; ``reason`` is short and content-free."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _parse_ledger(raw: bytes) -> tuple[set[str], str, dict[int, str]]:
    """Validate a whole ledger; return ``(keys, head_hash, {end_offset: hash})``."""
    bounds: dict[int, str] = {0: _LEDGER_GENESIS}
    if not raw:
        return set(), _LEDGER_GENESIS, bounds
    if not raw.endswith(b"\n"):
        raise _LedgerInvalid("ledger has an incomplete (truncated) final record")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _LedgerInvalid("ledger is not valid UTF-8") from None
    prev = _LEDGER_GENESIS
    keys: set[str] = set()
    offset = 0
    for index, line in enumerate(text[:-1].split("\n"), start=1):
        parts = line.split("|")
        if len(parts) != 4 or parts[0] != _LEDGER_VERSION:
            raise _LedgerInvalid(f"ledger record {index} is malformed")
        _, key, rec_prev, rec_hash = parts
        if not _LEDGER_KEY_RE.match(key) or not _is_sha256_hex(rec_hash):
            raise _LedgerInvalid(f"ledger record {index} is malformed")
        if rec_prev != prev:
            raise _LedgerInvalid(f"ledger hash chain broken at record {index}")
        if not hmac.compare_digest(rec_hash, _ledger_record_hash(key, rec_prev)):
            raise _LedgerInvalid(f"ledger record {index} failed its integrity hash")
        if key in keys:
            raise _LedgerInvalid(f"ledger record {index} duplicates a consumed key")
        keys.add(key)
        prev = rec_hash
        offset += len(line.encode("utf-8")) + 1
        bounds[offset] = rec_hash
    return keys, prev, bounds


@dataclass(frozen=True)
class OperatorGrant:
    """Explicit operator consent for Level 2 (Sandbox) or Level 3 (Write) steps.

    The grant is bound to ``(task_id, step_id, operation)``. An operator grant
    for one task/operation therefore cannot be reused to authorise a different
    task or a different operation that happens to share the same ``step_id``.

    For APPROVED_WRITE steps the gateway additionally requires
    ``request_digest`` (:func:`compute_request_digest` of the exact approved
    step), so mutating the write path, payload or any execution input after
    sign-off voids the grant. Level 2 sandbox grants may omit the digest.
    """

    task_id: str
    step_id: str
    operation: str
    approver: str
    granted: bool = True
    note: str = ""
    request_digest: str | None = None

    def __post_init__(self) -> None:
        require_safe_id(self.task_id, where="OperatorGrant.task_id")
        require_safe_id(self.step_id, where="OperatorGrant.step_id")
        require_safe_id(self.operation, where="OperatorGrant.operation")
        if not self.approver.strip():
            raise ValueError("OperatorGrant.approver must not be blank")
        if self.request_digest is not None and not _is_sha256_hex(self.request_digest):
            raise ValueError("OperatorGrant.request_digest must be a 64-char lowercase SHA-256")


@dataclass(frozen=True)
class PrivilegedGrant:
    """Single-use, action-bound human consent required for Level 4 operations.

    ``request_digest`` is the SHA-256 produced by :func:`compute_request_digest`
    for the exact step that was approved (full specification, including the
    required permission level, execution target and verification expectations).
    The gateway recomputes the digest at evaluation time and refuses any step
    whose specification no longer matches, defeating post-approval request
    tampering and permission-downgrade bypasses.
    """

    task_id: str
    step_id: str
    environment: EnvironmentKind
    operation: str
    request_digest: str
    approver: str
    reason: str
    nonce: str

    def __post_init__(self) -> None:
        require_safe_id(self.task_id, where="PrivilegedGrant.task_id")
        require_safe_id(self.step_id, where="PrivilegedGrant.step_id")
        require_safe_id(self.operation, where="PrivilegedGrant.operation")
        if not _is_sha256_hex(self.request_digest):
            raise ValueError("PrivilegedGrant.request_digest must be a 64-char lowercase SHA-256")
        if not self.approver.strip():
            raise ValueError("PrivilegedGrant.approver must identify a human approver")
        if not self.reason.strip():
            raise ValueError("PrivilegedGrant.reason must not be blank")
        if len(self.nonce.strip()) < 8:
            raise ValueError("PrivilegedGrant.nonce must be at least 8 characters")


class PermissionGateway:
    """Enforces the four permission tiers across all five environments."""

    def __init__(
        self,
        *,
        auto_ceiling: PermissionLevel = PermissionLevel.READ_ONLY,
        replay_ledger_path: str | Path | None | Any = _UNSET,
        durable_required: bool = True,
    ) -> None:
        if auto_ceiling >= PermissionLevel.APPROVED_WRITE:
            raise ValueError(
                "auto_ceiling cannot exceed SANDBOX_EXEC; writes and privileged ops always require explicit approval"
            )
        self._auto_ceiling = auto_ceiling
        self._operator_grants: dict[tuple[str, str, str], OperatorGrant] = {}
        self._privileged_grants: dict[str, PrivilegedGrant] = {}
        self._privileged_intents: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        if replay_ledger_path is _UNSET:
            # Default runtime construction is durable: env var or user state dir.
            self._replay_path: Path | None = resolve_replay_ledger_path()
        elif replay_ledger_path is None:
            if durable_required:
                raise ValueError(
                    "fail-closed: L4 replay protection must be durable; pass a ledger "
                    "path, or explicitly opt out with durable_required=False for "
                    "in-memory-only mode"
                )
            self._replay_path = None
        else:
            self._replay_path = Path(replay_ledger_path)
        self._consumed_effect_keys: set[str] = set()
        # Ledger integrity state. ``_ledger_error`` is a short, content-free
        # reason; when set, every Level 4 consume fails closed.
        self._ledger_error: str | None = None
        self._ledger_head: str = _LEDGER_GENESIS
        self._ledger_size: int = 0
        if self._replay_path is not None:
            self._load_replay_ledger()

    # -- durable, crash-consistent, multi-process single-use (L4) ledger -------
    def _load_replay_ledger(self) -> None:
        """Load and VALIDATE previously consumed effect keys (under the file lock).

        Every record must be newline-terminated, parse as
        ``v2|key|prev_sha256|record_sha256`` and continue the hash chain. A
        truncated final record (no trailing newline), a malformed or edited
        line, a reordered/deleted middle record, invalid UTF-8 or an unreadable
        file all mark the ledger UNVALIDATED, which disables Level 4 for this
        gateway (fail-closed). Nothing from an invalid ledger is trusted. The
        read happens under the inter-process lock, so a concurrent writer's
        in-flight record is never mistaken for a truncated one.
        """
        assert self._replay_path is not None
        try:
            fd = os.open(self._replay_path, os.O_RDONLY | _O_BINARY | _O_CLOEXEC)
        except FileNotFoundError:
            return
        except OSError as exc:
            self._ledger_error = f"ledger unreadable ({type(exc).__name__})"
            return
        try:
            lock_fd(fd)
            try:
                raw = read_all(fd)
            finally:
                unlock_fd(fd)
        except OSError as exc:  # includes TimeoutError
            self._ledger_error = f"ledger unreadable ({type(exc).__name__})"
            return
        finally:
            os.close(fd)
        try:
            keys, head, _bounds = _parse_ledger(raw)
        except _LedgerInvalid as exc:
            self._ledger_error = exc.reason
            return
        self._consumed_effect_keys = keys
        self._ledger_head = head
        self._ledger_size = len(raw)

    def _harden_ledger_fd(self, fd: int) -> None:
        if os.name == "posix":
            # POSIX: permission bits are the real access model, so a
            # pre-existing loose ledger is hardened in place and hardening
            # failures raise (never silently ignored).
            mode = os.fstat(fd).st_mode
            if mode & 0o077:
                os.fchmod(fd, 0o600)
                mode = os.fstat(fd).st_mode
            if mode & 0o077:
                raise PermissionError(
                    "replay ledger is group/other accessible and could not be hardened to 0600"
                )
        # Windows: the emulated POSIX bits do not reflect the NTFS ACL access
        # model, so bit-level hardening is not enforced here; the ledger lives
        # under the user's profile-scoped state directory (documented).

    def _locked_consume(self, key: str) -> str:
        """Atomically (across processes) check ``key`` and append it if unseen.

        Under the exclusive file lock: re-read and re-validate the WHOLE
        ledger, require the previously validated history to be an unchanged
        prefix, adopt records appended by other processes, and only then
        append ``key`` (full write + fsync; parent fsync on creation). Raises
        ``OSError`` / ``_LedgerInvalid``; the caller fails closed.
        """
        assert self._replay_path is not None
        path = self._replay_path
        path.parent.mkdir(parents=True, exist_ok=True)
        # O_CREAT with 0o600: the restrictive mode applies at creation.
        # O_BINARY (Windows only; 0 elsewhere): without it the CRT opens in text
        # mode and rewrites "\n" as "\r\n", corrupting the exact record bytes
        # the hash chain depends on.
        flags = os.O_RDWR | os.O_APPEND | _O_BINARY | _O_CLOEXEC
        created = False
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
        except FileExistsError:
            fd = os.open(path, flags)
        try:
            self._harden_ledger_fd(fd)
            lock_fd(fd)
            try:
                raw = read_all(fd)
                keys, head, bounds = _parse_ledger(raw)
                if self._ledger_size and bounds.get(self._ledger_size) != self._ledger_head:
                    raise _LedgerInvalid("ledger history was rewritten since this gateway validated it")
                # Adopt records consumed by other processes (history preserved).
                self._consumed_effect_keys = keys
                self._ledger_head = head
                self._ledger_size = len(raw)
                if key in keys:
                    return CONSUME_REPLAY
                record_hash, data = _ledger_record(key, head)
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write to replay ledger")
                    view = view[written:]
                os.fsync(fd)
                if created and os.name == "posix":
                    dir_fd = os.open(path.parent, os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                # Only now — after full write + fsync — is the key consumed.
                self._consumed_effect_keys.add(key)
                self._ledger_head = record_hash
                self._ledger_size += len(data)
                return CONSUME_OK
            finally:
                unlock_fd(fd)
        finally:
            os.close(fd)

    def _consume_effect_key(self, key: str) -> str:
        """Mark ``key`` consumed. Returns one of the ``CONSUME_*`` outcomes.

        The key enters the in-memory consumed set only after the durable
        append (full write + fsync) has succeeded under the inter-process
        lock. Any append failure or invalid ledger marks the ledger
        unavailable for the rest of this process — the on-disk file may now
        hold a partial record, which the next load detects — so no
        consumption ever exists only in memory. A lock timeout fails closed
        for that call only.
        """
        with self._lock:
            if self._ledger_error is not None:
                return CONSUME_LEDGER_UNAVAILABLE
            if key in self._consumed_effect_keys:
                return CONSUME_REPLAY
            if self._replay_path is None:
                # Explicit in-memory opt-out (declared at construction).
                self._consumed_effect_keys.add(key)
                return CONSUME_OK
            if not _LEDGER_KEY_RE.match(key):
                return CONSUME_LEDGER_UNAVAILABLE
            try:
                return self._locked_consume(key)
            except TimeoutError:
                return CONSUME_LEDGER_UNAVAILABLE
            except _LedgerInvalid as exc:
                self._ledger_error = exc.reason
                return CONSUME_LEDGER_UNAVAILABLE
            except OSError as exc:  # includes PermissionError
                self._ledger_error = f"ledger append failed ({type(exc).__name__})"
                return CONSUME_LEDGER_UNAVAILABLE

    def consume_single_use(self, *, namespace: str, operation: str, scope: dict[str, Any]) -> str:
        """Consume a single-use effect key in THIS gateway's durable ledger.

        Lets other governed paths (e.g. Security Intelligence remediation)
        reuse the same crash-consistent single-use store instead of creating
        a parallel approval database. Requires a durable ledger.
        """
        if self._replay_path is None:
            return CONSUME_LEDGER_UNAVAILABLE
        key = str(effect_key(namespace=namespace, operation=operation, scope=scope))
        return self._consume_effect_key(key)

    @property
    def auto_ceiling(self) -> PermissionLevel:
        return self._auto_ceiling

    @property
    def replay_ledger_path(self) -> Path | None:
        """The durable ledger actually backing this gateway (None = in-memory opt-out)."""
        return self._replay_path

    def replay_ledger_status(self) -> dict[str, bool | int]:
        """Primitive-only ledger facts for diagnostic views.

        Returned values are freshly created bool/int primitives (never the
        path itself, whose origin may be an environment variable, and never
        the consumed-key strings) so callers can display ledger state without
        emitting environment-derived or secret-shaped identifiers.
        """
        with self._lock:
            return {
                "configured": self._replay_path is not None,
                "exists": bool(self._replay_path.is_file()) if self._replay_path is not None else False,
                "consumed_entries_loaded": len(self._consumed_effect_keys),
                "integrity_ok": self._ledger_error is None,
            }

    def register_operator_grant(self, grant: OperatorGrant) -> None:
        """Record an explicit operator decision bound to (task, step, operation)."""
        self._operator_grants[(grant.task_id, grant.step_id, grant.operation)] = grant

    def revoke_operator_grant(self, task_id: str, step_id: str, operation: str) -> None:
        """Remove an operator grant (used by callers whose grant is call-scoped)."""
        self._operator_grants.pop((task_id, step_id, operation), None)

    def register_privileged_grant(self, grant: PrivilegedGrant) -> None:
        """Register a single-use human grant for a specific Level 4 step.

        Registration also records grant intent for ``(task_id, step_id)``: any
        later evaluation of that step — even one whose declared
        ``required_level`` was tampered down below Level 4 — is forced through
        the Level 4 path and its full-spec digest re-checked.
        """
        self._privileged_grants[grant.step_id] = grant
        self._privileged_intents.add((grant.task_id, grant.step_id))

    def evaluate(self, *, task_id: str, step: TaskStep) -> ApprovalDecision:
        """Evaluate ``step`` fail-closed without throwing; caller inspects or enforces."""
        require_safe_id(task_id, where="PermissionGateway.task_id")

        # Reviewed operation policy (allowlist). An unknown operation never
        # inherits its floor from the plan-provided ``required_level``: it is
        # denied until a reviewed minimum level is registered. The note does
        # not echo the operation label (labels can be secret-shaped).
        floor = TRUSTED_OPERATION_MIN_LEVELS.get(step.operation)
        if floor is None:
            return ApprovalDecision(
                state=ApprovalState.DENIED,
                approved=False,
                decided_by="celia_runtime:permission_gateway",
                note="unknown operation: no reviewed minimum permission policy (fail-closed)",
                decided_at=utc_now(),
            )
        # Trusted floor: the declared level alone never authorises a downgrade
        # of a known sensitive operation.
        effective_level = (
            step.required_level if step.required_level >= floor else floor
        )
        # Grant intent forcing: a registered PrivilegedGrant pins this step to
        # the Level 4 path regardless of any post-approval level tampering.
        forced_l4 = (task_id, step.step_id) in self._privileged_intents

        action_id = f"{step.environment.value}:{step.operation}"
        request = ApprovalRequest(
            action=action_id,
            reason=f"task={task_id} step={step.step_id}",
            risk=effective_level.kernel_risk,
            requested_by="celia_runtime",
            metadata={
                "task_id": task_id,
                "step_id": step.step_id,
                "environment": step.environment.value,
                "declared_level": int(step.required_level),
                "effective_level": int(effective_level),
            },
        )

        op_grant = self._operator_grants.get((task_id, step.step_id, step.operation))
        if op_grant is not None and not op_grant.granted:
            return decide(
                request,
                granted=False,
                decided_by=op_grant.approver,
                note=op_grant.note or "explicitly denied by operator",
            )

        if effective_level == PermissionLevel.PRIVILEGED_OPS or forced_l4:
            if effective_level == PermissionLevel.PRIVILEGED_OPS:
                # First run kernel.decide to verify critical risk is never auto-approved.
                baseline = decide(request, auto_allow=frozenset({action_id}))
                if baseline.approved:  # pragma: no cover - defensive invariant
                    raise RuntimeError("kernel2027 unexpectedly auto-approved critical risk")
            else:
                # Forced by grant intent because the declared level was tampered
                # below Level 4: the kernel baseline is not usable here (low
                # risk could auto-approve), so the request can only proceed via
                # the registered grant, which the digest check below validates.
                baseline = ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant intent forces Level 4 path (declared level below L4)",
                    decided_at=utc_now(),
                )

            priv = self._privileged_grants.get(step.step_id)
            if priv is None:
                return baseline
            if (
                priv.task_id != task_id
                or priv.environment != step.environment
                or priv.operation != step.operation
            ):
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant scope mismatch",
                    decided_at=utc_now(),
                )

            # Bind the grant to the exact full specification it was approved
            # for — params, required_level, preferred_target,
            # expected_artifacts, timeout_s, continue_on_unavailable. A request
            # whose spec changed after sign-off is refused, defeating
            # post-approval tampering and permission-downgrade bypasses.
            if not hmac.compare_digest(
                priv.request_digest, compute_request_digest(task_id, step)
            ):
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant request digest mismatch",
                    decided_at=utc_now(),
                )

            key = str(
                effect_key(
                    namespace="celia_runtime.l4",
                    operation=action_id,
                    scope={
                        "task_id": priv.task_id,
                        "step_id": priv.step_id,
                        "environment": step.environment.value,
                        "operation": priv.operation,
                        "request_digest": priv.request_digest,
                        "nonce": priv.nonce,
                    },
                )
            )
            outcome = self._consume_effect_key(key)
            if outcome == CONSUME_REPLAY:
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant already consumed (replay blocked)",
                    decided_at=utc_now(),
                )
            if outcome != CONSUME_OK:
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note=(
                        "L4 replay ledger unavailable or failed validation "
                        "(fail-closed; Level 4 disabled until an operator repairs it)"
                    ),
                    decided_at=utc_now(),
                )
            return ApprovalDecision(
                state=ApprovalState.GRANTED,
                approved=True,
                decided_by=f"human:{priv.approver}",
                note=priv.reason,
                decided_at=utc_now(),
            )

        if effective_level <= self._auto_ceiling:
            return decide(
                request,
                auto_allow=frozenset({action_id}),
                note=f"within auto_ceiling={self._auto_ceiling.name}",
            )

        if op_grant is not None and op_grant.granted:
            if effective_level == PermissionLevel.APPROVED_WRITE:
                # Level 3 writes additionally require the operator grant to be
                # bound to the exact approved request digest.
                if op_grant.request_digest is None:
                    return ApprovalDecision(
                        state=ApprovalState.DENIED,
                        approved=False,
                        decided_by="celia_runtime:permission_gateway",
                        note="operator grant lacks request digest binding for APPROVED_WRITE",
                        decided_at=utc_now(),
                    )
                if not hmac.compare_digest(
                    op_grant.request_digest, compute_request_digest(task_id, step)
                ):
                    return ApprovalDecision(
                        state=ApprovalState.DENIED,
                        approved=False,
                        decided_by="celia_runtime:permission_gateway",
                        note="operator grant request digest mismatch",
                        decided_at=utc_now(),
                    )
            return decide(
                request,
                granted=True,
                decided_by=f"operator:{op_grant.approver}",
                note=op_grant.note or f"approved {effective_level.name}",
            )

        return decide(
            request,
            note=f"requires explicit approval for {effective_level.name}",
        )

    def enforce(self, *, task_id: str, step: TaskStep) -> ApprovalDecision:
        """Evaluate and raise PermissionError via kernel2027.require_approval if denied."""
        decision = self.evaluate(task_id=task_id, step=step)
        require_approval(decision, action=f"{step.environment.value}:{step.operation}")
        return decision
