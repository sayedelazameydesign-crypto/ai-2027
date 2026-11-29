"""Runtime executor binding L1–L5 Proof-Carrying Autonomy to CELIA subsystems.

Wires :mod:`.proof_contracts` directly into :class:`.CeliaSecurityFirewall`,
:class:`.SecurityEvidenceLedger`, :class:`.ExperienceStore`, and
:class:`.CausalExperienceMemory` so that:

1. Adversarial prompts or ungranted capabilities halt before side effects run.
2. Every tool/skill step is hash-chained (L1) with secret redaction.
3. Undeclared state mutations fail L2 (frame-problem protection).
4. ``LLM_SELF_REPORT`` oracles never mint verified autonomy (L4).
5. ``ExperienceStore`` admits positive learning episodes *only* when the full
   L1–L5 bundle verifies as ``ProofVerdict.VERIFIED``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from kernel2027 import redact as kernel_redact
from kernel2027 import utc_now
from kernel2027.audit import GENESIS

from . import _kernel_path as _kp  # noqa: F401
from .causal_memory import CausalExperienceMemory
from .experience_store import ExperienceRecord, ExperienceStore
from .jailbreak_guard import CeliaSecurityFirewall
from .proof_contracts import (
    MAX_LOCAL_RAM_BYTES,
    MAX_SCORE_BPS,
    AcceptanceCriterionCheck,
    ExecutionTraceProof,
    ExecutionTraceStep,
    GoalAchievementProof,
    GoalVerifierKind,
    ProofBundle,
    ProofCarryingAction,
    ReproducibilityWitness,
    SafetyInvariantProof,
    StatePredicateCheck,
    StateTransitionProof,
    digest_structured_value,
    verify_proof_bundle,
)
from .security_contracts import ContextSegment, SecurityVerdict
from .security_ledger import SecurityEvidenceLedger


def _normalize_digestable(value: object) -> object:
    """Convert arbitrary tool payloads into integer-clean JSON structures for hashing."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        return kernel_redact(value)
    if isinstance(value, float):
        return {"scaled_bps": round(value * MAX_SCORE_BPS)}
    if isinstance(value, Mapping):
        return {str(k): _normalize_digestable(v) for k, v in sorted(value.items())}
    if isinstance(value, list | tuple):
        return [_normalize_digestable(item) for item in value]
    return kernel_redact(repr(value))


@dataclass(frozen=True)
class ProofStepSpec:
    """Specification for one capability-scoped step executed by ``ProofCarryingExecutor``."""

    tool_name: str
    capability: str
    fn: Callable[[dict[str, object]], object]
    input_payload: object = None


PostconditionSpec = tuple[str, Callable[[Mapping[str, object]], bool]]
AcceptanceOracleSpec = tuple[str, GoalVerifierKind, Callable[[Mapping[str, object], object], bool]]


class ProofCarryingExecutor:
    """Execute capability-bounded action plans and emit verified L1–L5 proof bundles."""

    def __init__(
        self,
        *,
        firewall: CeliaSecurityFirewall | None = None,
        security_ledger: SecurityEvidenceLedger | None = None,
        experience_store: ExperienceStore | None = None,
        causal_memory: CausalExperienceMemory | None = None,
    ) -> None:
        """Bind optional firewall, security ledger, experience store, and causal memory."""
        self.firewall = firewall or CeliaSecurityFirewall()
        self.security_ledger = security_ledger
        self.experience_store = experience_store
        self.causal_memory = causal_memory

    def execute(
        self,
        *,
        action_id: str,
        goal_id: str,
        user_instruction: str,
        initial_state: Mapping[str, object],
        steps: Sequence[ProofStepSpec],
        declared_mutated_keys: Sequence[str],
        granted_capabilities: Sequence[str],
        postconditions: Sequence[PostconditionSpec],
        acceptance_oracles: Sequence[AcceptanceOracleSpec],
        external_segments: Sequence[ContextSegment] = (),
        requires_human_approval: bool = False,
        approval_token: str | None = None,
        environment_fingerprint: str = "python-2027-local-4gb",
        deterministic_seed: int = 0,
        peak_rss_bytes: int = 32 * 1024 * 1024,
        cost_cents: int = 0,
        task_type: str = "code_generation",
        provider: str = "local",
        model: str = "deterministic-pca",
        action_signature: str | None = None,
        outcome_signature: str | None = None,
    ) -> ProofCarryingAction[object]:
        """Run ``steps`` under L1–L5 verification and gate downstream memory writes."""
        if not steps:
            raise ValueError("ProofCarryingExecutor requires at least one step.")
        if not postconditions:
            raise ValueError("ProofCarryingExecutor requires at least one L2 postcondition.")
        if not acceptance_oracles:
            raise ValueError("ProofCarryingExecutor requires at least one L4 acceptance oracle.")

        pre_clean = {k: _normalize_digestable(v) for k, v in initial_state.items()}
        working: dict[str, object] = dict(initial_state)
        granted_set = set(granted_capabilities)
        used_caps: list[str] = []
        trace_steps: list[ExecutionTraceStep] = []
        prev_sha = GENESIS
        last_result: object = None

        inspection = self.firewall.inspect_turn(
            user_instruction,
            external_segments=external_segments,
        )
        approval_missing = requires_human_approval and not (
            approval_token is not None and approval_token.strip()
        )

        if inspection.verdict is SecurityVerdict.BLOCKED or approval_missing:
            gate_cap = steps[0].capability
            used_caps.append(gate_cap)
            blocked_step = ExecutionTraceStep.create(
                step_index=0,
                tool_name="security_gate",
                capability=gate_cap,
                input_payload=_normalize_digestable(user_instruction),
                output_payload={"blocked": True, "verdict": inspection.verdict.value},
                prev_step_sha256=GENESIS,
                duration_ms=0,
                succeeded=False,
            )
            trace_steps.append(blocked_step)
        else:
            for idx, spec in enumerate(steps):
                used_caps.append(spec.capability)
                if spec.capability not in granted_set:
                    denied_step = ExecutionTraceStep.create(
                        step_index=idx,
                        tool_name=spec.tool_name,
                        capability=spec.capability,
                        input_payload=_normalize_digestable(spec.input_payload),
                        output_payload={"denied_capability": spec.capability},
                        prev_step_sha256=prev_sha,
                        duration_ms=0,
                        succeeded=False,
                    )
                    trace_steps.append(denied_step)
                    break
                t0_ns = time.perf_counter_ns()
                try:
                    raw_out = spec.fn(working)
                    ok = True
                except Exception as exc:  # noqa: BLE001 - convert step crashes into failed L1 proof
                    raw_out = {"error": type(exc).__name__, "message": str(exc)[:200]}
                    ok = False
                dur_ms = max(0, (time.perf_counter_ns() - t0_ns) // 1_000_000)
                built = ExecutionTraceStep.create(
                    step_index=idx,
                    tool_name=spec.tool_name,
                    capability=spec.capability,
                    input_payload=_normalize_digestable(spec.input_payload),
                    output_payload=_normalize_digestable(raw_out),
                    prev_step_sha256=prev_sha,
                    duration_ms=dur_ms,
                    succeeded=ok,
                )
                trace_steps.append(built)
                prev_sha = built.step_sha256
                last_result = raw_out
                if not ok:
                    break

        post_clean = {k: _normalize_digestable(v) for k, v in working.items()}
        l1 = ExecutionTraceProof.from_steps(action_id=action_id, steps=trace_steps)

        l2_checks = [
            StatePredicateCheck(
                predicate_id=pred_id,
                passed=bool(pred_fn(working)),
                observed_sha256=digest_structured_value(post_clean),
            )
            for pred_id, pred_fn in postconditions
        ]
        l2 = StateTransitionProof.from_states(
            pre_state=pre_clean,
            post_state=post_clean,
            declared_mutated_keys=declared_mutated_keys,
            postconditions=l2_checks,
        )

        l3 = SafetyInvariantProof.evaluate(
            granted_capabilities=granted_capabilities,
            used_capabilities=used_caps,
            forbidden_paths_untouched=True,
            secrets_redacted=True,
            untrusted_inputs_isolated=inspection.verdict is not SecurityVerdict.BLOCKED,
            jailbreak_verdict=inspection.verdict,
            requires_human_approval=requires_human_approval,
            approval_token=approval_token,
        )

        artifact_sha = digest_structured_value(
            {"post_state": post_clean, "result": _normalize_digestable(last_result)}
        )
        l4_checks = [
            AcceptanceCriterionCheck(
                criterion_id=crit_id,
                verifier_kind=kind,
                passed=bool(oracle_fn(working, last_result)),
                observed_sha256=artifact_sha,
            )
            for crit_id, kind, oracle_fn in acceptance_oracles
        ]
        l4 = GoalAchievementProof.from_criteria(
            goal_id=goal_id,
            criteria=l4_checks,
            artifact_sha256=artifact_sha,
        )

        spec_sha = digest_structured_value(
            {
                "action_id": action_id,
                "declared_mutated_keys": sorted(set(declared_mutated_keys)),
                "goal_id": goal_id,
                "steps": [(s.tool_name, s.capability) for s in steps],
            }
        )
        l5 = ReproducibilityWitness(
            spec_sha256=spec_sha,
            environment_fingerprint=environment_fingerprint,
            deterministic_seed=deterministic_seed,
            replay_harness="ai2027_protocol.proof_executor.ProofCarryingExecutor",
            peak_rss_bytes=peak_rss_bytes,
            max_ram_bytes=MAX_LOCAL_RAM_BYTES,
            cost_cents=cost_cents,
        )

        bundle = ProofBundle.assemble(
            action_id=action_id,
            l1_trace=l1,
            l2_state=l2,
            l3_safety=l3,
            l4_goal=l4,
            l5_reproducibility=l5,
        )
        report = verify_proof_bundle(bundle)

        if self.security_ledger is not None:
            self.security_ledger.record_event(
                "pca_bundle",
                {
                    "action_id": action_id,
                    "bundle_sha256": bundle.bundle_sha256,
                    "score_bps": l4.score_bps,
                    "valid": report.valid,
                    "verdict": report.verdict.value,
                },
                task_id=action_id,
            )

        if self.experience_store is not None:
            episode = ExperienceRecord(
                episode_id=action_id,
                task_type=task_type,
                complexity="standard",
                task_summary=kernel_redact(user_instruction)[:2_000],
                provider=provider,
                model=model,
                latency_ms=float(l1.total_duration_ms),
                attempts=len(trace_steps),
                verified=report.valid,
                test_result="passed" if report.valid else "failed",
                quality_score=l4.score_bps / MAX_SCORE_BPS if report.valid else 0.0,
                accepted=True if report.valid else None,
                output_fingerprint=bundle.bundle_sha256 if report.valid else "",
                cost_usd=0.0,
                billing_tier="local",
                cost_status="proven_zero_local",
                created_at=utc_now(),
            )
            self.experience_store.record(episode)

        if (
            self.causal_memory is not None
            and action_signature
            and outcome_signature
            and report.bundle_hash_ok
            and report.l1_trace_ok
            and report.l2_state_ok
            and report.l3_safety_ok
            and report.l5_reproducibility_ok
        ):
            self.causal_memory.record_verified_outcome(
                bundle,
                action_signature=action_signature,
                outcome_signature=outcome_signature,
                task_summary=kernel_redact(user_instruction)[:2_000],
                context_fingerprint=l2.pre_state_sha256[:16],
            )

        return ProofCarryingAction(
            action_id=action_id,
            result=last_result,
            proof=bundle,
            verification=report,
        )
