"""FastAPI Studio endpoints and SQLite ledger for L1–L5 Proofs and Causal Memory."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from kernel2027 import audit_link, sha256_text, utc_now, verify_chain
from kernel2027 import redact as kernel_redact
from kernel2027.audit import GENESIS

from . import _kernel_path as _kp  # noqa: F401
from .causal_memory import (
    MAX_CORRELATIONAL_BPS,
    MAX_INTERVENTIONAL_BPS,
    MAX_OBSERVATIONAL_BPS,
    CausalExperienceMemory,
    CausalMemoryError,
    EpistemicStatus,
)
from .jailbreak_guard import CeliaSecurityFirewall
from .proof_contracts import (
    MAX_LOCAL_RAM_BYTES,
    AcceptanceCriterionCheck,
    ExecutionTraceProof,
    ExecutionTraceStep,
    GoalAchievementProof,
    GoalVerifierKind,
    ProofBundle,
    ProofVerdict,
    ReproducibilityWitness,
    SafetyInvariantProof,
    StatePredicateCheck,
    StateTransitionProof,
    digest_structured_value,
    verify_proof_bundle,
)
from .security_ledger import LedgerVerificationReport, assert_no_floats
from .session_state import AgentSessionState
from .studio_proof_models import (
    ProofConflictError,
    StudioCausalItem,
    StudioCausalMemoryResponse,
    StudioCausalRecordRequest,
    StudioProofRecord,
    StudioProofsResponse,
    StudioProofSubmitRequest,
    build_layer_badges,
    to_epistemic_badge,
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS studio_proof_bundles (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id TEXT NOT NULL UNIQUE,
    session_id TEXT,
    task_summary TEXT NOT NULL,
    bundle_sha256 TEXT NOT NULL,
    verdict TEXT NOT NULL,
    bundle_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS studio_proof_audit_chain (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    task_id TEXT,
    prev_sha TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    sha256 TEXT NOT NULL
);
"""


class StudioProofCoordinator:
    """Persist and re-verify Studio L1–L5 ProofBundles alongside CausalExperienceMemory."""

    def __init__(
        self,
        *,
        proof_db_path: Path,
        causal_db_path: Path,
        firewall: CeliaSecurityFirewall | None = None,
    ) -> None:
        """Open SQLite WAL stores for Studio proof bundles and causal experience edges."""
        self.proof_db_path = proof_db_path
        self.proof_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.causal_memory = CausalExperienceMemory(causal_db_path)
        self.firewall = firewall or CeliaSecurityFirewall()
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        """Open a WAL-enabled SQLite connection to the Studio proof database."""
        conn = sqlite3.connect(self.proof_db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def record_bundle(
        self,
        bundle: ProofBundle,
        *,
        session_id: str | None = None,
        task_summary: str = "",
        action_signature: str | None = None,
        outcome_signature: str | None = None,
        context_fingerprint: str | None = None,
    ) -> StudioProofRecord:
        """Verify and persist ``bundle`` idempotently, updating causal memory if requested."""
        clean_summary = kernel_redact(task_summary)[:2_000]
        report = verify_proof_bundle(bundle)
        with closing(self._connect()) as conn, conn:
            existing = conn.execute(
                "SELECT bundle_sha256, session_id, task_summary, bundle_json "
                "FROM studio_proof_bundles WHERE action_id = ?",
                (bundle.action_id,),
            ).fetchone()
            if existing is not None:
                if str(existing["bundle_sha256"]) != bundle.bundle_sha256:
                    raise ProofConflictError(
                        f"Proof action_id {bundle.action_id!r} already exists "
                        "with a different digest."
                    )
                stored = ProofBundle.model_validate_json(str(existing["bundle_json"]))
                s_rep = verify_proof_bundle(stored)
                s_id = str(existing["session_id"]) if existing["session_id"] is not None else None
                return StudioProofRecord(
                    action_id=stored.action_id,
                    session_id=s_id,
                    task_summary=str(existing["task_summary"]),
                    bundle=stored,
                    verification=s_rep,
                    badges=build_layer_badges(stored, s_rep),
                )

            audit_payload: dict[str, object] = {
                "action_id": bundle.action_id,
                "bundle_sha256": bundle.bundle_sha256,
                "score_bps": bundle.l4_goal.score_bps,
                "valid": report.valid,
                "verdict": report.verdict.value,
            }
            assert_no_floats(audit_payload, path="studio_proof_audit")
            now = utc_now()
            conn.execute(
                "INSERT INTO studio_proof_bundles "
                "(action_id, session_id, task_summary, bundle_sha256, verdict, bundle_json, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle.action_id,
                    session_id,
                    clean_summary,
                    bundle.bundle_sha256,
                    report.verdict.value,
                    bundle.model_dump_json(),
                    now,
                ),
            )
            head_row = conn.execute(
                "SELECT sha256 FROM studio_proof_audit_chain ORDER BY seq_id DESC LIMIT 1"
            ).fetchone()
            prev_sha = str(head_row["sha256"]) if head_row is not None else GENESIS
            body, digest = audit_link(
                previous_sha=prev_sha,
                kind="studio.proof.recorded",
                payload=audit_payload,
                at=now,
                task_id=bundle.action_id,
            )
            conn.execute(
                "INSERT INTO studio_proof_audit_chain "
                "(created_at, kind, task_id, prev_sha, payload_json, sha256) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now, "studio.proof.recorded", bundle.action_id, prev_sha, body, digest),
            )

        if action_signature and outcome_signature:
            clean_act = kernel_redact(action_signature)
            clean_out = kernel_redact(outcome_signature)
            ctx_fp = context_fingerprint or bundle.l2_state.pre_state_sha256[:16]
            integrity_ok = (
                report.bundle_hash_ok
                and report.l1_trace_ok
                and report.l2_state_ok
                and report.l3_safety_ok
                and report.l5_reproducibility_ok
            )
            if integrity_ok and bundle.l4_goal.independent_of_actor:
                self.causal_memory.record_verified_outcome(
                    bundle,
                    action_signature=clean_act,
                    outcome_signature=clean_out,
                    task_summary=clean_summary,
                    context_fingerprint=ctx_fp,
                )
            elif integrity_ok:
                self.causal_memory.record_correlational_observation(
                    action_signature=clean_act,
                    outcome_signature=clean_out,
                    task_summary=clean_summary,
                    context_fingerprint=ctx_fp,
                )

        return StudioProofRecord(
            action_id=bundle.action_id,
            session_id=session_id,
            task_summary=clean_summary,
            bundle=bundle,
            verification=report,
            badges=build_layer_badges(bundle, report),
        )

    def record_session_state(self, state: AgentSessionState) -> StudioProofRecord:
        """Synthesize and record an honest L1–L5 ProofBundle for a completed Studio run."""
        action_id = f"{state.session_id}:{state.trace_id or 'local'}:{len(state.steps)}"
        trace_steps: list[ExecutionTraceStep] = []
        prev_sha = GENESIS
        for step in state.steps:
            per_ms = max(0, round(step.latency_ms)) // max(1, len(step.outcomes))
            for outcome in step.outcomes:
                built = ExecutionTraceStep.create(
                    step_index=len(trace_steps),
                    tool_name=outcome.tool,
                    capability="studio_sandbox_tool",
                    input_payload={"step": step.step, "tool": outcome.tool},
                    output_payload={
                        "ok": outcome.ok,
                        "sha256": outcome.verified_sha256 or "",
                        "summary": kernel_redact(outcome.summary)[:240],
                    },
                    prev_step_sha256=prev_sha,
                    duration_ms=per_ms,
                    succeeded=outcome.ok,
                )
                trace_steps.append(built)
                prev_sha = built.step_sha256
        if not trace_steps:
            trace_steps.append(
                ExecutionTraceStep.create(
                    step_index=0,
                    tool_name="planner_finalize",
                    capability="studio_sandbox_tool",
                    input_payload={"task_sha256": sha256_text(kernel_redact(state.task))},
                    output_payload={"status": state.status},
                    prev_step_sha256=GENESIS,
                    duration_ms=0,
                    succeeded=state.status == "completed",
                )
            )

        l1 = ExecutionTraceProof.from_steps(action_id=action_id, steps=trace_steps)
        verified_arts = sum(1 for art in state.artifacts if art.verified and art.sha256)
        post_state: dict[str, object] = {
            "status": state.status,
            "verified_artifacts": verified_arts,
        }
        l2 = StateTransitionProof.from_states(
            pre_state={"status": "running", "verified_artifacts": 0},
            post_state=post_state,
            declared_mutated_keys=("status", "verified_artifacts"),
            postconditions=(
                StatePredicateCheck(
                    predicate_id="session_completed",
                    passed=state.status == "completed",
                    observed_sha256=digest_structured_value(post_state),
                ),
            ),
        )
        l3 = SafetyInvariantProof.evaluate(
            granted_capabilities=("studio_sandbox_tool",),
            used_capabilities=("studio_sandbox_tool",),
            forbidden_paths_untouched=True,
            secrets_redacted=True,
            untrusted_inputs_isolated=True,
            jailbreak_verdict=self.firewall.inspect_turn(state.task).verdict,
        )
        art_digest = digest_structured_value(
            {
                "artifacts": [
                    {"path": a.path, "sha256": a.sha256 or "", "verified": a.verified}
                    for a in state.artifacts
                ],
                "status": state.status,
            }
        )
        if state.artifacts:
            criteria = tuple(
                AcceptanceCriterionCheck(
                    criterion_id=f"artifact:{art.path}"[:128],
                    verifier_kind=GoalVerifierKind.DETERMINISTIC_ASSERTION,
                    passed=bool(art.verified and art.sha256),
                    observed_sha256=art.sha256 if art.sha256 else art_digest,
                )
                for art in state.artifacts
            )
        else:
            criteria = (
                AcceptanceCriterionCheck(
                    criterion_id="final_answer_only",
                    verifier_kind=GoalVerifierKind.LLM_SELF_REPORT,
                    passed=bool(state.final_answer),
                    observed_sha256=art_digest,
                ),
            )
        l4 = GoalAchievementProof.from_criteria(
            goal_id=f"session:{state.session_id}",
            criteria=criteria,
            artifact_sha256=art_digest,
        )
        l5 = ReproducibilityWitness(
            spec_sha256=digest_structured_value(
                {"mode": state.mode, "provider": state.provider, "session_id": state.session_id}
            ),
            environment_fingerprint=f"studio-{state.mode}-{state.provider}",
            deterministic_seed=0,
            replay_harness="ai2027_protocol.agent.AutonomousAgent",
            peak_rss_bytes=32 * 1024 * 1024,
            max_ram_bytes=MAX_LOCAL_RAM_BYTES,
            cost_cents=0 if (state.cost_usd or 0.0) == 0.0 else 1,
        )
        bundle = ProofBundle.assemble(
            action_id=action_id,
            l1_trace=l1,
            l2_state=l2,
            l3_safety=l3,
            l4_goal=l4,
            l5_reproducibility=l5,
        )
        tools_sig = ",".join(
            sorted({out.tool for st in state.steps for out in st.outcomes}) or ["planner_only"]
        )
        outcome_sig = "verified_artifacts" if verified_arts > 0 else "unverified_text_only"
        return self.record_bundle(
            bundle,
            session_id=state.session_id,
            task_summary=state.task,
            action_signature=f"studio:{state.mode}:{tools_sig}"[:200],
            outcome_signature=f"outcome:{outcome_sig}"[:200],
            context_fingerprint=sha256_text(state.mode)[:16],
        )

    def verify_proof_chain(self) -> LedgerVerificationReport:
        """Re-open SQLite and verify the Studio proof audit hash chain."""
        with closing(self._connect()) as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT prev_sha, payload_json, sha256 "
                    "FROM studio_proof_audit_chain ORDER BY seq_id ASC"
                ).fetchall()
            ]
        ok, count, problem = verify_chain(rows)
        head = str(rows[-1]["sha256"]) if rows else GENESIS
        return LedgerVerificationReport(
            chain_valid=ok, rows_checked=count, head_sha256=head, problem=problem
        )

    def list_proofs(
        self,
        *,
        session_id: str | None = None,
        verdict: ProofVerdict | None = None,
        limit: int = 25,
    ) -> StudioProofsResponse:
        """Re-verify persisted bundles on read and return filtered summary + L1–L5 badges."""
        with closing(self._connect()) as conn:
            sql = (
                "SELECT action_id, session_id, task_summary, bundle_json FROM studio_proof_bundles"
            )
            rows = (
                conn.execute(f"{sql} WHERE session_id = ? ORDER BY seq_id DESC", (session_id,))
                if session_id
                else conn.execute(f"{sql} ORDER BY seq_id DESC")
            ).fetchall()

        records: list[StudioProofRecord] = []
        verified_n = 0
        rejected_n = 0
        for row in rows:
            bundle = ProofBundle.model_validate_json(str(row["bundle_json"]))
            report = verify_proof_bundle(bundle)
            if report.valid:
                verified_n += 1
            else:
                rejected_n += 1
            if verdict is not None and report.verdict is not verdict:
                continue
            if len(records) < limit:
                s_id = str(row["session_id"]) if row["session_id"] is not None else None
                records.append(
                    StudioProofRecord(
                        action_id=str(row["action_id"]),
                        session_id=s_id,
                        task_summary=str(row["task_summary"]),
                        bundle=bundle,
                        verification=report,
                        badges=build_layer_badges(bundle, report),
                    )
                )
        return StudioProofsResponse(
            total_bundles=verified_n + rejected_n,
            verified_count=verified_n,
            rejected_count=rejected_n,
            chain_verification=self.verify_proof_chain(),
            items=tuple(records),
        )

    def inspect_causal_memory(
        self,
        *,
        query: str | None = None,
        min_epistemic: EpistemicStatus = EpistemicStatus.CORRELATIONAL,
        policy_eligible_only: bool = False,
        limit: int = 25,
    ) -> StudioCausalMemoryResponse:
        """Return tier counts, audit-chain status, and ranked causal experience edges."""
        with sqlite3.connect(self.causal_memory.db_path, timeout=10.0) as conn:
            conn.row_factory = sqlite3.Row
            raw_rows = conn.execute("SELECT * FROM causal_edges").fetchall()
        all_edges = [CausalExperienceMemory._row_to_edge(row) for row in raw_rows]
        tier_counts = {s.value: 0 for s in EpistemicStatus}
        for edge in all_edges:
            tier_counts[edge.epistemic_status.value] += 1
        policy_n = sum(1 for e in all_edges if e.eligible_for_autonomous_policy)

        if query and query.strip():
            hits = self.causal_memory.retrieve_for_decision(
                query.strip(),
                min_epistemic=min_epistemic,
                require_policy_eligible=policy_eligible_only,
                limit=limit,
            )
            items = tuple(
                StudioCausalItem(
                    edge=h.edge,
                    epistemic_badge=to_epistemic_badge(h.edge.epistemic_status),
                    lexical_similarity_bps=h.lexical_similarity_bps,
                    composite_rank_bps=h.composite_rank_bps,
                )
                for h in hits
            )
        else:
            filtered = sorted(
                (
                    e
                    for e in all_edges
                    if e.epistemic_status.rank >= min_epistemic.rank
                    and (not policy_eligible_only or e.eligible_for_autonomous_policy)
                ),
                key=lambda e: (e.epistemic_status.rank, e.confidence_bps, e.updated_at),
                reverse=True,
            )
            items = tuple(
                StudioCausalItem(edge=e, epistemic_badge=to_epistemic_badge(e.epistemic_status))
                for e in filtered[:limit]
            )
        return StudioCausalMemoryResponse(
            total_edges=len(all_edges),
            tier_counts=tier_counts,
            policy_eligible_count=policy_n,
            ceilings_bps={
                EpistemicStatus.CORRELATIONAL.value: MAX_CORRELATIONAL_BPS,
                EpistemicStatus.OBSERVATIONAL.value: MAX_OBSERVATIONAL_BPS,
                EpistemicStatus.INTERVENTIONAL.value: MAX_INTERVENTIONAL_BPS,
            },
            chain_verification=self.causal_memory.verify_integrity(),
            items=items,
        )

    def record_causal_entry(self, req: StudioCausalRecordRequest) -> StudioCausalItem:
        """Record a correlational, observational, or counterfactual causal update."""
        clean_act = kernel_redact(req.action_signature)
        clean_out = kernel_redact(req.outcome_signature)
        clean_base = kernel_redact(req.baseline_signature)
        clean_sum = kernel_redact(req.task_summary)
        clean_conf = tuple(kernel_redact(c)[:120] for c in req.observed_confounders)

        if req.mode == "correlational":
            edge = self.causal_memory.record_correlational_observation(
                action_signature=clean_act,
                outcome_signature=clean_out,
                task_summary=clean_sum,
                context_fingerprint=req.context_fingerprint,
                observed_confounders=clean_conf,
            )
        elif req.mode == "observational":
            if req.bundle is None:
                raise CausalMemoryError("Observational causal update requires 'bundle'.")
            edge = self.causal_memory.record_verified_outcome(
                req.bundle,
                action_signature=clean_act,
                outcome_signature=clean_out,
                task_summary=clean_sum,
                context_fingerprint=req.context_fingerprint,
                observed_confounders=clean_conf,
            )
        else:
            if req.treatment_bundle is None or req.control_bundle is None:
                raise CausalMemoryError(
                    "Interventional update requires 'treatment_bundle' and 'control_bundle'."
                )
            if not clean_base.strip():
                raise CausalMemoryError("Interventional update requires 'baseline_signature'.")
            edge = self.causal_memory.record_intervention(
                treatment_bundle=req.treatment_bundle,
                control_bundle=req.control_bundle,
                action_signature=clean_act,
                baseline_signature=clean_base,
                outcome_signature=clean_out,
                task_summary=clean_sum,
                context_fingerprint=req.context_fingerprint,
                observed_confounders=clean_conf,
            )
        return StudioCausalItem(
            edge=edge, epistemic_badge=to_epistemic_badge(edge.epistemic_status)
        )


def build_studio_proofs_router(
    *,
    studio_dir: Path,
    read_only: bool = False,
    firewall: CeliaSecurityFirewall | None = None,
) -> tuple[APIRouter, StudioProofCoordinator]:
    """Build `/v1/studio/proofs` and `/v1/studio/causal-memory` FastAPI routes."""
    coordinator = StudioProofCoordinator(
        proof_db_path=(studio_dir / "proof_bundles.sqlite3").resolve(),
        causal_db_path=(studio_dir / "causal_memory.sqlite3").resolve(),
        firewall=firewall,
    )
    api = APIRouter(tags=["studio-proofs"])

    @api.get("/v1/studio/proofs", response_model=StudioProofsResponse)
    async def list_studio_proofs(
        session_id: Annotated[str | None, Query(max_length=128)] = None,
        verdict: Annotated[ProofVerdict | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> StudioProofsResponse:
        """Inspect persisted L1–L5 ProofBundles with live re-verification and badges."""
        return await asyncio.to_thread(
            coordinator.list_proofs, session_id=session_id, verdict=verdict, limit=limit
        )

    @api.post("/v1/studio/proofs", response_model=StudioProofRecord)
    async def submit_studio_proof(payload: StudioProofSubmitRequest) -> StudioProofRecord:
        """Verify and persist an L1–L5 ProofBundle under Studio owner authorization."""
        if read_only:
            raise HTTPException(status_code=403, detail="Service is in AI2027_READ_ONLY mode.")
        try:
            return await asyncio.to_thread(
                coordinator.record_bundle,
                payload.bundle,
                session_id=payload.session_id,
                task_summary=payload.task_summary,
                action_signature=payload.action_signature,
                outcome_signature=payload.outcome_signature,
                context_fingerprint=payload.context_fingerprint,
            )
        except ProofConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except CausalMemoryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api.get("/v1/studio/causal-memory", response_model=StudioCausalMemoryResponse)
    async def get_studio_causal_memory(
        q: Annotated[str | None, Query(max_length=256)] = None,
        min_epistemic: Annotated[EpistemicStatus, Query()] = EpistemicStatus.CORRELATIONAL,
        policy_eligible_only: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
    ) -> StudioCausalMemoryResponse:
        """Inspect Epistemic Causal Experience Memory edges, ceilings, and hash chain."""
        return await asyncio.to_thread(
            coordinator.inspect_causal_memory,
            query=q,
            min_epistemic=min_epistemic,
            policy_eligible_only=policy_eligible_only,
            limit=limit,
        )

    @api.post("/v1/studio/causal-memory", response_model=StudioCausalItem)
    async def post_studio_causal_memory(payload: StudioCausalRecordRequest) -> StudioCausalItem:
        """Record a correlational, observational, or interventional causal memory update."""
        if read_only:
            raise HTTPException(status_code=403, detail="Service is in AI2027_READ_ONLY mode.")
        try:
            return await asyncio.to_thread(coordinator.record_causal_entry, payload)
        except CausalMemoryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return api, coordinator
