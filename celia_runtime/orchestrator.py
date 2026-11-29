"""Multi-environment TaskOrchestrator with continuous context & checkpoint resume."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
import tempfile
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import require_safe_id

from .contracts import (
    EnvironmentKind,
    ExecutionReceipt,
    ExecutionTarget,
    PermissionLevel,
    StepStatus,
    TaskStep,
    make_timestamp,
)
from .ledger import EvidenceLedger, IndependentVerifier
from .manager import EnvironmentManager
from .permissions import PermissionGateway


@dataclass(frozen=True)
class TaskPlan:
    """Ordered cross-environment plan executed under one shared TaskContext."""

    task_id: str
    goal: str
    steps: tuple[TaskStep, ...]

    def __post_init__(self) -> None:
        require_safe_id(self.task_id, where="TaskPlan.task_id")
        if not self.goal.strip():
            raise ValueError("TaskPlan.goal must not be blank")
        seen: set[str] = set()
        for step in self.steps:
            if step.step_id in seen:
                raise ValueError(f"Duplicate step_id in TaskPlan: {step.step_id!r}")
            seen.add(step.step_id)


@dataclass
class TaskContext:
    """Redacted cross-environment memory carried seamlessly across steps."""

    task_id: str
    goal: str
    step_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    verified_artifacts: dict[str, str] = field(default_factory=dict)
    environments_used: list[str] = field(default_factory=list)

    def record_step(self, receipt: ExecutionReceipt) -> None:
        env_name = receipt.environment.value
        if env_name not in self.environments_used and receipt.status == StepStatus.VERIFIED:
            self.environments_used.append(env_name)
        self.step_outputs[receipt.step_id] = {
            "environment": env_name,
            "operation": receipt.operation,
            "status": receipt.status.value,
            "stdout": receipt.stdout,
            "structured": dict(receipt.structured),
            "receipt_sha256": receipt.receipt_sha256,
        }
        self.verified_artifacts.update(receipt.verified_artifacts)

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "step_outputs": dict(self.step_outputs),
            "verified_artifacts": dict(self.verified_artifacts),
            "environments_used": list(self.environments_used),
        }


@dataclass(frozen=True)
class TaskRunReport:
    """Complete verified multi-environment execution report."""

    task_id: str
    goal: str
    overall_status: StepStatus
    completed_steps: int
    total_steps: int
    receipts: tuple[ExecutionReceipt, ...]
    context: Mapping[str, Any]
    ledger_verified: bool
    ledger_rows: int
    ledger_head_sha: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "overall_status": self.overall_status.value,
            "completed_steps": self.completed_steps,
            "total_steps": self.total_steps,
            "receipts": [r.to_dict() for r in self.receipts],
            "context": dict(self.context),
            "ledger_verified": self.ledger_verified,
            "ledger_rows": self.ledger_rows,
            "ledger_head_sha": self.ledger_head_sha,
        }


class TaskOrchestrator:
    """Coordinates PermissionGateway, EnvironmentManager, Verifier & EvidenceLedger."""

    def __init__(
        self,
        *,
        manager: EnvironmentManager,
        permissions: PermissionGateway | None = None,
        ledger: EvidenceLedger | None = None,
        verifier: IndependentVerifier | None = None,
    ) -> None:
        self._manager = manager
        self._permissions = permissions or PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY)
        self._ledger = ledger or EvidenceLedger()
        self._verifier = verifier or IndependentVerifier()

    @property
    def ledger(self) -> EvidenceLedger:
        return self._ledger

    def execute_step(
        self,
        *,
        task_id: str,
        step: TaskStep,
        workspace_dir: Path,
        context: TaskContext,
    ) -> ExecutionReceipt:
        """Run one step through PermissionGateway -> Lease -> Adapter -> Verifier -> Ledger."""
        started_at = make_timestamp()
        decision = self._permissions.evaluate(task_id=task_id, step=step)
        self._ledger.record_event(
            kind="permission.decided",
            task_id=task_id,
            payload={
                "step_id": step.step_id,
                "environment": step.environment.value,
                "operation": step.operation,
                "required_level": int(step.required_level),
                "decision": decision.to_dict(),
            },
        )

        if not decision.approved:
            receipt = ExecutionReceipt(
                step_id=step.step_id,
                environment=step.environment,
                operation=step.operation,
                target=step.preferred_target,
                permission_level=step.required_level,
                status=StepStatus.DENIED,
                exit_code=126,
                stdout="",
                stderr="",
                structured={},
                verified_artifacts={},
                started_at=started_at,
                finished_at=make_timestamp(),
                error=self._ledger.scrub_text(
                    decision.note or f"Permission denied ({decision.state.value})"
                ),
            )
            self._ledger.record_event(
                kind="step.denied",
                task_id=task_id,
                payload=receipt.to_dict(),
            )
            return receipt

        adapter = self._manager.get_adapter(step.environment)
        capabilities = adapter.probe()
        resolved_target, target_problem = self._manager.resolve_target(step, capabilities)
        if resolved_target is None:
            receipt = ExecutionReceipt(
                step_id=step.step_id,
                environment=step.environment,
                operation=step.operation,
                target=step.preferred_target,
                permission_level=step.required_level,
                status=StepStatus.UNAVAILABLE,
                exit_code=2,
                stdout="",
                stderr="",
                structured={},
                verified_artifacts={},
                started_at=started_at,
                finished_at=make_timestamp(),
                error=self._ledger.scrub_text(target_problem or "Environment unavailable"),
            )
            self._ledger.record_event(
                kind="step.unavailable",
                task_id=task_id,
                payload=receipt.to_dict(),
            )
            return receipt

        with self._manager.acquire_lease(capabilities=capabilities, target=resolved_target):
            outcome = adapter.execute(step, workspace_dir, context.to_snapshot())

        if outcome.unavailable_reason is not None:
            receipt = ExecutionReceipt(
                step_id=step.step_id,
                environment=step.environment,
                operation=step.operation,
                target=resolved_target,
                permission_level=step.required_level,
                status=StepStatus.UNAVAILABLE,
                exit_code=outcome.exit_code,
                stdout=self._ledger.scrub_text(outcome.stdout),
                stderr=self._ledger.scrub_text(outcome.stderr),
                structured=self._ledger.scrub_mapping(outcome.structured),
                verified_artifacts={},
                started_at=started_at,
                finished_at=make_timestamp(),
                error=self._ledger.scrub_text(outcome.unavailable_reason),
            )
            self._ledger.record_event(
                kind="step.unavailable",
                task_id=task_id,
                payload=receipt.to_dict(),
            )
            return receipt

        verification = self._verifier.verify_artifacts(
            workspace_dir=workspace_dir,
            expected_artifacts=step.expected_artifacts,
        )
        final_ok = outcome.ok and verification.ok
        final_status = StepStatus.VERIFIED if final_ok else StepStatus.FAILED
        raw_error = outcome.error if not outcome.ok else verification.error

        receipt = ExecutionReceipt(
            step_id=step.step_id,
            environment=step.environment,
            operation=step.operation,
            target=resolved_target,
            permission_level=step.required_level,
            status=final_status,
            exit_code=outcome.exit_code,
            stdout=self._ledger.scrub_text(outcome.stdout),
            stderr=self._ledger.scrub_text(outcome.stderr),
            structured=self._ledger.scrub_mapping(outcome.structured),
            verified_artifacts=verification.verified_artifacts if final_ok else {},
            started_at=started_at,
            finished_at=make_timestamp(),
            error=self._ledger.scrub_text(raw_error) if raw_error else None,
        )
        self._ledger.record_event(
            kind="step.verified" if final_ok else "step.failed",
            task_id=task_id,
            payload=receipt.to_dict(),
        )
        return receipt

    def run_plan(
        self,
        plan: TaskPlan,
        *,
        workspace_dir: Path | None = None,
        checkpoint_path: Path | None = None,
        max_steps: int | None = None,
    ) -> TaskRunReport:
        """Execute ``plan`` across environments, supporting checkpoint save & resume."""
        owns_temp = workspace_dir is None
        active_workspace = (
            Path(tempfile.mkdtemp(prefix="celia-runtime-"))
            if workspace_dir is None
            else workspace_dir
        )
        active_workspace.mkdir(parents=True, exist_ok=True)

        context = TaskContext(task_id=plan.task_id, goal=plan.goal)
        receipts: list[ExecutionReceipt] = []
        completed_ids: set[str] = set()

        if checkpoint_path is not None and checkpoint_path.is_file():
            saved = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            if saved.get("task_id") != plan.task_id:
                raise ValueError("Checkpoint task_id does not match TaskPlan.task_id")
            self._ledger = EvidenceLedger(initial_rows=saved.get("ledger_rows", []))
            ctx_data = saved.get("context", {})
            context.step_outputs = dict(ctx_data.get("step_outputs", {}))
            context.verified_artifacts = dict(ctx_data.get("verified_artifacts", {}))
            context.environments_used = list(ctx_data.get("environments_used", []))
            for item in saved.get("receipts", []):
                restored = ExecutionReceipt(
                    step_id=item["step_id"],
                    environment=EnvironmentKind(item["environment"]),
                    operation=item["operation"],
                    target=ExecutionTarget(item["target"]),
                    permission_level=PermissionLevel(int(item["permission_level"])),
                    status=StepStatus(item["status"]),
                    exit_code=int(item["exit_code"]),
                    stdout=item["stdout"],
                    stderr=item["stderr"],
                    structured=item["structured"],
                    verified_artifacts=item["verified_artifacts"],
                    started_at=item["started_at"],
                    finished_at=item["finished_at"],
                    error=item.get("error"),
                    receipt_sha256=item["receipt_sha256"],
                )
                receipts.append(restored)
                completed_ids.add(restored.step_id)

        executed_this_call = 0
        try:
            for step in plan.steps:
                if step.step_id in completed_ids:
                    continue
                if max_steps is not None and executed_this_call >= max_steps:
                    break

                receipt = self.execute_step(
                    task_id=plan.task_id,
                    step=step,
                    workspace_dir=active_workspace,
                    context=context,
                )
                receipts.append(receipt)
                context.record_step(receipt)
                executed_this_call += 1

                if checkpoint_path is not None:
                    self._write_checkpoint(checkpoint_path, plan, context, receipts)

                if receipt.status == StepStatus.DENIED:
                    break
                if receipt.status == StepStatus.FAILED:
                    break
                if receipt.status == StepStatus.UNAVAILABLE and not step.continue_on_unavailable:
                    break
        finally:
            if owns_temp:
                for child in sorted(active_workspace.rglob("*"), reverse=True):
                    if child.is_file() or child.is_symlink():
                        child.unlink(missing_ok=True)
                    elif child.is_dir():
                        child.rmdir()
                active_workspace.rmdir()

        chain_ok, row_count, _ = self._ledger.check_integrity()
        overall = self._summarize_status(receipts)
        return TaskRunReport(
            task_id=plan.task_id,
            goal=plan.goal,
            overall_status=overall,
            completed_steps=len(receipts),
            total_steps=len(plan.steps),
            receipts=tuple(receipts),
            context=context.to_snapshot(),
            ledger_verified=chain_ok,
            ledger_rows=row_count,
            ledger_head_sha=self._ledger.head_sha,
        )

    def _write_checkpoint(
        self,
        checkpoint_path: Path,
        plan: TaskPlan,
        context: TaskContext,
        receipts: list[ExecutionReceipt],
    ) -> None:
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "task_id": plan.task_id,
            "goal": plan.goal,
            "context": context.to_snapshot(),
            "receipts": [r.to_dict() for r in receipts],
            "ledger_rows": self._ledger.to_rows(),
        }
        checkpoint_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    @staticmethod
    def _summarize_status(receipts: list[ExecutionReceipt]) -> StepStatus:
        if not receipts:
            return StepStatus.UNAVAILABLE
        statuses = [r.status for r in receipts]
        if StepStatus.DENIED in statuses:
            return StepStatus.DENIED
        if StepStatus.FAILED in statuses:
            return StepStatus.FAILED
        if any(s == StepStatus.VERIFIED for s in statuses):
            return StepStatus.VERIFIED
        return StepStatus.UNAVAILABLE
