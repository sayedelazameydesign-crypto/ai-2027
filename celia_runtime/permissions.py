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

from dataclasses import dataclass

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


@dataclass(frozen=True)
class OperatorGrant:
    """Explicit operator consent for Level 2 (Sandbox) or Level 3 (Write) steps."""

    step_id: str
    approver: str
    granted: bool = True
    note: str = ""

    def __post_init__(self) -> None:
        require_safe_id(self.step_id, where="OperatorGrant.step_id")
        if not self.approver.strip():
            raise ValueError("OperatorGrant.approver must not be blank")


@dataclass(frozen=True)
class PrivilegedGrant:
    """Single-use, action-bound human consent required for Level 4 operations."""

    task_id: str
    step_id: str
    environment: EnvironmentKind
    operation: str
    approver: str
    reason: str
    nonce: str

    def __post_init__(self) -> None:
        require_safe_id(self.task_id, where="PrivilegedGrant.task_id")
        require_safe_id(self.step_id, where="PrivilegedGrant.step_id")
        require_safe_id(self.operation, where="PrivilegedGrant.operation")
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
    ) -> None:
        if auto_ceiling >= PermissionLevel.APPROVED_WRITE:
            raise ValueError(
                "auto_ceiling cannot exceed SANDBOX_EXEC; writes and privileged ops always require explicit approval"
            )
        self._auto_ceiling = auto_ceiling
        self._operator_grants: dict[str, OperatorGrant] = {}
        self._privileged_grants: dict[str, PrivilegedGrant] = {}
        self._consumed_effect_keys: set[str] = set()

    @property
    def auto_ceiling(self) -> PermissionLevel:
        return self._auto_ceiling

    def register_operator_grant(self, grant: OperatorGrant) -> None:
        """Record an explicit operator decision for a specific step."""
        self._operator_grants[grant.step_id] = grant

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

        op_grant = self._operator_grants.get(step.step_id)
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

            key = str(
                effect_key(
                    namespace="celia_runtime.l4",
                    operation=action_id,
                    scope={
                        "task_id": priv.task_id,
                        "step_id": priv.step_id,
                        "nonce": priv.nonce,
                    },
                )
            )
            if key in self._consumed_effect_keys:
                return ApprovalDecision(
                    state=ApprovalState.DENIED,
                    approved=False,
                    decided_by="celia_runtime:permission_gateway",
                    note="PrivilegedGrant already consumed (replay blocked)",
                    decided_at=utc_now(),
                )
            self._consumed_effect_keys.add(key)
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
