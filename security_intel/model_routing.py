"""Zero-cost model routing for security tasks (P0/P1).

P0/P1 run on LOCAL heuristic scanners only — no network calls, no provider
spend. The router exists so later phases can plug CELIA's existing
``ZeroCostProviderSpec``/``ZeroCostSynthesizerRouter`` (free-host verified,
budget-enforced) WITHOUT changing callers, and so any attempt to introduce a
paid or network route fails loudly.
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

import os
from dataclasses import dataclass
from enum import Enum

from celia_runtime.synthesizer_router import assert_zero_spend_budget


class SecurityTaskType(str, Enum):
    SECRET_SCAN = "SECRET_SCAN"
    CODE_SCAN = "CODE_SCAN"
    WORKFLOW_SCAN = "WORKFLOW_SCAN"
    VERIFY_FINDING = "VERIFY_FINDING"
    DRAFT_REMEDIATION = "DRAFT_REMEDIATION"


@dataclass(frozen=True)
class RouteDecision:
    """Where a task is executed. Local scanners cost $0 and never leave the host."""

    task_type: SecurityTaskType
    executor: str
    cost_usd: float
    network: bool

    def __post_init__(self) -> None:
        if self.cost_usd != 0.0 or self.network:
            raise ValueError(
                "Security Intelligence is zero-cost by policy: routes must be local "
                "and free (cost_usd=0.0, network=False)"
            )


class ZeroCostModelRouter:
    """Routes security task types to local executors; refuses paid/network routes."""

    LOCAL_EXECUTORS = {
        SecurityTaskType.SECRET_SCAN: "security_intel.scanners.SecretPatternScanner",
        SecurityTaskType.CODE_SCAN: "security_intel.scanners.DangerousPatternScanner",
        SecurityTaskType.WORKFLOW_SCAN: "security_intel.scanners.WorkflowPermissionScanner",
        SecurityTaskType.VERIFY_FINDING: "independent_verification_required",
        SecurityTaskType.DRAFT_REMEDIATION: "security_intel.remediation.RemediationGate",
    }

    def route(self, task_type: SecurityTaskType, *, environ: dict[str, str] | None = None) -> RouteDecision:
        # Enforce the global zero-spend budget exactly like the CELIA runtime.
        assert_zero_spend_budget(environ=environ if environ is not None else dict(os.environ))
        executor = self.LOCAL_EXECUTORS[task_type]
        return RouteDecision(
            task_type=task_type,
            executor=executor,
            cost_usd=0.0,
            network=False,
        )
