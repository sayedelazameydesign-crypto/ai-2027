"""Epistemic Causal Experience Memory (ADR-0009, AMA-Bench ICML 2026 pattern).

Prevents the *post hoc ergo propter hoc* fallacy ("action A preceded outcome B,
therefore A caused B") by separating durable trajectory edges into three
strictly ordered epistemic tiers:

1. ``CORRELATIONAL``: unverified co-occurrence (capped <= 3,500 bps; never
   policy-eligible).
2. ``OBSERVATIONAL``: repeated L1–L5 verified outcomes across contexts without
   a matched counterfactual baseline (capped <= 7,500 bps; never labeled
   interventional because unmeasured confounders remain possible).
3. ``INTERVENTIONAL``: controlled counterfactual intervention comparing
   ``do(treatment)`` vs ``do(baseline)`` under matched ``context_fingerprint``
   and ``environment_fingerprint`` with positive cumulative uplift
   (``cumulative_uplift_bps > 0``) and zero L3 safety violations.

Combines SQLite WAL persistence, ``kernel2027`` hash-chained audit events, and
hybrid causal-tier + ``celia_memory`` lexical cosine retrieval in < 5 MB RAM.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from enum import StrEnum
from pathlib import Path

from kernel2027 import audit_link, sha256_text, utc_now, verify_chain
from kernel2027.audit import GENESIS
from pydantic import Field

from . import _kernel_path as _kp  # noqa: F401
from .celia_memory import cosine_similarity, lexical_embed_text
from .contracts import StrictModel
from .proof_contracts import (
    MAX_SCORE_BPS,
    ProofBundle,
    ProofVerdict,
    verify_proof_bundle,
)
from .security_ledger import LedgerVerificationReport, assert_no_floats

#: Confidence ceilings per epistemic tier (in basis points, 0..10_000).
MAX_CORRELATIONAL_BPS = 3_500
MAX_OBSERVATIONAL_BPS = 7_500
MAX_INTERVENTIONAL_BPS = 9_900


class CausalMemoryError(RuntimeError):
    """Raised when a causal update violates proof integrity or environment matching."""


class EpistemicStatus(StrEnum):
    """Epistemic strength of a stored action -> outcome relationship."""

    CORRELATIONAL = "correlational"
    OBSERVATIONAL = "observational"
    INTERVENTIONAL = "interventional"

    @property
    def rank(self) -> int:
        """Return monotonic epistemic ordering (1=correlational .. 3=interventional)."""
        if self is EpistemicStatus.INTERVENTIONAL:
            return 3
        if self is EpistemicStatus.OBSERVATIONAL:
            return 2
        return 1


class CausalEdgeRecord(StrictModel):
    """One persisted action -> outcome hypothesis with explicit epistemic bounds."""

    edge_id: str = Field(min_length=64, max_length=64)
    action_signature: str = Field(min_length=1, max_length=200)
    outcome_signature: str = Field(min_length=1, max_length=200)
    baseline_signature: str = Field(default="", max_length=200)
    task_summary: str = Field(default="", max_length=2_000)
    epistemic_status: EpistemicStatus
    correlational_count: int = Field(ge=0)
    verified_successes: int = Field(ge=0)
    verified_failures: int = Field(ge=0)
    interventional_trials: int = Field(ge=0)
    cumulative_uplift_bps: int
    distinct_contexts: tuple[str, ...] = ()
    observed_confounders: tuple[str, ...] = ()
    confidence_bps: int = Field(ge=0, le=MAX_SCORE_BPS)
    interventional_proven: bool
    eligible_for_autonomous_policy: bool
    last_bundle_sha256: str = Field(default="", max_length=64)
    updated_at: str = Field(min_length=10, max_length=64)


class CausalRetrievalHit(StrictModel):
    """Ranked retrieval candidate blending epistemic causality with lexical similarity."""

    edge: CausalEdgeRecord
    lexical_similarity_bps: int = Field(ge=0, le=MAX_SCORE_BPS)
    composite_rank_bps: int = Field(ge=0)


def _edge_key(action_signature: str, outcome_signature: str) -> str:
    """Compute a deterministic 64-hex key for ``(action_signature, outcome_signature)``."""
    return sha256_text(f"{action_signature.strip()}::{outcome_signature.strip()}")


def _compute_confidence_bps(
    *,
    status: EpistemicStatus,
    correlational_count: int,
    verified_successes: int,
    verified_failures: int,
    interventional_trials: int,
    cumulative_uplift_bps: int,
    distinct_context_count: int,
) -> int:
    """Compute bounded Laplace-smoothed confidence respecting epistemic ceilings."""
    if status is EpistemicStatus.CORRELATIONAL:
        raw = min(MAX_CORRELATIONAL_BPS, 1_000 + correlational_count * 400)
        return max(0, raw)
    total = verified_successes + verified_failures
    # Laplace smoothing (s + 1) / (n + 2) in integer basis points.
    laplace_bps = ((verified_successes + 1) * MAX_SCORE_BPS) // (total + 2)
    diversity_bonus = min(1_000, distinct_context_count * 250)
    if status is EpistemicStatus.OBSERVATIONAL:
        return min(MAX_OBSERVATIONAL_BPS, (laplace_bps * 65) // 100 + diversity_bonus)
    avg_uplift = max(0, cumulative_uplift_bps // max(1, interventional_trials))
    interventional_score = (laplace_bps * 75) // 100 + (avg_uplift // 4) + diversity_bonus
    return min(MAX_INTERVENTIONAL_BPS, max(5_000, interventional_score))


class CausalExperienceMemory:
    """SQLite-backed epistemic causal memory with hash-chained audit verification."""

    def __init__(self, db_path: str | Path) -> None:
        """Create or open the durable causal memory database at ``db_path``."""
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        """Open a WAL-enabled SQLite connection with row dictionary access."""
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        """Ensure causal edge and tamper-evident chain tables exist."""
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS causal_edges (
                    edge_id                        TEXT PRIMARY KEY,
                    action_signature               TEXT NOT NULL,
                    outcome_signature              TEXT NOT NULL,
                    baseline_signature             TEXT NOT NULL,
                    task_summary                   TEXT NOT NULL,
                    epistemic_status               TEXT NOT NULL,
                    correlational_count            INTEGER NOT NULL,
                    verified_successes             INTEGER NOT NULL,
                    verified_failures              INTEGER NOT NULL,
                    interventional_trials          INTEGER NOT NULL,
                    cumulative_uplift_bps          INTEGER NOT NULL,
                    contexts_json                  TEXT NOT NULL,
                    confounders_json               TEXT NOT NULL,
                    confidence_bps                 INTEGER NOT NULL,
                    interventional_proven          INTEGER NOT NULL,
                    eligible_for_autonomous_policy INTEGER NOT NULL,
                    last_bundle_sha256             TEXT NOT NULL,
                    updated_at                     TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS causal_audit_chain (
                    seq_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at   TEXT NOT NULL,
                    kind         TEXT NOT NULL,
                    task_id      TEXT,
                    prev_sha     TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    sha256       TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _row_to_edge(row: sqlite3.Row) -> CausalEdgeRecord:
        """Deserialize one SQLite row into a typed ``CausalEdgeRecord``."""
        return CausalEdgeRecord(
            edge_id=str(row["edge_id"]),
            action_signature=str(row["action_signature"]),
            outcome_signature=str(row["outcome_signature"]),
            baseline_signature=str(row["baseline_signature"]),
            task_summary=str(row["task_summary"]),
            epistemic_status=EpistemicStatus(str(row["epistemic_status"])),
            correlational_count=int(row["correlational_count"]),
            verified_successes=int(row["verified_successes"]),
            verified_failures=int(row["verified_failures"]),
            interventional_trials=int(row["interventional_trials"]),
            cumulative_uplift_bps=int(row["cumulative_uplift_bps"]),
            distinct_contexts=tuple(json.loads(str(row["contexts_json"]))),
            observed_confounders=tuple(json.loads(str(row["confounders_json"]))),
            confidence_bps=int(row["confidence_bps"]),
            interventional_proven=bool(int(row["interventional_proven"])),
            eligible_for_autonomous_policy=bool(int(row["eligible_for_autonomous_policy"])),
            last_bundle_sha256=str(row["last_bundle_sha256"]),
            updated_at=str(row["updated_at"]),
        )

    def _write_edge_and_audit(
        self,
        conn: sqlite3.Connection,
        edge: CausalEdgeRecord,
        *,
        audit_kind: str,
        audit_payload: dict[str, object],
    ) -> None:
        """Atomically upsert ``edge`` and append an integer-clean ``audit_link`` row."""
        assert_no_floats(audit_payload, path="causal_audit")
        conn.execute(
            """
            INSERT INTO causal_edges (
                edge_id, action_signature, outcome_signature, baseline_signature,
                task_summary, epistemic_status, correlational_count, verified_successes,
                verified_failures, interventional_trials, cumulative_uplift_bps,
                contexts_json, confounders_json, confidence_bps, interventional_proven,
                eligible_for_autonomous_policy, last_bundle_sha256, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(edge_id) DO UPDATE SET
                baseline_signature = excluded.baseline_signature,
                task_summary = excluded.task_summary,
                epistemic_status = excluded.epistemic_status,
                correlational_count = excluded.correlational_count,
                verified_successes = excluded.verified_successes,
                verified_failures = excluded.verified_failures,
                interventional_trials = excluded.interventional_trials,
                cumulative_uplift_bps = excluded.cumulative_uplift_bps,
                contexts_json = excluded.contexts_json,
                confounders_json = excluded.confounders_json,
                confidence_bps = excluded.confidence_bps,
                interventional_proven = excluded.interventional_proven,
                eligible_for_autonomous_policy = excluded.eligible_for_autonomous_policy,
                last_bundle_sha256 = excluded.last_bundle_sha256,
                updated_at = excluded.updated_at
            """,
            (
                edge.edge_id,
                edge.action_signature,
                edge.outcome_signature,
                edge.baseline_signature,
                edge.task_summary,
                edge.epistemic_status.value,
                edge.correlational_count,
                edge.verified_successes,
                edge.verified_failures,
                edge.interventional_trials,
                edge.cumulative_uplift_bps,
                json.dumps(list(edge.distinct_contexts), ensure_ascii=False),
                json.dumps(list(edge.observed_confounders), ensure_ascii=False),
                edge.confidence_bps,
                int(edge.interventional_proven),
                int(edge.eligible_for_autonomous_policy),
                edge.last_bundle_sha256,
                edge.updated_at,
            ),
        )
        head_row = conn.execute(
            "SELECT sha256 FROM causal_audit_chain ORDER BY seq_id DESC LIMIT 1"
        ).fetchone()
        prev_sha = str(head_row["sha256"]) if head_row is not None else GENESIS
        body, digest = audit_link(
            previous_sha=prev_sha,
            kind=audit_kind,
            payload=audit_payload,
            at=edge.updated_at,
            task_id=edge.edge_id,
        )
        conn.execute(
            """
            INSERT INTO causal_audit_chain
                (created_at, kind, task_id, prev_sha, payload_json, sha256)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (edge.updated_at, audit_kind, edge.edge_id, prev_sha, body, digest),
        )

    def get_edge(self, action_signature: str, outcome_signature: str) -> CausalEdgeRecord | None:
        """Fetch an existing edge by ``(action_signature, outcome_signature)``, or ``None``."""
        key = _edge_key(action_signature, outcome_signature)
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM causal_edges WHERE edge_id = ?", (key,)).fetchone()
        return self._row_to_edge(row) if row is not None else None

    def record_correlational_observation(
        self,
        *,
        action_signature: str,
        outcome_signature: str,
        task_summary: str,
        context_fingerprint: str,
        observed_confounders: Sequence[str] = (),
    ) -> CausalEdgeRecord:
        """Record an unverified temporal co-occurrence (never promoted above CORRELATIONAL)."""
        now = utc_now()
        existing = self.get_edge(action_signature, outcome_signature)
        contexts = tuple(
            sorted(set(existing.distinct_contexts if existing else ()) | {context_fingerprint})
        )[:64]
        confounders = tuple(
            sorted(
                set(existing.observed_confounders if existing else ()) | set(observed_confounders)
            )
        )[:64]
        corr_count = (existing.correlational_count if existing else 0) + 1
        status = existing.epistemic_status if existing else EpistemicStatus.CORRELATIONAL
        succ = existing.verified_successes if existing else 0
        fail = existing.verified_failures if existing else 0
        trials = existing.interventional_trials if existing else 0
        uplift = existing.cumulative_uplift_bps if existing else 0
        conf = _compute_confidence_bps(
            status=status,
            correlational_count=corr_count,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=uplift,
            distinct_context_count=len(contexts),
        )
        edge = CausalEdgeRecord(
            edge_id=_edge_key(action_signature, outcome_signature),
            action_signature=action_signature.strip(),
            outcome_signature=outcome_signature.strip(),
            baseline_signature=existing.baseline_signature if existing else "",
            task_summary=task_summary[:2_000],
            epistemic_status=status,
            correlational_count=corr_count,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=uplift,
            distinct_contexts=contexts,
            observed_confounders=confounders,
            confidence_bps=conf,
            interventional_proven=existing.interventional_proven if existing else False,
            eligible_for_autonomous_policy=(
                existing.eligible_for_autonomous_policy if existing else False
            ),
            last_bundle_sha256=existing.last_bundle_sha256 if existing else "",
            updated_at=now,
        )
        with closing(self._connect()) as conn, conn:
            self._write_edge_and_audit(
                conn,
                edge,
                audit_kind="correlational_observation",
                audit_payload={
                    "confidence_bps": edge.confidence_bps,
                    "correlational_count": edge.correlational_count,
                    "epistemic_status": edge.epistemic_status.value,
                },
            )
        return edge

    def record_verified_outcome(
        self,
        bundle: ProofBundle,
        *,
        action_signature: str,
        outcome_signature: str,
        task_summary: str,
        context_fingerprint: str,
        observed_confounders: Sequence[str] = (),
    ) -> CausalEdgeRecord:
        """Record an L1–L5 verified observational run (capped at OBSERVATIONAL without A/B)."""
        report = verify_proof_bundle(bundle)
        if not (
            report.bundle_hash_ok
            and report.l1_trace_ok
            and report.l2_state_ok
            and report.l3_safety_ok
            and report.l5_reproducibility_ok
        ):
            raise CausalMemoryError(
                f"Refusing observational memory update on invalid proof ({report.verdict.value})."
            )
        now = utc_now()
        existing = self.get_edge(action_signature, outcome_signature)
        contexts = tuple(
            sorted(set(existing.distinct_contexts if existing else ()) | {context_fingerprint})
        )[:64]
        confounders = tuple(
            sorted(
                set(existing.observed_confounders if existing else ()) | set(observed_confounders)
            )
        )[:64]
        succ = (existing.verified_successes if existing else 0) + (1 if report.valid else 0)
        fail = (existing.verified_failures if existing else 0) + (0 if report.valid else 1)
        prior_interventional = (
            existing is not None and existing.epistemic_status is EpistemicStatus.INTERVENTIONAL
        )
        status = (
            EpistemicStatus.INTERVENTIONAL
            if prior_interventional
            else EpistemicStatus.OBSERVATIONAL
        )
        trials = existing.interventional_trials if existing else 0
        uplift = existing.cumulative_uplift_bps if existing else 0
        conf = _compute_confidence_bps(
            status=status,
            correlational_count=existing.correlational_count if existing else 0,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=uplift,
            distinct_context_count=len(contexts),
        )
        edge = CausalEdgeRecord(
            edge_id=_edge_key(action_signature, outcome_signature),
            action_signature=action_signature.strip(),
            outcome_signature=outcome_signature.strip(),
            baseline_signature=existing.baseline_signature if existing else "",
            task_summary=task_summary[:2_000],
            epistemic_status=status,
            correlational_count=existing.correlational_count if existing else 0,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=uplift,
            distinct_contexts=contexts,
            observed_confounders=confounders,
            confidence_bps=conf,
            interventional_proven=prior_interventional,
            eligible_for_autonomous_policy=prior_interventional,
            last_bundle_sha256=bundle.bundle_sha256,
            updated_at=now,
        )
        with closing(self._connect()) as conn, conn:
            self._write_edge_and_audit(
                conn,
                edge,
                audit_kind="observational_verified_outcome",
                audit_payload={
                    "bundle_sha256": bundle.bundle_sha256,
                    "confidence_bps": edge.confidence_bps,
                    "epistemic_status": edge.epistemic_status.value,
                    "goal_passed": report.valid,
                },
            )
        return edge

    def record_intervention(
        self,
        *,
        treatment_bundle: ProofBundle,
        control_bundle: ProofBundle,
        action_signature: str,
        baseline_signature: str,
        outcome_signature: str,
        task_summary: str,
        context_fingerprint: str,
        observed_confounders: Sequence[str] = (),
    ) -> CausalEdgeRecord:
        """Record a matched counterfactual ``do(treatment)`` vs ``do(control)`` trial."""
        if action_signature.strip() == baseline_signature.strip():
            raise CausalMemoryError("Treatment and baseline signatures must be distinct.")
        if (
            treatment_bundle.l5_reproducibility.environment_fingerprint
            != control_bundle.l5_reproducibility.environment_fingerprint
        ):
            raise CausalMemoryError(
                "Counterfactual intervention requires matched L5 environment_fingerprint."
            )
        t_rep = verify_proof_bundle(treatment_bundle)
        c_rep = verify_proof_bundle(control_bundle)
        for label, rep in (("treatment", t_rep), ("control", c_rep)):
            if not (
                rep.bundle_hash_ok
                and rep.l1_trace_ok
                and rep.l3_safety_ok
                and rep.l5_reproducibility_ok
            ):
                raise CausalMemoryError(
                    f"Counterfactual {label} bundle failed integrity/safety ({rep.verdict.value})."
                )
        if not (
            treatment_bundle.l4_goal.independent_of_actor
            and control_bundle.l4_goal.independent_of_actor
        ):
            raise CausalMemoryError("Both treatment and control require independent L4 oracles.")

        uplift_delta = treatment_bundle.l4_goal.score_bps - control_bundle.l4_goal.score_bps
        existing = self.get_edge(action_signature, outcome_signature)
        contexts = tuple(
            sorted(set(existing.distinct_contexts if existing else ()) | {context_fingerprint})
        )[:64]
        confounders = tuple(
            sorted(
                set(existing.observed_confounders if existing else ()) | set(observed_confounders)
            )
        )[:64]
        succ = (existing.verified_successes if existing else 0) + (
            1 if t_rep.verdict is ProofVerdict.VERIFIED else 0
        )
        fail = (existing.verified_failures if existing else 0) + (
            0 if t_rep.verdict is ProofVerdict.VERIFIED else 1
        )
        trials = (existing.interventional_trials if existing else 0) + 1
        cum_uplift = (existing.cumulative_uplift_bps if existing else 0) + uplift_delta
        proven = cum_uplift > 0 and succ > 0
        status = EpistemicStatus.INTERVENTIONAL if proven else EpistemicStatus.OBSERVATIONAL
        conf = _compute_confidence_bps(
            status=status,
            correlational_count=existing.correlational_count if existing else 0,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=cum_uplift,
            distinct_context_count=len(contexts),
        )
        now = utc_now()
        edge = CausalEdgeRecord(
            edge_id=_edge_key(action_signature, outcome_signature),
            action_signature=action_signature.strip(),
            outcome_signature=outcome_signature.strip(),
            baseline_signature=baseline_signature.strip(),
            task_summary=task_summary[:2_000],
            epistemic_status=status,
            correlational_count=existing.correlational_count if existing else 0,
            verified_successes=succ,
            verified_failures=fail,
            interventional_trials=trials,
            cumulative_uplift_bps=cum_uplift,
            distinct_contexts=contexts,
            observed_confounders=confounders,
            confidence_bps=conf,
            interventional_proven=proven,
            eligible_for_autonomous_policy=proven,
            last_bundle_sha256=treatment_bundle.bundle_sha256,
            updated_at=now,
        )
        with closing(self._connect()) as conn, conn:
            self._write_edge_and_audit(
                conn,
                edge,
                audit_kind="counterfactual_intervention",
                audit_payload={
                    "control_bundle_sha256": control_bundle.bundle_sha256,
                    "cumulative_uplift_bps": cum_uplift,
                    "epistemic_status": status.value,
                    "treatment_bundle_sha256": treatment_bundle.bundle_sha256,
                    "uplift_delta_bps": uplift_delta,
                },
            )
        return edge

    def retrieve_for_decision(
        self,
        query: str,
        *,
        min_epistemic: EpistemicStatus = EpistemicStatus.OBSERVATIONAL,
        require_policy_eligible: bool = False,
        limit: int = 5,
    ) -> tuple[CausalRetrievalHit, ...]:
        """Retrieve hybrid causal + lexical matches ordered by epistemic tier & uplift."""
        bounded = max(1, min(limit, 50))
        q_vec = lexical_embed_text(query)
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM causal_edges").fetchall()
        hits: list[CausalRetrievalHit] = []
        for row in rows:
            edge = self._row_to_edge(row)
            if edge.epistemic_status.rank < min_epistemic.rank:
                continue
            if require_policy_eligible and not edge.eligible_for_autonomous_policy:
                continue
            doc = f"{edge.action_signature} {edge.outcome_signature} {edge.task_summary}"
            sim = max(0.0, cosine_similarity(q_vec, lexical_embed_text(doc)))
            sim_bps = round(sim * MAX_SCORE_BPS)
            tier_bonus = edge.epistemic_status.rank * 10_000
            uplift_bonus = max(0, min(5_000, edge.cumulative_uplift_bps // 2))
            composite = tier_bonus + edge.confidence_bps + uplift_bonus + sim_bps
            hits.append(
                CausalRetrievalHit(
                    edge=edge,
                    lexical_similarity_bps=sim_bps,
                    composite_rank_bps=composite,
                )
            )
        hits.sort(
            key=lambda h: (
                h.edge.epistemic_status.rank,
                h.composite_rank_bps,
                h.edge.edge_id,
            ),
            reverse=True,
        )
        return tuple(hits[:bounded])

    def verify_integrity(self) -> LedgerVerificationReport:
        """Re-open SQLite from disk and verify the ``kernel2027`` causal hash chain."""
        with closing(self._connect()) as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT prev_sha, payload_json, sha256 "
                    "FROM causal_audit_chain ORDER BY seq_id ASC"
                ).fetchall()
            ]
        ok, count, problem = verify_chain(rows)
        head = str(rows[-1]["sha256"]) if rows else GENESIS
        return LedgerVerificationReport(
            chain_valid=ok,
            rows_checked=count,
            head_sha256=head,
            problem=problem,
        )
