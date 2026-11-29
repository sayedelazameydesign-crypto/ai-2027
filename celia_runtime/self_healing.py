"""AST-Guarded SelfHealingExecutor backed by ``celia_runtime`` & SQLite Registry.

Coordinates:
  - Zero-token capability reuse from ``CapabilityRegistry`` (requiring explicit
    human promotion by default).
  - ``AutonomousScout`` open-source/stdlib discovery cached in SQLite.
  - ``ZeroCostSynthesizerRouter`` failover across $0 synthesis providers.
  - ``AstSafetyGate`` pre-execution validation under ``stdlib_first_gated_pip``.
  - ``TaskOrchestrator`` confined Python sandbox execution (``timeout_s=10.0``,
    stripped host secrets, independent SHA-256 artifact verification) with up to
    ``max_heal_attempts=2`` bounded repair iterations.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
import tempfile
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import redact, require_safe_id

from .adapters import register_default_adapters
from .ast_guard import AstSafetyGate
from .contracts import (
    EnvironmentKind,
    ExecutionTarget,
    PermissionLevel,
    StepStatus,
    TaskStep,
)
from .ledger import EvidenceLedger
from .manager import EnvironmentManager, build_default_memory_profile
from .orchestrator import TaskContext, TaskOrchestrator
from .permissions import PermissionGateway
from .registry import (
    ApprovalNotificationCard,
    CapabilityRecord,
    CapabilityRegistry,
    CapabilityStatus,
)
from .scout import AutonomousScout, ScoutSolution
from .synthesizer_router import (
    MAX_SPEND_USD,
    ProviderExhaustedError,
    SynthesisPrompt,
    SynthesisResult,
    SynthesizerCallable,
    ZeroCostProviderSpec,
    ZeroCostSynthesizerRouter,
    build_default_zero_cost_specs,
)

__all__ = [
    "MAX_SPEND_USD",
    "ProviderExhaustedError",
    "SelfHealingExecutor",
    "SelfHealingOutcome",
    "SynthesisPrompt",
    "SynthesisResult",
    "SynthesizerCallable",
    "ZeroCostProviderSpec",
    "ZeroCostSynthesizerRouter",
    "build_default_zero_cost_specs",
]


@dataclass(frozen=True)
class SelfHealingOutcome:
    """End-to-end execution, verification, and governance result."""

    ok: bool
    capability_name: str
    reused_from_registry: bool
    provider_used: str
    attempts_used: int
    capability_status: CapabilityStatus | None
    code_sha256: str
    stdout: str
    result_payload: Mapping[str, Any] = field(default_factory=dict)
    failover_errors: tuple[str, ...] = ()
    heal_history: tuple[str, ...] = ()
    pending_approval_card: ApprovalNotificationCard | None = None
    ledger_verified: bool = True
    ledger_receipt_sha256: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "capability_name": self.capability_name,
            "reused_from_registry": self.reused_from_registry,
            "provider_used": self.provider_used,
            "attempts_used": self.attempts_used,
            "capability_status": self.capability_status.value if self.capability_status else None,
            "code_sha256": self.code_sha256,
            "stdout": self.stdout,
            "result_payload": dict(self.result_payload),
            "failover_errors": list(self.failover_errors),
            "heal_history": list(self.heal_history),
            "pending_approval_card": (
                self.pending_approval_card.to_dict() if self.pending_approval_card else None
            ),
            "ledger_verified": self.ledger_verified,
            "ledger_receipt_sha256": self.ledger_receipt_sha256,
            "error": self.error,
        }


class SelfHealingExecutor:
    """Autonomous Scout + AST Gate + Confined Sandbox + Bounded Self-Healing + SQLite Registry."""

    def __init__(
        self,
        *,
        registry: CapabilityRegistry,
        scout: AutonomousScout,
        router: ZeroCostSynthesizerRouter,
        orchestrator: TaskOrchestrator | None = None,
        ledger: EvidenceLedger | None = None,
        ast_gate: AstSafetyGate | None = None,
        max_heal_attempts: int = 2,
        sandbox_timeout_s: float = 10.0,
    ) -> None:
        if max_heal_attempts < 0 or max_heal_attempts > 5:
            raise ValueError("max_heal_attempts must be between 0 and 5")
        if sandbox_timeout_s <= 0 or sandbox_timeout_s > 60:
            raise ValueError("sandbox_timeout_s must be in (0, 60]")
        self._registry = registry
        self._scout = scout
        self._router = router
        self._ast_gate = ast_gate or AstSafetyGate()
        self._max_heal_attempts = max_heal_attempts
        self._sandbox_timeout_s = sandbox_timeout_s

        if orchestrator is None:
            manager = register_default_adapters(
                EnvironmentManager(memory_profile=build_default_memory_profile(4096))
            )
            gateway = PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC)
            self._orchestrator = TaskOrchestrator(
                manager=manager,
                permissions=gateway,
                ledger=ledger,
            )
        else:
            self._orchestrator = orchestrator

    @property
    def ledger(self) -> EvidenceLedger:
        return self._orchestrator.ledger

    def _is_ledger_intact(self) -> bool:
        self.ledger.assert_integrity()
        return True

    def solve_or_reuse(
        self,
        *,
        capability_name: str,
        task_description: str,
        input_data: Mapping[str, Any] | None = None,
        require_promoted_for_reuse: bool = True,
        expect_result_json: bool = True,
    ) -> SelfHealingOutcome:
        """Reuse an approved capability at 0 tokens, or discover + synthesize + sandbox-verify."""
        require_safe_id(capability_name, where="SelfHealingExecutor.capability_name")

        cached_cap = self._registry.get_reusable_capability(
            capability_name,
            require_promoted=require_promoted_for_reuse,
        )
        if cached_cap is not None:
            return self._execute_cached_capability(
                record=cached_cap,
                input_data=input_data,
                expect_result_json=expect_result_json,
            )

        solution = self._resolve_scout_solution(task_description)
        self.ledger.record_event(
            kind="capability.scouted",
            task_id=capability_name,
            payload={
                "gap_key": solution.gap_key,
                "tool_name": solution.tool_name,
                "stdlib_modules": list(solution.stdlib_modules),
                "gated_pip_count": len(solution.gated_pip_suggestions),
            },
        )

        heal_history: list[str] = []
        all_failover_errors: list[str] = []
        previous_code = ""
        previous_error = ""
        total_tries = 1 + self._max_heal_attempts

        for attempt_idx in range(total_tries):
            prompt = SynthesisPrompt(
                capability_name=capability_name,
                task_description=task_description,
                doc_summary=solution.doc_summary,
                stdlib_modules=solution.stdlib_modules,
                attempt_index=attempt_idx,
                previous_code=previous_code,
                previous_error=previous_error,
                expect_result_json=expect_result_json,
            )
            try:
                syn = self._router.synthesize(prompt)
            except ProviderExhaustedError as exc:
                err_text = redact(str(exc))
                self.ledger.record_event(
                    kind="capability.provider_exhausted",
                    task_id=capability_name,
                    payload={"attempt": attempt_idx + 1, "error": err_text},
                )
                return SelfHealingOutcome(
                    ok=False,
                    capability_name=capability_name,
                    reused_from_registry=False,
                    provider_used="none",
                    attempts_used=attempt_idx + 1,
                    capability_status=None,
                    code_sha256="",
                    stdout="",
                    failover_errors=tuple(all_failover_errors),
                    heal_history=tuple(heal_history),
                    ledger_verified=self._is_ledger_intact(),
                    error=err_text,
                )

            all_failover_errors.extend(syn.failover_errors)
            ast_report = self._ast_gate.inspect(syn.code)
            if not ast_report.ok:
                violation_msg = "AST safety check failed: " + "; ".join(ast_report.violations)
                heal_history.append(f"attempt {attempt_idx + 1} ({syn.provider_id}): {violation_msg}")
                self.ledger.record_event(
                    kind="capability.ast_rejected",
                    task_id=capability_name,
                    payload={
                        "attempt": attempt_idx + 1,
                        "provider": syn.provider_id,
                        "violations": list(ast_report.violations),
                    },
                )
                previous_code = syn.code
                previous_error = violation_msg
                continue

            sandbox_run = self._run_in_confined_sandbox(
                capability_name=capability_name,
                step_id=f"synth_try_{attempt_idx + 1}",
                code=syn.code,
                input_data=input_data,
                expect_result_json=expect_result_json,
            )
            if sandbox_run["ok"]:
                saved = self._registry.register_sandbox_verified(
                    capability_name=capability_name,
                    task_description=task_description,
                    code=syn.code,
                    source_url=solution.source_url,
                    stdlib_only=ast_report.stdlib_only,
                    gated_pip_suggestions=solution.gated_pip_suggestions,
                    ledger_receipt_sha256=sandbox_run["receipt_sha256"],
                )
                approval_card = (
                    self._registry.build_approval_card(capability_name)
                    if saved.status == CapabilityStatus.SANDBOX_VERIFIED
                    else None
                )
                return SelfHealingOutcome(
                    ok=True,
                    capability_name=capability_name,
                    reused_from_registry=False,
                    provider_used=syn.provider_id,
                    attempts_used=attempt_idx + 1,
                    capability_status=saved.status,
                    code_sha256=saved.code_sha256,
                    stdout=sandbox_run["stdout"],
                    result_payload=sandbox_run["result_payload"],
                    failover_errors=tuple(all_failover_errors),
                    heal_history=tuple(heal_history),
                    pending_approval_card=approval_card,
                    ledger_verified=self._is_ledger_intact(),
                    ledger_receipt_sha256=sandbox_run["receipt_sha256"],
                )

            exec_err = sandbox_run["error"]
            heal_history.append(f"attempt {attempt_idx + 1} ({syn.provider_id}): {exec_err}")
            previous_code = syn.code
            previous_error = exec_err

        exhausted_msg = (
            f"Self-healing exhausted after {total_tries} attempts: "
            + (" | ".join(heal_history) if heal_history else "unknown failure")
        )
        self.ledger.record_event(
            kind="capability.heal_exhausted",
            task_id=capability_name,
            payload={"attempts": total_tries, "history": heal_history},
        )
        return SelfHealingOutcome(
            ok=False,
            capability_name=capability_name,
            reused_from_registry=False,
            provider_used="exhausted",
            attempts_used=total_tries,
            capability_status=None,
            code_sha256=self._ast_gate.inspect(previous_code).code_sha256 if previous_code else "",
            stdout="",
            failover_errors=tuple(all_failover_errors),
            heal_history=tuple(heal_history),
            ledger_verified=self._is_ledger_intact(),
            error=exhausted_msg,
        )

    def _resolve_scout_solution(self, task_description: str) -> ScoutSolution:
        gap_key = self._scout.compute_gap_key(task_description)
        persisted = self._registry.load_scout_solution(gap_key)
        if persisted is not None:
            self._scout.seed_cache(persisted)
            return persisted
        discovered = self._scout.discover_solution(task_description)
        self._registry.save_scout_solution(discovered)
        return discovered

    def _execute_cached_capability(
        self,
        *,
        record: CapabilityRecord,
        input_data: Mapping[str, Any] | None,
        expect_result_json: bool,
    ) -> SelfHealingOutcome:
        ast_report = self._ast_gate.inspect(record.code)
        if not ast_report.ok:
            self._registry.quarantine_capability(
                record.capability_name,
                reason="Stored code failed AST safety re-verification",
            )
            return SelfHealingOutcome(
                ok=False,
                capability_name=record.capability_name,
                reused_from_registry=True,
                provider_used="sqlite_registry_cache",
                attempts_used=1,
                capability_status=CapabilityStatus.QUARANTINED,
                code_sha256=record.code_sha256,
                stdout="",
                ledger_verified=self._is_ledger_intact(),
                error="Cached capability failed AST re-verification and was quarantined",
            )

        sandbox_run = self._run_in_confined_sandbox(
            capability_name=record.capability_name,
            step_id="registry_reuse",
            code=record.code,
            input_data=input_data,
            expect_result_json=expect_result_json,
        )
        self._registry.record_reuse_outcome(record.capability_name, succeeded=bool(sandbox_run["ok"]))
        return SelfHealingOutcome(
            ok=bool(sandbox_run["ok"]),
            capability_name=record.capability_name,
            reused_from_registry=True,
            provider_used="sqlite_registry_cache",
            attempts_used=1,
            capability_status=record.status,
            code_sha256=record.code_sha256,
            stdout=sandbox_run["stdout"],
            result_payload=sandbox_run["result_payload"],
            ledger_verified=self._is_ledger_intact(),
            ledger_receipt_sha256=sandbox_run["receipt_sha256"],
            error=sandbox_run["error"],
        )

    def _run_in_confined_sandbox(
        self,
        *,
        capability_name: str,
        step_id: str,
        code: str,
        input_data: Mapping[str, Any] | None,
        expect_result_json: bool,
    ) -> dict[str, Any]:
        expected_artifacts = ("result.json",) if expect_result_json else ()
        step = TaskStep(
            step_id=step_id,
            environment=EnvironmentKind.PYTHON,
            operation="run_code",
            params={"script_path": "capability_entry.py", "code": code},
            required_level=PermissionLevel.SANDBOX_EXEC,
            preferred_target=ExecutionTarget.ISOLATED_SANDBOX,
            expected_artifacts=expected_artifacts,
            timeout_s=self._sandbox_timeout_s,
        )
        ctx = TaskContext(task_id=capability_name, goal=f"Execute capability {capability_name}")
        with tempfile.TemporaryDirectory(prefix="celia-cap-sandbox-") as raw_tmp:
            ws = Path(raw_tmp)
            if input_data is not None:
                (ws / "input.json").write_text(
                    json.dumps(dict(input_data), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            receipt = self._orchestrator.execute_step(
                task_id=capability_name,
                step=step,
                workspace_dir=ws,
                context=ctx,
            )
            result_payload: dict[str, Any] = {}
            res_file = ws / "result.json"
            if receipt.status == StepStatus.VERIFIED and expect_result_json and res_file.is_file():
                try:
                    loaded = json.loads(res_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, Mapping):
                        result_payload = dict(loaded)
                    else:
                        result_payload = {"value": loaded}
                except ValueError as exc:
                    return {
                        "ok": False,
                        "stdout": receipt.stdout,
                        "result_payload": {},
                        "receipt_sha256": receipt.receipt_sha256,
                        "error": f"result.json is not valid JSON: {redact(str(exc))}",
                    }

            if receipt.status == StepStatus.VERIFIED:
                return {
                    "ok": True,
                    "stdout": receipt.stdout,
                    "result_payload": result_payload,
                    "receipt_sha256": receipt.receipt_sha256,
                    "error": "",
                }

            err_parts = [p for p in (receipt.error, receipt.stderr) if p]
            return {
                "ok": False,
                "stdout": receipt.stdout,
                "result_payload": {},
                "receipt_sha256": receipt.receipt_sha256,
                "error": redact(" | ".join(err_parts) or f"Sandbox status={receipt.status.value}"),
            }
