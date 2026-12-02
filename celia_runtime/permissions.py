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
    minimum tier: :data:`TRUSTED_OPERATION_MIN_LEVELS` floors known privileged
    operations, and any step with a registered PrivilegedGrant intent is forced
    through the Level 4 path even if its declared level was lowered.
  * Single-use L4 consumption is durable by default (append-only 0o600 ledger,
    fsync'd, reloaded on construction) and guarded by a lock; explicit
    in-memory-only replay mode is an opt-out that must be declared
    (``replay_ledger_path=None, durable_required=False``) — the gateway refuses
    to construct silently unprotected.
"""

from __future__ import annotations

import hmac
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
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


# Trusted minimum-tier policy for the CELIA operation vocabulary. This table
# lives inside the permission boundary on purpose: a plan author cannot lower
# ``TaskStep.required_level`` below these floors to sneak a sensitive operation
# through an auto-allow tier. Unknown operations keep their declared level but
# remain protected by full-spec digest binding and grant-intent forcing.
TRUSTED_OPERATION_MIN_LEVELS: dict[str, PermissionLevel] = {
    "write_artifact": PermissionLevel.APPROVED_WRITE,
    "install_pkg": PermissionLevel.PRIVILEGED_OPS,
    "rotate_secret": PermissionLevel.PRIVILEGED_OPS,
    "run_code": PermissionLevel.SANDBOX_EXEC,
    "run_script": PermissionLevel.SANDBOX_EXEC,
    "run_command": PermissionLevel.SANDBOX_EXEC,
}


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
        if self._replay_path is not None:
            self._load_replay_ledger()

    # -- durable, concurrency-safe single-use (L4) replay ledger ---------------
    def _load_replay_ledger(self) -> None:
        """Load previously consumed effect keys so replay stays blocked after restart.

        Every non-empty line is treated as consumed. A malformed or tampered
        line therefore blocks a key nobody will present (fail-safe) — it can
        never enable a replay that the log does not record.
        """
        assert self._replay_path is not None
        if not self._replay_path.is_file():
            return
        for raw in self._replay_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line:
                self._consumed_effect_keys.add(line)

    def _consume_effect_key(self, key: str) -> bool:
        """Atomically mark ``key`` consumed. Returns True only on first use.

        Guarded by an in-process lock (CELIA runtime is single-process) and,
        unless explicitly opted out, appended to a durable append-only ledger
        created with 0o600 permissions from the outset and fsync'd after every
        append, so the single-use guarantee survives process restarts. A
        pre-existing ledger with looser permissions is hardened in place;
        permission-hardening failures raise rather than being ignored.
        """
        with self._lock:
            if key in self._consumed_effect_keys:
                return False
            self._consumed_effect_keys.add(key)
            if self._replay_path is not None:
                self._replay_path.parent.mkdir(parents=True, exist_ok=True)
                # O_CREAT with 0o600: the restrictive mode applies at creation.
                fd = os.open(self._replay_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    os.write(fd, (key + "\n").encode("utf-8"))
                    os.fsync(fd)
                    if os.name == "posix":
                        # POSIX: permission bits are the real access model, so a
                        # pre-existing loose ledger is hardened in place and
                        # hardening failures raise (never silently ignored).
                        mode = os.fstat(fd).st_mode
                        if mode & 0o077:
                            os.fchmod(fd, 0o600)
                            mode = os.fstat(fd).st_mode
                        if mode & 0o077:
                            raise PermissionError(
                                f"replay ledger {self._replay_path} is group/other accessible "
                                "and could not be hardened to 0600"
                            )
                    # Windows: the emulated POSIX bits do not reflect the NTFS
                    # ACL access model, so bit-level hardening is not enforced
                    # here; the ledger lives under the user's profile-scoped
                    # state directory (documented limitation).
                finally:
                    os.close(fd)
            return True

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
            }

    def register_operator_grant(self, grant: OperatorGrant) -> None:
        """Record an explicit operator decision bound to (task, step, operation)."""
        self._operator_grants[(grant.task_id, grant.step_id, grant.operation)] = grant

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

        # Trusted floor: the declared level alone never authorises a downgrade
        # of a known sensitive operation.
        floor = TRUSTED_OPERATION_MIN_LEVELS.get(step.operation, step.required_level)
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
            if not self._consume_effect_key(key):
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant already consumed (replay blocked)",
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
