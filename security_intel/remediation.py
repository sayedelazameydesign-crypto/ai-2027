"""Human-approval-gated remediation (P3 skeleton, inert without a grant).

``RemediationGate.apply`` refuses to touch the filesystem unless the EXISTING
``celia_runtime.PermissionGateway`` approves an APPROVED_WRITE step bound to
the full request digest of the exact fix. There is no auto-apply path and no
parallel approval store.
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

from dataclasses import dataclass
from pathlib import Path

from celia_runtime import (
    EnvironmentKind,
    OperatorGrant,
    PermissionGateway,
    PermissionLevel,
    TaskStep,
    compute_request_digest,
)
from kernel2027 import canonical_json, sha256_text

from .findings import Finding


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


class RemediationGate:
    """Applies fixes ONLY through the gateway's fail-closed L3 evaluation."""

    def __init__(self, root: str | Path, gateway: PermissionGateway) -> None:
        self._root = Path(root).resolve()
        self._gateway = gateway

    def apply(self, fix: ProposedFix, *, task_id: str, approver: str) -> Path:
        target = (self._root / fix.path).resolve()
        if self._root not in target.parents and target != self._root:
            raise ValueError(f"refusing to write outside the scan root: {fix.path}")
        if ".git" in target.parts:
            raise ValueError("refusing to write inside .git")
        step = fix.step(task_id)
        # Fail-closed: raises PermissionError unless a human OperatorGrant
        # bound to (task, step, operation, request_digest) is registered.
        self._gateway.enforce(task_id=task_id, step=step)
        grant_digest = compute_request_digest(task_id, step)
        del grant_digest  # binding validated inside the gateway; kept for clarity
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(fix.new_content, encoding="utf-8")
        return target

    def register_human_approval(
        self, *, task_id: str, fix: ProposedFix, approver: str, note: str = ""
    ) -> None:
        """Record the human decision as a digest-bound operator grant.

        The digest is computed over the step that ``apply`` will evaluate, so
        any post-approval change to path or content voids the approval.
        """
        step = fix.step(task_id)
        self._gateway.register_operator_grant(
            OperatorGrant(
                task_id=task_id,
                step_id=step.step_id,
                operation=step.operation,
                approver=approver,
                granted=True,
                note=note,
                request_digest=compute_request_digest(task_id, step),
            )
        )
