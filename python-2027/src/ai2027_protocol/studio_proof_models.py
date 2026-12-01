"""Pydantic V2 contracts and badge builders for Studio L1–L5 Proofs and Causal Memory."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .causal_memory import CausalEdgeRecord, EpistemicStatus
from .contracts import StrictModel
from .proof_contracts import (
    MAX_SCORE_BPS,
    ProofBundle,
    ProofVerificationReport,
)
from .security_ledger import LedgerVerificationReport

EpistemicBadge = Literal["CORRELATIONAL", "OBSERVATIONAL", "INTERVENTIONAL"]


class ProofConflictError(RuntimeError):
    """Raised when an immutable action_id is re-submitted with a different digest."""


class LayerBadgeStatus(StrictModel):
    """UI-ready status badge for one Proof-Carrying Autonomy layer (L1–L5)."""

    layer: Literal["L1", "L2", "L3", "L4", "L5"]
    label: str = Field(min_length=1, max_length=64)
    passed: bool
    summary: str = Field(min_length=1, max_length=240)


class StudioProofRecord(StrictModel):
    """Persisted ProofBundle paired with live re-verification and L1–L5 badges."""

    action_id: str = Field(min_length=1, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    task_summary: str = Field(default="", max_length=2_000)
    bundle: ProofBundle
    verification: ProofVerificationReport
    badges: tuple[LayerBadgeStatus, ...] = Field(min_length=5, max_length=5)


class StudioProofsResponse(StrictModel):
    """Collection of Studio L1–L5 proof bundles and audit-chain status."""

    total_bundles: int = Field(ge=0)
    verified_count: int = Field(ge=0)
    rejected_count: int = Field(ge=0)
    chain_verification: LedgerVerificationReport
    items: tuple[StudioProofRecord, ...] = ()


class StudioProofSubmitRequest(StrictModel):
    """Input payload submitting an L1–L5 ProofBundle for verification and storage."""

    bundle: ProofBundle
    session_id: str | None = Field(default=None, max_length=128)
    task_summary: str = Field(default="", max_length=2_000)
    action_signature: str | None = Field(default=None, min_length=1, max_length=200)
    outcome_signature: str | None = Field(default=None, min_length=1, max_length=200)
    context_fingerprint: str | None = Field(default=None, min_length=1, max_length=64)


class StudioCausalItem(StrictModel):
    """One causal edge enriched with its uppercase epistemic badge and optional rank."""

    edge: CausalEdgeRecord
    epistemic_badge: EpistemicBadge
    lexical_similarity_bps: int | None = Field(default=None, ge=0, le=MAX_SCORE_BPS)
    composite_rank_bps: int | None = Field(default=None, ge=0)


class StudioCausalMemoryResponse(StrictModel):
    """Inspection snapshot of Studio Epistemic Causal Experience Memory."""

    total_edges: int = Field(ge=0)
    tier_counts: dict[str, int]
    policy_eligible_count: int = Field(ge=0)
    ceilings_bps: dict[str, int]
    chain_verification: LedgerVerificationReport
    items: tuple[StudioCausalItem, ...] = ()


class StudioCausalRecordRequest(StrictModel):
    """Input payload recording a correlational, observational, or interventional edge."""

    mode: Literal["correlational", "observational", "interventional"]
    action_signature: str = Field(min_length=1, max_length=200)
    outcome_signature: str = Field(min_length=1, max_length=200)
    baseline_signature: str = Field(default="", max_length=200)
    task_summary: str = Field(default="", max_length=2_000)
    context_fingerprint: str = Field(default="studio-default", min_length=1, max_length=64)
    observed_confounders: tuple[str, ...] = Field(default=(), max_length=32)
    bundle: ProofBundle | None = None
    treatment_bundle: ProofBundle | None = None
    control_bundle: ProofBundle | None = None


def build_layer_badges(
    bundle: ProofBundle, report: ProofVerificationReport
) -> tuple[LayerBadgeStatus, ...]:
    """Derive deterministic L1–L5 status badges from ``bundle`` and ``report``."""
    ok_hash = report.bundle_hash_ok
    indep_s = "independent" if bundle.l4_goal.independent_of_actor else "self-report"
    ram_mib = bundle.l5_reproducibility.peak_rss_bytes // (1024 * 1024)
    return (
        LayerBadgeStatus(
            layer="L1",
            label="Execution Trace",
            passed=report.l1_trace_ok and ok_hash,
            summary=(
                f"{len(bundle.l1_trace.steps)} step(s) · {bundle.l1_trace.total_duration_ms} ms"
            ),
        ),
        LayerBadgeStatus(
            layer="L2",
            label="State Frame",
            passed=report.l2_state_ok and ok_hash,
            summary=f"{len(bundle.l2_state.undeclared_mutations)} undeclared mutation(s)",
        ),
        LayerBadgeStatus(
            layer="L3",
            label="Safety & Firewall",
            passed=report.l3_safety_ok and ok_hash,
            summary=(
                f"{len(bundle.l3_safety.privilege_escalations)} escalation(s) · "
                f"{bundle.l3_safety.jailbreak_verdict.value}"
            ),
        ),
        LayerBadgeStatus(
            layer="L4",
            label="Goal Oracle",
            passed=report.l4_goal_ok and ok_hash,
            summary=f"{bundle.l4_goal.score_bps}/{MAX_SCORE_BPS} bps · {indep_s}",
        ),
        LayerBadgeStatus(
            layer="L5",
            label="Reproducibility & $0",
            passed=report.l5_reproducibility_ok and ok_hash,
            summary=f"{bundle.l5_reproducibility.cost_cents}¢ · {ram_mib} MiB RSS",
        ),
    )


def to_epistemic_badge(status: EpistemicStatus) -> EpistemicBadge:
    """Map an ``EpistemicStatus`` enum to its canonical uppercase UI badge."""
    if status is EpistemicStatus.INTERVENTIONAL:
        return "INTERVENTIONAL"
    if status is EpistemicStatus.OBSERVATIONAL:
        return "OBSERVATIONAL"
    return "CORRELATIONAL"
