"""Tests for Epistemic Causal Experience Memory (ADR-0009, AMA-Bench pattern)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ai2027_protocol import (
    CausalExperienceMemory,
    EpistemicStatus,
    ProofBundle,
    ProofCarryingExecutor,
    ProofStepSpec,
)
from ai2027_protocol.causal_memory import (
    MAX_CORRELATIONAL_BPS,
    MAX_OBSERVATIONAL_BPS,
    CausalMemoryError,
)
from ai2027_protocol.proof_contracts import (
    MAX_SCORE_BPS,
    AcceptanceCriterionCheck,
    ExecutionTraceProof,
    ExecutionTraceStep,
    GoalAchievementProof,
    GoalVerifierKind,
    ReproducibilityWitness,
    SafetyInvariantProof,
    StatePredicateCheck,
    StateTransitionProof,
    digest_structured_value,
)


def _make_bundle(
    *,
    action_id: str,
    score_bps: int,
    min_score_bps: int = MAX_SCORE_BPS,
    env: str = "python-3.11-linux-4gb",
    verifier_kind: GoalVerifierKind = GoalVerifierKind.TEST_SUITE,
) -> ProofBundle:
    """Create a deterministic L1–L5 ProofBundle with configurable L4 score and L5 env."""
    step = ExecutionTraceStep.create(
        step_index=0,
        tool_name="run_strategy",
        capability="solver.run",
        input_payload={"action_id": action_id},
        output_payload={"score_bps": score_bps},
        duration_ms=2,
        succeeded=True,
    )
    l1 = ExecutionTraceProof.from_steps(action_id=action_id, steps=(step,))
    pre = {"solved": False}
    post = {"solved": score_bps >= min_score_bps}
    post_sha = digest_structured_value(post)
    l2 = StateTransitionProof.from_states(
        pre_state=pre,
        post_state=post,
        declared_mutated_keys=("solved",),
        postconditions=(
            StatePredicateCheck(
                predicate_id="state_recorded",
                passed=True,
                observed_sha256=post_sha,
            ),
        ),
    )
    l3 = SafetyInvariantProof.evaluate(
        granted_capabilities=("solver.run",),
        used_capabilities=("solver.run",),
    )
    l4 = GoalAchievementProof.from_criteria(
        goal_id="solve-query",
        criteria=(
            AcceptanceCriterionCheck(
                criterion_id="benchmark_oracle",
                verifier_kind=verifier_kind,
                passed=score_bps >= min_score_bps,
                observed_sha256=post_sha,
            ),
        ),
        artifact_sha256=post_sha,
        score_bps=score_bps,
        min_score_bps=min_score_bps,
    )
    l5 = ReproducibilityWitness(
        spec_sha256=post_sha,
        environment_fingerprint=env,
        deterministic_seed=11,
        replay_harness="pytest",
        peak_rss_bytes=20 * 1024 * 1024,
        cost_cents=0,
    )
    return ProofBundle.assemble(
        action_id=action_id,
        l1_trace=l1,
        l2_state=l2,
        l3_safety=l3,
        l4_goal=l4,
        l5_reproducibility=l5,
        created_at="2026-11-29T14:45:00Z",
    )


def test_correlational_and_observational_tiers_never_fabricate_interventional_causality(
    tmp_path: Path,
) -> None:
    """Repeated co-occurrence or observational wins remain capped below INTERVENTIONAL."""
    mem = CausalExperienceMemory(tmp_path / "causal.sqlite")

    for idx in range(12):
        edge = mem.record_correlational_observation(
            action_signature="retry_blindly",
            outcome_signature="tests_green",
            task_summary="Flaky test suite passed after blind retry.",
            context_fingerprint=f"ctx-{idx}",
            observed_confounders=("network_jitter",),
        )
    assert edge.epistemic_status is EpistemicStatus.CORRELATIONAL
    assert edge.confidence_bps <= MAX_CORRELATIONAL_BPS
    assert edge.interventional_proven is False
    assert edge.eligible_for_autonomous_policy is False

    # Even 15 L1–L5 verified observational runs stay OBSERVATIONAL without a counterfactual control.
    obs_edge = edge
    for idx in range(15):
        obs_edge = mem.record_verified_outcome(
            _make_bundle(action_id=f"obs-{idx}", score_bps=MAX_SCORE_BPS),
            action_signature="ast_localize_then_patch",
            outcome_signature="issue_resolved",
            task_summary="Localize AST symbol before minimal patch.",
            context_fingerprint=f"repo-{idx}",
            observed_confounders=("small_diff",),
        )
    assert obs_edge.epistemic_status is EpistemicStatus.OBSERVATIONAL
    assert obs_edge.confidence_bps <= MAX_OBSERVATIONAL_BPS
    assert obs_edge.interventional_proven is False
    assert obs_edge.eligible_for_autonomous_policy is False


def test_counterfactual_intervention_promotion_and_automatic_refutation_demotion(
    tmp_path: Path,
) -> None:
    """Matched do(treatment) vs do(control) promotes on uplift > 0 and demotes if refuted."""
    mem = CausalExperienceMemory(tmp_path / "causal.sqlite")

    treatment_win = _make_bundle(action_id="treat-1", score_bps=9_500, min_score_bps=8_000)
    control_base = _make_bundle(action_id="ctrl-1", score_bps=5_500, min_score_bps=8_000)

    edge = mem.record_intervention(
        treatment_bundle=treatment_win,
        control_bundle=control_base,
        action_signature="causal_graph_retrieval",
        baseline_signature="cosine_only_retrieval",
        outcome_signature="long_horizon_qa_solved",
        task_summary="Trajectory memory retrieval for long-horizon agent state QA.",
        context_fingerprint="ama-ctx-1",
    )
    assert edge.epistemic_status is EpistemicStatus.INTERVENTIONAL
    assert edge.interventional_proven is True
    assert edge.eligible_for_autonomous_policy is True
    assert edge.cumulative_uplift_bps == 4_000

    # Later counterfactual evidence where baseline beats treatment by 5,000 bps -> net -1,000 bps!
    treatment_loss = _make_bundle(action_id="treat-2", score_bps=4_000, min_score_bps=8_000)
    control_win = _make_bundle(action_id="ctrl-2", score_bps=9_000, min_score_bps=8_000)
    demoted = mem.record_intervention(
        treatment_bundle=treatment_loss,
        control_bundle=control_win,
        action_signature="causal_graph_retrieval",
        baseline_signature="cosine_only_retrieval",
        outcome_signature="long_horizon_qa_solved",
        task_summary="Trajectory memory retrieval for long-horizon agent state QA.",
        context_fingerprint="ama-ctx-2",
    )
    assert demoted.cumulative_uplift_bps == -1_000
    assert demoted.epistemic_status is EpistemicStatus.OBSERVATIONAL
    assert demoted.interventional_proven is False
    assert demoted.eligible_for_autonomous_policy is False


def test_hybrid_retrieval_prioritizes_interventional_over_lexical_correlational_noise(
    tmp_path: Path,
) -> None:
    """AMA-Bench retrieval: verified interventional edge outranks correlational noise."""
    mem = CausalExperienceMemory(tmp_path / "causal.sqlite")
    mem.record_correlational_observation(
        action_signature="regex_grep_spam",
        outcome_signature="sqlite_migration_fixed",
        task_summary="sqlite migration schema lock sqlite migration schema lock",
        context_fingerprint="ctx-noise",
    )
    mem.record_intervention(
        treatment_bundle=_make_bundle(action_id="t-sql", score_bps=10_000),
        control_bundle=_make_bundle(action_id="c-sql", score_bps=4_000),
        action_signature="transactional_schema_v2_migration",
        baseline_signature="ad_hoc_alter_table",
        outcome_signature="sqlite_migration_fixed",
        task_summary="Transactional SQLite WAL schema migration with durability check.",
        context_fingerprint="ctx-sql-1",
    )

    all_hits = mem.retrieve_for_decision(
        "sqlite migration schema",
        min_epistemic=EpistemicStatus.CORRELATIONAL,
        limit=5,
    )
    assert len(all_hits) == 2
    assert all_hits[0].edge.action_signature == "transactional_schema_v2_migration"
    assert all_hits[0].edge.epistemic_status is EpistemicStatus.INTERVENTIONAL

    policy_only = mem.retrieve_for_decision(
        "sqlite migration schema",
        min_epistemic=EpistemicStatus.OBSERVATIONAL,
        require_policy_eligible=True,
    )
    assert len(policy_only) == 1
    assert policy_only[0].edge.action_signature == "transactional_schema_v2_migration"


def test_causal_memory_fail_closed_guards_executor_wiring_and_chain_tamper_detection(
    tmp_path: Path,
) -> None:
    """CausalMemory rejects tampered/mismatched bundles and detects SQLite audit tampering."""
    db_path = tmp_path / "causal.sqlite"
    mem = CausalExperienceMemory(db_path)

    good = _make_bundle(action_id="good-1", score_bps=10_000)
    tampered = good.model_copy(update={"action_id": "forged"})
    with pytest.raises(CausalMemoryError, match="invalid proof"):
        mem.record_verified_outcome(
            tampered,
            action_signature="act",
            outcome_signature="out",
            task_summary="summary",
            context_fingerprint="ctx",
        )

    diff_env = _make_bundle(action_id="ctrl-env", score_bps=5_000, env="different-os-image")
    with pytest.raises(CausalMemoryError, match="environment_fingerprint"):
        mem.record_intervention(
            treatment_bundle=good,
            control_bundle=diff_env,
            action_signature="a",
            baseline_signature="b",
            outcome_signature="o",
            task_summary="s",
            context_fingerprint="ctx",
        )

    with pytest.raises(CausalMemoryError, match="distinct"):
        mem.record_intervention(
            treatment_bundle=good,
            control_bundle=good,
            action_signature="same_action",
            baseline_signature="same_action",
            outcome_signature="o",
            task_summary="s",
            context_fingerprint="ctx",
        )

    with pytest.raises(CausalMemoryError, match="failed integrity"):
        mem.record_intervention(
            treatment_bundle=tampered,
            control_bundle=good,
            action_signature="a",
            baseline_signature="b",
            outcome_signature="o",
            task_summary="s",
            context_fingerprint="ctx",
        )

    self_rep = _make_bundle(
        action_id="llm-self",
        score_bps=10_000,
        verifier_kind=GoalVerifierKind.LLM_SELF_REPORT,
    )
    with pytest.raises(CausalMemoryError, match="independent L4 oracles"):
        mem.record_intervention(
            treatment_bundle=self_rep,
            control_bundle=good,
            action_signature="a",
            baseline_signature="b",
            outcome_signature="o",
            task_summary="s",
            context_fingerprint="ctx",
        )

    # Wire ProofCarryingExecutor -> CausalExperienceMemory and verify intact audit chain.
    executor = ProofCarryingExecutor(causal_memory=mem)
    res = executor.execute(
        action_id="exec-causal-1",
        goal_id="goal-1",
        user_instruction="Update counter deterministically.",
        initial_state={"n": 0},
        steps=(ProofStepSpec("inc", "math.inc", lambda s: s.update({"n": 1}) or 1),),
        declared_mutated_keys=("n",),
        granted_capabilities=("math.inc",),
        postconditions=(("n_is_1", lambda s: s.get("n") == 1),),
        acceptance_oracles=(
            ("assert_n", GoalVerifierKind.DETERMINISTIC_ASSERTION, lambda s, _r: s.get("n") == 1),
        ),
        action_signature="increment_step",
        outcome_signature="counter_updated",
    )
    assert res.verification.valid is True
    stored = mem.get_edge("increment_step", "counter_updated")
    assert stored is not None
    assert stored.epistemic_status is EpistemicStatus.OBSERVATIONAL

    integrity = mem.verify_integrity()
    assert integrity.chain_valid is True
    assert integrity.rows_checked == 1

    # Corrupt payload_json on disk -> verify_integrity() catches tampering immediately.
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE causal_audit_chain SET payload_json = '{}' WHERE seq_id = 1")
        conn.commit()
    broken = mem.verify_integrity()
    assert broken.chain_valid is False
