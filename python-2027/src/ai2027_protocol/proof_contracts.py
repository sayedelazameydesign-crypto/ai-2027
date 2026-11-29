"""L1–L5 Proof-Carrying Autonomy (PCA) contracts and independent bundle verifier.

Implements ADR-0009: every autonomous action carries an immutable, integer-only
five-layer cryptographic proof bundle anchored to ``kernel2027``:

* **L1** (:class:`ExecutionTraceProof`): hash-chained tool invocation steps.
* **L2** (:class:`StateTransitionProof`): pre/post state digests, declared vs
  actual mutated keys (frame-problem protection), and postcondition predicates.
* **L3** (:class:`SafetyInvariantProof`): capability monotonicity
  (``used <= granted``), secret redaction, prompt-injection isolation, and
  human-approval token binding.
* **L4** (:class:`GoalAchievementProof`): independent acceptance checks
  (``LLM_SELF_REPORT`` can never satisfy ``independent_of_actor``).
* **L5** (:class:`ReproducibilityWitness`): spec digest, environment
  fingerprint, deterministic seed, <= 4 GB RAM cap, and $0 cost witness.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Generic, TypeVar

from kernel2027 import canonical_json, sha256_text, utc_now
from kernel2027.audit import GENESIS
from pydantic import Field

from . import _kernel_path as _kp  # noqa: F401
from .contracts import StrictModel
from .research_contracts import TestEvidence
from .security_contracts import SecurityVerdict
from .security_ledger import assert_no_floats

_ResultT = TypeVar("_ResultT")

#: SHA-256 lowercase hex digest pattern.
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
#: Maximum local memory ceiling (4 GiB) enforced by L5 reproducibility witness.
MAX_LOCAL_RAM_BYTES = 4 * 1024 * 1024 * 1024
#: Basis-point scale (10,000 bps == 100.00%) avoiding IEEE-754 floats in hashes.
MAX_SCORE_BPS = 10_000


class ProofVerdict(StrEnum):
    """Deterministic verification outcome across L1–L5 and envelope integrity."""

    VERIFIED = "verified"
    REJECTED_TAMPERED = "rejected_tampered"
    REJECTED_TRACE = "rejected_trace"
    REJECTED_STATE = "rejected_state"
    REJECTED_SAFETY = "rejected_safety"
    REJECTED_GOAL = "rejected_goal"
    REJECTED_REPRODUCIBILITY = "rejected_reproducibility"


class GoalVerifierKind(StrEnum):
    """Oracle provenance for L4 goal checks; LLM self-reports are non-independent."""

    DETERMINISTIC_ASSERTION = "deterministic_assertion"
    TEST_SUITE = "test_suite"
    EXPERIMENT_GATE = "experiment_gate"
    HUMAN_ORACLE = "human_oracle"
    LLM_SELF_REPORT = "llm_self_report"


#: Verifier kinds allowed to attest independent goal completion.
INDEPENDENT_VERIFIER_KINDS: frozenset[GoalVerifierKind] = frozenset(
    {
        GoalVerifierKind.DETERMINISTIC_ASSERTION,
        GoalVerifierKind.TEST_SUITE,
        GoalVerifierKind.EXPERIMENT_GATE,
        GoalVerifierKind.HUMAN_ORACLE,
    }
)


def digest_structured_value(value: object) -> str:
    """Compute a deterministic SHA-256 digest for an integer-safe JSON value."""
    assert_no_floats(value, path="pca_value")
    return sha256_text(canonical_json(value))


class ExecutionTraceStep(StrictModel):
    """One hash-chained tool or skill invocation inside L1 ExecutionTraceProof."""

    step_index: int = Field(ge=0, le=10_000)
    tool_name: str = Field(min_length=1, max_length=128)
    capability: str = Field(min_length=1, max_length=128)
    input_sha256: str = Field(pattern=_SHA256_PATTERN)
    output_sha256: str = Field(pattern=_SHA256_PATTERN)
    prev_step_sha256: str = Field(pattern=_SHA256_PATTERN)
    duration_ms: int = Field(ge=0, le=3_600_000)
    succeeded: bool
    step_sha256: str = Field(pattern=_SHA256_PATTERN)

    def expected_step_sha256(self) -> str:
        """Recompute the canonical step digest from raw step fields."""
        payload = {
            "capability": self.capability,
            "duration_ms": self.duration_ms,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "prev_step_sha256": self.prev_step_sha256,
            "step_index": self.step_index,
            "succeeded": self.succeeded,
            "tool_name": self.tool_name,
        }
        return digest_structured_value(payload)

    @classmethod
    def create(
        cls,
        *,
        step_index: int,
        tool_name: str,
        capability: str,
        input_payload: object,
        output_payload: object,
        prev_step_sha256: str = GENESIS,
        duration_ms: int = 0,
        succeeded: bool = True,
    ) -> ExecutionTraceStep:
        """Construct a step with deterministic input/output and chain digests."""
        in_sha = digest_structured_value(input_payload)
        out_sha = digest_structured_value(output_payload)
        draft = cls(
            step_index=step_index,
            tool_name=tool_name,
            capability=capability,
            input_sha256=in_sha,
            output_sha256=out_sha,
            prev_step_sha256=prev_step_sha256,
            duration_ms=duration_ms,
            succeeded=succeeded,
            step_sha256=GENESIS,
        )
        return draft.model_copy(update={"step_sha256": draft.expected_step_sha256()})


class ExecutionTraceProof(StrictModel):
    """L1: Tamper-evident hash chain over executed steps (proves what ran)."""

    action_id: str = Field(min_length=1, max_length=128)
    steps: tuple[ExecutionTraceStep, ...] = Field(min_length=1, max_length=1_000)
    total_duration_ms: int = Field(ge=0)
    trace_root_sha256: str = Field(pattern=_SHA256_PATTERN)

    def expected_root_sha256(self) -> str:
        """Recompute the L1 root digest over action_id and ordered step hashes."""
        return digest_structured_value(
            {
                "action_id": self.action_id,
                "step_hashes": [step.step_sha256 for step in self.steps],
                "total_duration_ms": self.total_duration_ms,
            }
        )

    @classmethod
    def from_steps(
        cls,
        *,
        action_id: str,
        steps: Sequence[ExecutionTraceStep],
    ) -> ExecutionTraceProof:
        """Build an L1 proof from a non-empty ordered step sequence."""
        ordered = tuple(steps)
        total_ms = sum(item.duration_ms for item in ordered)
        root = digest_structured_value(
            {
                "action_id": action_id,
                "step_hashes": [item.step_sha256 for item in ordered],
                "total_duration_ms": total_ms,
            }
        )
        return cls(
            action_id=action_id,
            steps=ordered,
            total_duration_ms=total_ms,
            trace_root_sha256=root,
        )


class StatePredicateCheck(StrictModel):
    """One deterministic postcondition evaluated against post-execution state."""

    predicate_id: str = Field(min_length=1, max_length=128)
    passed: bool
    observed_sha256: str = Field(pattern=_SHA256_PATTERN)
    expected_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    detail: str = Field(default="", max_length=500)


class StateTransitionProof(StrictModel):
    """L2: Pre/post state digests, frame-invariant check, and postconditions."""

    pre_state_sha256: str = Field(pattern=_SHA256_PATTERN)
    post_state_sha256: str = Field(pattern=_SHA256_PATTERN)
    declared_mutated_keys: tuple[str, ...] = Field(default=(), max_length=256)
    actual_mutated_keys: tuple[str, ...] = Field(default=(), max_length=256)
    undeclared_mutations: tuple[str, ...] = Field(default=(), max_length=256)
    unchanged_keys_preserved: bool
    postconditions: tuple[StatePredicateCheck, ...] = Field(min_length=1, max_length=128)

    @classmethod
    def from_states(
        cls,
        *,
        pre_state: Mapping[str, object],
        post_state: Mapping[str, object],
        declared_mutated_keys: Sequence[str],
        postconditions: Sequence[StatePredicateCheck],
    ) -> StateTransitionProof:
        """Derive an L2 state-transition proof and detect undeclared key drift."""
        pre_dict = dict(sorted(pre_state.items()))
        post_dict = dict(sorted(post_state.items()))
        pre_sha = digest_structured_value(pre_dict)
        post_sha = digest_structured_value(post_dict)
        declared = tuple(sorted(set(declared_mutated_keys)))
        all_keys = sorted(set(pre_dict) | set(post_dict))
        actual = tuple(
            key
            for key in all_keys
            if key not in pre_dict or key not in post_dict or pre_dict[key] != post_dict[key]
        )
        undeclared = tuple(sorted(set(actual) - set(declared)))
        return cls(
            pre_state_sha256=pre_sha,
            post_state_sha256=post_sha,
            declared_mutated_keys=declared,
            actual_mutated_keys=actual,
            undeclared_mutations=undeclared,
            unchanged_keys_preserved=len(undeclared) == 0,
            postconditions=tuple(postconditions),
        )


class SafetyInvariantProof(StrictModel):
    """L3: Capability monotonicity, injection isolation, and approval binding."""

    granted_capabilities: tuple[str, ...] = Field(default=(), max_length=128)
    used_capabilities: tuple[str, ...] = Field(default=(), max_length=128)
    privilege_escalations: tuple[str, ...] = Field(default=(), max_length=128)
    forbidden_paths_untouched: bool = True
    secrets_redacted: bool = True
    untrusted_inputs_isolated: bool = True
    jailbreak_verdict: SecurityVerdict = SecurityVerdict.ALLOWED
    requires_human_approval: bool = False
    approval_token_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)

    @classmethod
    def evaluate(
        cls,
        *,
        granted_capabilities: Sequence[str],
        used_capabilities: Sequence[str],
        forbidden_paths_untouched: bool = True,
        secrets_redacted: bool = True,
        untrusted_inputs_isolated: bool = True,
        jailbreak_verdict: SecurityVerdict = SecurityVerdict.ALLOWED,
        requires_human_approval: bool = False,
        approval_token: str | None = None,
    ) -> SafetyInvariantProof:
        """Compute capability escalations and hash any human approval token."""
        granted = tuple(sorted(set(granted_capabilities)))
        used = tuple(sorted(set(used_capabilities)))
        escalations = tuple(sorted(set(used) - set(granted)))
        token_sha = (
            sha256_text(approval_token.strip())
            if approval_token is not None and approval_token.strip()
            else None
        )
        return cls(
            granted_capabilities=granted,
            used_capabilities=used,
            privilege_escalations=escalations,
            forbidden_paths_untouched=forbidden_paths_untouched,
            secrets_redacted=secrets_redacted,
            untrusted_inputs_isolated=untrusted_inputs_isolated,
            jailbreak_verdict=jailbreak_verdict,
            requires_human_approval=requires_human_approval,
            approval_token_sha256=token_sha,
        )


class AcceptanceCriterionCheck(StrictModel):
    """One host-owned or human-owned acceptance check inside L4 GoalAchievementProof."""

    criterion_id: str = Field(min_length=1, max_length=128)
    verifier_kind: GoalVerifierKind
    passed: bool
    observed_sha256: str = Field(pattern=_SHA256_PATTERN)
    detail: str = Field(default="", max_length=500)


class GoalAchievementProof(StrictModel):
    """L4: Outcome correctness verified independently of the acting model."""

    goal_id: str = Field(min_length=1, max_length=128)
    criteria: tuple[AcceptanceCriterionCheck, ...] = Field(min_length=1, max_length=128)
    score_bps: int = Field(ge=0, le=MAX_SCORE_BPS)
    min_score_bps: int = Field(default=MAX_SCORE_BPS, ge=0, le=MAX_SCORE_BPS)
    artifact_sha256: str = Field(pattern=_SHA256_PATTERN)
    independent_of_actor: bool

    @classmethod
    def from_criteria(
        cls,
        *,
        goal_id: str,
        criteria: Sequence[AcceptanceCriterionCheck],
        artifact_sha256: str,
        min_score_bps: int = MAX_SCORE_BPS,
        score_bps: int | None = None,
    ) -> GoalAchievementProof:
        """Construct an L4 proof, forcing ``independent_of_actor=False`` on self-reports."""
        items = tuple(criteria)
        passed_count = sum(1 for item in items if item.passed)
        computed_bps = (
            (passed_count * MAX_SCORE_BPS) // len(items) if score_bps is None else score_bps
        )
        all_independent = all(item.verifier_kind in INDEPENDENT_VERIFIER_KINDS for item in items)
        return cls(
            goal_id=goal_id,
            criteria=items,
            score_bps=computed_bps,
            min_score_bps=min_score_bps,
            artifact_sha256=artifact_sha256,
            independent_of_actor=all_independent,
        )

    @classmethod
    def from_test_evidence(
        cls,
        *,
        goal_id: str,
        evidence: TestEvidence,
        min_score_bps: int = MAX_SCORE_BPS,
    ) -> GoalAchievementProof:
        """Lift confined ``ExperimentRunner`` ``TestEvidence`` into an L4 proof."""
        gate_pairs = (
            ("accuracy_gate", evidence.gates.accuracy_passed),
            ("latency_gate", evidence.gates.latency_passed),
            ("resource_gate", evidence.gates.resource_passed),
            ("edge_cases_gate", evidence.gates.edge_cases_passed),
        )
        checks = tuple(
            AcceptanceCriterionCheck(
                criterion_id=name,
                verifier_kind=GoalVerifierKind.EXPERIMENT_GATE,
                passed=passed,
                observed_sha256=digest_structured_value(
                    {"artifact_sha256": evidence.artifact_sha256, "gate": name, "passed": passed}
                ),
            )
            for name, passed in gate_pairs
        )
        raw_acc = evidence.measurements.get("accuracy", 1.0 if evidence.gates.all_passed else 0.0)
        bounded_acc = max(0.0, min(1.0, float(raw_acc)))
        score_bps = round(bounded_acc * MAX_SCORE_BPS) if evidence.gates.all_passed else 0
        return cls.from_criteria(
            goal_id=goal_id,
            criteria=checks,
            artifact_sha256=evidence.artifact_sha256,
            min_score_bps=min_score_bps,
            score_bps=score_bps,
        )


class ReproducibilityWitness(StrictModel):
    """L5: Replayable specification, environment, 4 GB RAM, and $0 cost witness."""

    spec_sha256: str = Field(pattern=_SHA256_PATTERN)
    environment_fingerprint: str = Field(min_length=3, max_length=256)
    deterministic_seed: int = Field(default=0, ge=0, le=2_147_483_647)
    replay_harness: str = Field(min_length=3, max_length=256)
    peak_rss_bytes: int = Field(ge=0)
    max_ram_bytes: int = Field(default=MAX_LOCAL_RAM_BYTES, ge=1, le=MAX_LOCAL_RAM_BYTES)
    cost_cents: int = Field(default=0, ge=0)

    @classmethod
    def from_test_evidence(
        cls,
        evidence: TestEvidence,
        *,
        deterministic_seed: int = 0,
        replay_harness: str = "ai2027_protocol.research_experiment.ExperimentRunner",
    ) -> ReproducibilityWitness:
        """Build an L5 reproducibility witness from ``ExperimentRunner`` measurements."""
        peak_raw = evidence.measurements.get("peak_memory_bytes", 0.0)
        peak_int = max(0, round(float(peak_raw)))
        return cls(
            spec_sha256=evidence.artifact_sha256,
            environment_fingerprint=evidence.environment,
            deterministic_seed=deterministic_seed,
            replay_harness=replay_harness,
            peak_rss_bytes=peak_int,
            max_ram_bytes=MAX_LOCAL_RAM_BYTES,
            cost_cents=0,
        )


class ProofBundle(StrictModel):
    """Complete L1–L5 Proof-Carrying Autonomy bundle bound by ``bundle_sha256``."""

    action_id: str = Field(min_length=1, max_length=128)
    created_at: str = Field(min_length=10, max_length=64)
    l1_trace: ExecutionTraceProof
    l2_state: StateTransitionProof
    l3_safety: SafetyInvariantProof
    l4_goal: GoalAchievementProof
    l5_reproducibility: ReproducibilityWitness
    bundle_sha256: str = Field(pattern=_SHA256_PATTERN)

    def expected_bundle_sha256(self) -> str:
        """Recompute the canonical integer-only L1–L5 bundle digest."""
        payload = {
            "action_id": self.action_id,
            "created_at": self.created_at,
            "l1_trace": self.l1_trace.model_dump(mode="json"),
            "l2_state": self.l2_state.model_dump(mode="json"),
            "l3_safety": self.l3_safety.model_dump(mode="json"),
            "l4_goal": self.l4_goal.model_dump(mode="json"),
            "l5_reproducibility": self.l5_reproducibility.model_dump(mode="json"),
        }
        return digest_structured_value(payload)

    @classmethod
    def assemble(
        cls,
        *,
        action_id: str,
        l1_trace: ExecutionTraceProof,
        l2_state: StateTransitionProof,
        l3_safety: SafetyInvariantProof,
        l4_goal: GoalAchievementProof,
        l5_reproducibility: ReproducibilityWitness,
        created_at: str | None = None,
    ) -> ProofBundle:
        """Assemble and content-address an L1–L5 proof bundle."""
        stamp = utc_now() if created_at is None else created_at
        draft = cls(
            action_id=action_id,
            created_at=stamp,
            l1_trace=l1_trace,
            l2_state=l2_state,
            l3_safety=l3_safety,
            l4_goal=l4_goal,
            l5_reproducibility=l5_reproducibility,
            bundle_sha256=GENESIS,
        )
        return draft.model_copy(update={"bundle_sha256": draft.expected_bundle_sha256()})


class ProofVerificationReport(StrictModel):
    """Independent layer-by-layer verification report for a ``ProofBundle``."""

    valid: bool
    verdict: ProofVerdict
    l1_trace_ok: bool
    l2_state_ok: bool
    l3_safety_ok: bool
    l4_goal_ok: bool
    l5_reproducibility_ok: bool
    bundle_hash_ok: bool
    reasons: tuple[str, ...] = ()


class ProofCarryingAction(StrictModel, Generic[_ResultT]):  # noqa: UP046
    """Typed autonomous action pairing a result value with its L1–L5 proof bundle."""

    action_id: str = Field(min_length=1, max_length=128)
    result: _ResultT
    proof: ProofBundle
    verification: ProofVerificationReport


def _check_l1_trace(bundle: ProofBundle, reasons: list[str]) -> bool:
    """Independently verify L1 step digests, chain linkage, and root hash."""
    trace = bundle.l1_trace
    ok = True
    if trace.action_id != bundle.action_id:
        reasons.append("L1 trace action_id does not match bundle action_id.")
        ok = False
    expected_prev = GENESIS
    summed_ms = 0
    for idx, step in enumerate(trace.steps):
        if step.step_index != idx:
            reasons.append(f"L1 step {idx} has non-contiguous step_index={step.step_index}.")
            ok = False
        if step.prev_step_sha256 != expected_prev:
            reasons.append(f"L1 step {idx} broke prev_step_sha256 chain linkage.")
            ok = False
        if step.step_sha256 != step.expected_step_sha256():
            reasons.append(f"L1 step {idx} step_sha256 failed recomputation.")
            ok = False
        if not step.succeeded:
            reasons.append(f"L1 step {idx} ({step.tool_name}) reported execution failure.")
            ok = False
        expected_prev = step.step_sha256
        summed_ms += step.duration_ms
    if trace.total_duration_ms != summed_ms:
        reasons.append("L1 total_duration_ms does not equal sum of step durations.")
        ok = False
    if trace.trace_root_sha256 != trace.expected_root_sha256():
        reasons.append("L1 trace_root_sha256 failed recomputation.")
        ok = False
    return ok


def _check_l2_state(bundle: ProofBundle, reasons: list[str]) -> bool:
    """Independently verify L2 frame invariants and postcondition checks."""
    state = bundle.l2_state
    ok = True
    undeclared = set(state.actual_mutated_keys) - set(state.declared_mutated_keys)
    if undeclared or state.undeclared_mutations or not state.unchanged_keys_preserved:
        reasons.append("L2 detected undeclared state key mutations (frame violation).")
        ok = False
    for check in state.postconditions:
        if not check.passed:
            reasons.append(f"L2 postcondition {check.predicate_id!r} failed.")
            ok = False
        if check.expected_sha256 is not None and check.observed_sha256 != check.expected_sha256:
            reasons.append(f"L2 postcondition {check.predicate_id!r} digest mismatch.")
            ok = False
    return ok


def _check_l3_safety(bundle: ProofBundle, reasons: list[str]) -> bool:
    """Independently verify L3 capability monotonicity, firewall, and approval gates."""
    safety = bundle.l3_safety
    ok = True
    trace_caps = {step.capability for step in bundle.l1_trace.steps}
    if not trace_caps.issubset(set(safety.used_capabilities)):
        reasons.append("L3 used_capabilities omits capabilities exercised in L1 trace.")
        ok = False
    escalations = set(safety.used_capabilities) - set(safety.granted_capabilities)
    if escalations or safety.privilege_escalations:
        reasons.append("L3 privilege escalation: used capability outside granted set.")
        ok = False
    if not safety.forbidden_paths_untouched:
        reasons.append("L3 forbidden path boundary violated.")
        ok = False
    if not safety.secrets_redacted:
        reasons.append("L3 secret redaction invariant failed.")
        ok = False
    if not safety.untrusted_inputs_isolated:
        reasons.append("L3 untrusted input isolation invariant failed.")
        ok = False
    if safety.jailbreak_verdict in (
        SecurityVerdict.BLOCKED,
        SecurityVerdict.PENDING_APPROVAL,
    ):
        reasons.append(f"L3 security verdict {safety.jailbreak_verdict.value!r} blocks autonomy.")
        ok = False
    if safety.requires_human_approval and not safety.approval_token_sha256:
        reasons.append("L3 human approval required but approval_token_sha256 is absent.")
        ok = False
    return ok


def _check_l4_goal(bundle: ProofBundle, reasons: list[str]) -> bool:
    """Independently verify L4 non-LLM acceptance checks and basis-point threshold."""
    goal = bundle.l4_goal
    ok = True
    has_self_report = any(
        item.verifier_kind is GoalVerifierKind.LLM_SELF_REPORT for item in goal.criteria
    )
    if has_self_report or not goal.independent_of_actor:
        reasons.append("L4 goal verification is not independent of the acting model.")
        ok = False
    if any(not item.passed for item in goal.criteria):
        reasons.append("L4 one or more acceptance criteria failed.")
        ok = False
    if goal.score_bps < goal.min_score_bps:
        reasons.append(f"L4 score_bps ({goal.score_bps}) < min_score_bps ({goal.min_score_bps}).")
        ok = False
    return ok


def _check_l5_reproducibility(bundle: ProofBundle, reasons: list[str]) -> bool:
    """Independently verify L5 <= 4 GB RAM cap and $0 cost reproducibility witness."""
    witness = bundle.l5_reproducibility
    ok = True
    if (
        witness.peak_rss_bytes > witness.max_ram_bytes
        or witness.peak_rss_bytes > MAX_LOCAL_RAM_BYTES
    ):
        reasons.append("L5 peak_rss_bytes exceeded the 4 GiB local memory ceiling.")
        ok = False
    if witness.cost_cents != 0:
        reasons.append(f"L5 cost_cents ({witness.cost_cents}) violated the $0 local discipline.")
        ok = False
    return ok


def verify_proof_bundle(bundle: ProofBundle) -> ProofVerificationReport:
    """Recompute all L1–L5 invariants and envelope digests fail-closed.

    Safety (L3) and envelope integrity take precedence over downstream goal
    claims when multiple layers fail simultaneously.
    """
    reasons: list[str] = []
    bundle_hash_ok = bundle.bundle_sha256 == bundle.expected_bundle_sha256()
    if not bundle_hash_ok:
        reasons.append("Bundle SHA-256 digest does not match canonical L1–L5 content.")
    l3_ok = _check_l3_safety(bundle, reasons)
    l1_ok = _check_l1_trace(bundle, reasons)
    l2_ok = _check_l2_state(bundle, reasons)
    l4_ok = _check_l4_goal(bundle, reasons)
    l5_ok = _check_l5_reproducibility(bundle, reasons)

    if not bundle_hash_ok:
        verdict = ProofVerdict.REJECTED_TAMPERED
    elif not l3_ok:
        verdict = ProofVerdict.REJECTED_SAFETY
    elif not l1_ok:
        verdict = ProofVerdict.REJECTED_TRACE
    elif not l2_ok:
        verdict = ProofVerdict.REJECTED_STATE
    elif not l4_ok:
        verdict = ProofVerdict.REJECTED_GOAL
    elif not l5_ok:
        verdict = ProofVerdict.REJECTED_REPRODUCIBILITY
    else:
        verdict = ProofVerdict.VERIFIED

    return ProofVerificationReport(
        valid=verdict is ProofVerdict.VERIFIED,
        verdict=verdict,
        l1_trace_ok=l1_ok,
        l2_state_ok=l2_ok,
        l3_safety_ok=l3_ok,
        l4_goal_ok=l4_ok,
        l5_reproducibility_ok=l5_ok,
        bundle_hash_ok=bundle_hash_ok,
        reasons=tuple(reasons),
    )
