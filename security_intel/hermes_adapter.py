"""Hermes external-adapter boundary for AI-2027 Security Intelligence.

Hermes is a task COORDINATOR adapter only. It plans and sequences read-only
security tasks and delegates EVERY authorisation decision to the existing
``celia_runtime.PermissionGateway`` — it never implements its own approval
policy and never bypasses the four-tier fail-closed model.
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

from dataclasses import dataclass
from pathlib import Path

from celia_runtime import (
    EnvironmentKind,
    PermissionGateway,
    PermissionLevel,
    TaskStep,
)

from .findings import FindingsBundle
from .model_routing import SecurityTaskType, ZeroCostModelRouter
from .scanners import run_full_scan


@dataclass(frozen=True)
class SecurityTask:
    """One step of the coordinated security plan."""

    task_id: str
    task_type: SecurityTaskType
    permission_level: PermissionLevel
    description: str


class HermesSecurityAdapter:
    """Plans read-only P0 scans and gates every write through PermissionGateway."""

    def __init__(self, gateway: PermissionGateway | None = None) -> None:
        self._router = ZeroCostModelRouter()
        # Read-only default gateway. Durable-by-default ledger wiring is
        # inherited from PermissionGateway's own constructor policy.
        self._gateway = gateway or PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY)

    @property
    def gateway(self) -> PermissionGateway:
        return self._gateway

    def plan_p0(self, task_id: str = "sec-intel-p0") -> tuple[SecurityTask, ...]:
        """The ordered read-only scan plan. Every task is Level 1 (READ_ONLY)."""
        plan = []
        for i, (ttype, desc) in enumerate(
            (
                (SecurityTaskType.SECRET_SCAN, "Scan repository for secret-shape candidates"),
                (SecurityTaskType.CODE_SCAN, "Scan for dangerous construct candidates"),
                (SecurityTaskType.WORKFLOW_SCAN, "Scan workflows for missing permission blocks"),
            ),
            start=1,
        ):
            decision = self._router.route(ttype)
            del decision  # routing validated zero-cost; executor documented in router
            plan.append(
                SecurityTask(
                    task_id=f"{task_id}-t{i}",
                    task_type=ttype,
                    permission_level=PermissionLevel.READ_ONLY,
                    description=desc,
                )
            )
        return tuple(plan)

    def execute_scan(self, root: str | Path) -> FindingsBundle:
        """Run the planned tasks. Read-only filesystem access only."""
        for task in self.plan_p0():
            # L1 tasks pass the fail-closed gateway without any grant; this
            # keeps the coordinator honest if tiers change later.
            step = TaskStep(
                task.task_id,
                EnvironmentKind.PYTHON,
                "inspect",
                required_level=PermissionLevel.READ_ONLY,
                params={"task_type": task.task_type.value},
            )
            self._gateway.enforce(task_id=f"secintel-{task.task_id}", step=step)
        return run_full_scan(root)

    def request_remediation_step(self, *, task_id: str, path: str, description: str) -> TaskStep:
        """Build the L3 TaskStep a remediation would need (approval NOT included).

        The caller must obtain a human OperatorGrant bound to
        ``compute_request_digest(task_id, step)`` through the existing gateway.
        """
        return TaskStep(
            task_id,
            EnvironmentKind.PYTHON,
            "write_artifact",
            required_level=PermissionLevel.APPROVED_WRITE,
            params={"path": path, "description": description},
        )
