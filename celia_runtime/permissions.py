"""Four-tier fail-closed Permission Gateway backed by ``kernel2027.approvals``.

Tiers (ADR 0008):
  1. READ_ONLY      (risk="low")      — default; auto-allowed under base policy
  2. SANDBOX_EXEC   (risk="medium")   — isolated sandbox execution; allowed when
                                        session ceiling >= SANDBOX_EXEC or granted
  3. APPROVED_WRITE (risk="high")     — workspace file mutations; requires an
                                        explicit OperatorGrant
  4. PRIVILEGED_OPS (risk="critical") — service/package/OS changes; never auto-
                                        approved; requires a single-use human
                                        PrivilegedGrant bound by effect_key
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalState,
    decide,
    effect_key,
    require_approval,
    require_safe_id,
    utc_now,
)

from .contracts import EnvironmentKind, PermissionLevel, TaskStep


def compute_request_digest(task_id: str, step: TaskStep) -> str:
    """Canonical SHA-256 of a privileged step's *inputs*.

    The digest binds a :class:`PrivilegedGrant` to the exact task, step,
    environment, operation and parameters it was approved for, so the same
    operation label cannot be replayed against different inputs after sign-off.
    """
    material = {
        "task_id": task_id,
        "step_id": step.step_id,
        "environment": step.environment.value,
        "operation": step.operation,
        "params": dict(step.params),
    }
    canonical = json.dumps(
        material, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OperatorGrant:
    """Explicit operator consent for Level 2 (Sandbox) or Level 3 (Write) steps.

    The grant is bound to ``(task_id, step_id, operation)``. An operator grant
    for one task/operation therefore cannot be reused to authorise a different
    task or a different operation that happens to share the same ``step_id``.
    """

    task_id: str
    step_id: str
    operation: str
    approver: str
    granted: bool = True
    note: str = ""

    def __post_init__(self) -> None:
        require_safe_id(self.task_id, where="OperatorGrant.task_id")
        require_safe_id(self.step_id, where="OperatorGrant.step_id")
        require_safe_id(self.operation, where="OperatorGrant.operation")
        if not self.approver.strip():
            raise ValueError("OperatorGrant.approver must not be blank")


@dataclass(frozen=True)
class PrivilegedGrant:
    """Single-use, action-bound human consent required for Level 4 operations.

    In addition to the scope fields, ``request_digest`` is the SHA-256 produced
    by :func:`compute_request_digest` for the exact step that was approved. The
    gateway recomputes the digest at evaluation time and refuses any step whose
    inputs no longer match, defeating post-approval request tampering.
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
        if not self.request_digest or len(self.request_digest) != 64:
            raise ValueError("PrivilegedGrant.request_digest must be a 64-char SHA-256")
        if not all(c in "0123456789abcdef" for c in self.request_digest):
            raise ValueError("PrivilegedGrant.request_digest must be lowercase hex")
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
        replay_ledger_path: str | Path | None = None,
    ) -> None:
        if auto_ceiling >= PermissionLevel.APPROVED_WRITE:
            raise ValueError(
                "auto_ceiling cannot exceed SANDBOX_EXEC; writes and privileged ops always require explicit approval"
            )
        self._auto_ceiling = auto_ceiling
        self._operator_grants: dict[tuple[str, str, str], OperatorGrant] = {}
        self._privileged_grants: dict[str, PrivilegedGrant] = {}
        self._lock = threading.Lock()
        self._replay_path = Path(replay_ledger_path) if replay_ledger_path is not None else None
        self._consumed_effect_keys: set[str] = set()
        if self._replay_path is not None:
            self._load_replay_ledger()

    # -- durable, concurrency-safe single-use (L4) replay ledger ---------------
    def _load_replay_ledger(self) -> None:
        """Load previously consumed effect keys so replay stays blocked after restart."""
        assert self._replay_path is not None
        if not self._replay_path.is_file():
            return
        for raw in self._replay_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line:
                self._consumed_effect_keys.add(line)

    def _consume_effect_key(self, key: str) -> bool:
        """Atomically mark ``key`` consumed. Returns True only on first use.

        Guarded by an in-process lock (CELIA runtime is single-process) and, when
        a ``replay_ledger_path`` was supplied, appended to a durable append-only
        file (fsync'd) so the single-use guarantee survives process restarts.
        """
        with self._lock:
            if key in self._consumed_effect_keys:
                return False
            self._consumed_effect_keys.add(key)
            if self._replay_path is not None:
                self._replay_path.parent.mkdir(parents=True, exist_ok=True)
                with self._replay_path.open("a", encoding="utf-8") as fh:
                    fh.write(key + "\n")
                    os.fsync(fh.fileno())
                try:
                    os.chmod(self._replay_path, 0o600)
                except OSError:
                    pass
            return True

    @property
    def auto_ceiling(self) -> PermissionLevel:
        return self._auto_ceiling

    def register_operator_grant(self, grant: OperatorGrant) -> None:
        """Record an explicit operator decision bound to (task, step, operation)."""
        self._operator_grants[(grant.task_id, grant.step_id, grant.operation)] = grant

    def register_privileged_grant(self, grant: PrivilegedGrant) -> None:
        """Register a single-use human grant for a specific Level 4 step."""
        self._privileged_grants[grant.step_id] = grant

    def evaluate(self, *, task_id: str, step: TaskStep) -> ApprovalDecision:
        """Evaluate ``step`` fail-closed without throwing; caller inspects or enforces."""
        require_safe_id(task_id, where="PermissionGateway.task_id")
        action_id = f"{step.environment.value}:{step.operation}"
        request = ApprovalRequest(
            action=action_id,
            reason=f"task={task_id} step={step.step_id}",
            risk=step.required_level.kernel_risk,
            requested_by="celia_runtime",
            metadata={
                "task_id": task_id,
                "step_id": step.step_id,
                "environment": step.environment.value,
                "level": int(step.required_level),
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

        if step.required_level == PermissionLevel.PRIVILEGED_OPS:
            # First run kernel.decide to verify critical risk is never auto-approved.
            baseline = decide(request, auto_allow=frozenset({action_id}))
            if baseline.approved:  # pragma: no cover - defensive invariant
                raise RuntimeError("kernel2027 unexpectedly auto-approved critical risk")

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

            # Bind the grant to the exact inputs it was approved for. A request
            # whose parameters changed after sign-off is refused, defeating
            # post-approval tampering under a reused operation label.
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

        if step.required_level <= self._auto_ceiling:
            return decide(
                request,
                auto_allow=frozenset({action_id}),
                note=f"within auto_ceiling={self._auto_ceiling.name}",
            )

        if op_grant is not None and op_grant.granted:
            return decide(
                request,
                granted=True,
                decided_by=f"operator:{op_grant.approver}",
                note=op_grant.note or f"approved {step.required_level.name}",
            )

        return decide(
            request,
            note=f"requires explicit approval for {step.required_level.name}",
        )

    def enforce(self, *, task_id: str, step: TaskStep) -> ApprovalDecision:
        """Evaluate and raise PermissionError via kernel2027.require_approval if denied."""
        decision = self.evaluate(task_id=task_id, step=step)
        require_approval(decision, action=f"{step.environment.value}:{step.operation}")
        return decision
