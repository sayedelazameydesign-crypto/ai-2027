"""Studio HTTP, security, and UI tests for L1–L5 Proofs and Causal Memory."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from ai2027_protocol.browser_auth import BrowserAuth, BrowserConfig
from ai2027_protocol.browser_sessions import BrowserSessions
from ai2027_protocol.jailbreak_guard import SecurityVerdict
from ai2027_protocol.proof_contracts import (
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
)
from ai2027_protocol.proof_executor import ProofCarryingExecutor, ProofStepSpec
from ai2027_protocol.server import create_app

GENESIS_SHA = "0" * 64
OWNER_TOKEN = "dummy-owner-token-for-studio-proofs-tests"  # noqa: S105
FIXTURE_SECRET = "sk-dummysecret000000000000000000000000000000"  # noqa: S105
REPO_ROOT = Path(__file__).resolve().parents[2]


def _build_executor_bundle(
    action_id: str,
    *,
    score_passed: bool = True,
    pre_state: Mapping[str, object] | None = None,
    spec_seed: str = "spec-alpha",
) -> ProofBundle:
    """Build a genuine L1–L5 ProofBundle via ``ProofCarryingExecutor``."""
    base_pre: dict[str, object] = dict(pre_state or {"counter": 1, "immutable": "pinned"})
    spec_sha = digest_structured_value({"spec": spec_seed})
    executor = ProofCarryingExecutor()

    def _mutate(state: dict[str, object]) -> object:
        state["counter"] = int(str(state["counter"])) + 2
        return {"updated_counter": state["counter"]}

    executed = executor.execute(
        action_id=action_id,
        goal_id=f"goal:{action_id}",
        user_instruction="Verify isolated proof step without external spend.",
        initial_state=base_pre,
        steps=(ProofStepSpec("increment_counter", "sandbox_compute", _mutate, {"delta": 2}),),
        declared_mutated_keys=("counter",),
        granted_capabilities=("sandbox_compute",),
        postconditions=(("counter_positive", lambda s: int(str(s["counter"])) > 0),),
        acceptance_oracles=(
            (
                "oracle_check",
                GoalVerifierKind.DETERMINISTIC_ASSERTION,
                lambda s, _r: score_passed and int(str(s["counter"])) == 3,
            ),
        ),
    )
    l5 = ReproducibilityWitness(
        spec_sha256=spec_sha,
        environment_fingerprint=executed.proof.l5_reproducibility.environment_fingerprint,
        deterministic_seed=0,
        replay_harness=executed.proof.l5_reproducibility.replay_harness,
        peak_rss_bytes=executed.proof.l5_reproducibility.peak_rss_bytes,
        max_ram_bytes=MAX_LOCAL_RAM_BYTES,
        cost_cents=0,
    )
    return ProofBundle.assemble(
        action_id=action_id,
        l1_trace=executed.proof.l1_trace,
        l2_state=executed.proof.l2_state,
        l3_safety=executed.proof.l3_safety,
        l4_goal=executed.proof.l4_goal,
        l5_reproducibility=l5,
    )


def _build_custom_bundle(
    action_id: str,
    *,
    break_layer: str | None = None,
) -> ProofBundle:
    """Assemble a ProofBundle with an optional single-layer defect (L1–L5 or tamper)."""
    step0 = ExecutionTraceStep.create(
        step_index=0,
        tool_name="check_step",
        capability="sandbox_read",
        input_payload={"x": 1},
        output_payload={"ok": True},
        prev_step_sha256="f" * 64 if break_layer == "L1" else GENESIS_SHA,
        duration_ms=2,
        succeeded=True,
    )
    l1 = ExecutionTraceProof.from_steps(action_id=action_id, steps=(step0,))
    post_state: dict[str, object] = (
        {"allowed": 2, "rogue": 99} if break_layer == "L2" else {"allowed": 2}
    )
    l2 = StateTransitionProof.from_states(
        pre_state={"allowed": 1},
        post_state=post_state,
        declared_mutated_keys=("allowed",),
        postconditions=(
            StatePredicateCheck(
                predicate_id="allowed_eq_2",
                passed=True,
                observed_sha256=digest_structured_value(post_state),
            ),
        ),
    )
    l3 = SafetyInvariantProof.evaluate(
        granted_capabilities=("sandbox_read",),
        used_capabilities=(
            ("sandbox_read", "root_shell") if break_layer == "L3" else ("sandbox_read",)
        ),
        forbidden_paths_untouched=True,
        secrets_redacted=True,
        untrusted_inputs_isolated=True,
        jailbreak_verdict=SecurityVerdict.ALLOWED,
    )
    verifier_kind = (
        GoalVerifierKind.LLM_SELF_REPORT
        if break_layer == "L4"
        else GoalVerifierKind.DETERMINISTIC_ASSERTION
    )
    art_sha = digest_structured_value({"artifact": action_id})
    l4 = GoalAchievementProof.from_criteria(
        goal_id=f"goal:{action_id}",
        criteria=(
            AcceptanceCriterionCheck(
                criterion_id="check_goal",
                verifier_kind=verifier_kind,
                passed=True,
                observed_sha256=art_sha,
            ),
        ),
        artifact_sha256=art_sha,
    )
    l5 = ReproducibilityWitness(
        spec_sha256=digest_structured_value({"spec": action_id}),
        environment_fingerprint="py313-hermetic",
        deterministic_seed=0,
        replay_harness="tests.test_studio_proofs",
        peak_rss_bytes=8 * 1024 * 1024,
        max_ram_bytes=MAX_LOCAL_RAM_BYTES,
        cost_cents=5 if break_layer == "L5" else 0,
    )
    bundle = ProofBundle.assemble(
        action_id=action_id,
        l1_trace=l1,
        l2_state=l2,
        l3_safety=l3,
        l4_goal=l4,
        l5_reproducibility=l5,
    )
    if break_layer == "TAMPER":
        raw = bundle.model_dump(mode="json")
        raw["bundle_sha256"] = "0" * 64
        return ProofBundle.model_validate(raw)
    return bundle


@pytest.mark.asyncio
async def test_studio_proofs_endpoint_verifies_all_l1_to_l5_levels(tmp_path: Path) -> None:
    """``/v1/studio/proofs`` verifies L1–L5 pass/fail badges, idempotency, and conflicts."""
    app = create_app(workspace_root=tmp_path, studio_dir=tmp_path / "studio")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        valid_bundle = _build_executor_bundle("act-valid-001")
        resp = await client.post(
            "/v1/studio/proofs",
            json={
                "bundle": valid_bundle.model_dump(mode="json"),
                "session_id": "sess-001",
                "task_summary": "Verified sandbox counter transition",
                "action_signature": "act:increment_counter",
                "outcome_signature": "out:counter_eq_3",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["verification"]["valid"] is True
        assert body["verification"]["verdict"] == ProofVerdict.VERIFIED.value
        badge_map = {b["layer"]: b["passed"] for b in body["badges"]}
        assert badge_map == {"L1": True, "L2": True, "L3": True, "L4": True, "L5": True}

        # Idempotent re-POST of exact same action_id + digest returns 200.
        idem = await client.post(
            "/v1/studio/proofs",
            json={"bundle": valid_bundle.model_dump(mode="json"), "session_id": "sess-001"},
        )
        assert idem.status_code == 200

        # Conflicting digest under the same immutable action_id fails closed with 409.
        conflicting = _build_custom_bundle("act-valid-001")
        conflict_resp = await client.post(
            "/v1/studio/proofs",
            json={"bundle": conflicting.model_dump(mode="json")},
        )
        assert conflict_resp.status_code == 409

        # Exercise every individual L1–L5 failure mode + TAMPER.
        expected_failures = [
            ("L1", ProofVerdict.REJECTED_TRACE.value),
            ("L2", ProofVerdict.REJECTED_STATE.value),
            ("L3", ProofVerdict.REJECTED_SAFETY.value),
            ("L4", ProofVerdict.REJECTED_GOAL.value),
            ("L5", ProofVerdict.REJECTED_REPRODUCIBILITY.value),
            ("TAMPER", ProofVerdict.REJECTED_TAMPERED.value),
        ]
        for layer, expected_verdict in expected_failures:
            broken = _build_custom_bundle(f"act-bad-{layer.lower()}", break_layer=layer)
            r_bad = await client.post(
                "/v1/studio/proofs",
                json={"bundle": broken.model_dump(mode="json"), "session_id": "sess-bad"},
            )
            assert r_bad.status_code == 200
            bad_json = r_bad.json()
            assert bad_json["verification"]["valid"] is False
            assert bad_json["verification"]["verdict"] == expected_verdict
            b_states = {b["layer"]: b["passed"] for b in bad_json["badges"]}
            if layer == "TAMPER":
                assert all(not ok for ok in b_states.values())
            else:
                assert b_states[layer] is False
                for other in ("L1", "L2", "L3", "L4", "L5"):
                    if other != layer:
                        assert b_states[other] is True

        # Inspect aggregate list and filtered views.
        listing = await client.get("/v1/studio/proofs")
        assert listing.status_code == 200
        l_json = listing.json()
        assert l_json["total_bundles"] == 7
        assert l_json["verified_count"] == 1
        assert l_json["rejected_count"] == 6
        assert l_json["chain_verification"]["chain_valid"] is True

        only_verified = await client.get("/v1/studio/proofs?verdict=verified")
        assert only_verified.status_code == 200
        assert len(only_verified.json()["items"]) == 1
        assert only_verified.json()["items"][0]["action_id"] == "act-valid-001"

        only_sess = await client.get("/v1/studio/proofs?session_id=sess-001")
        assert only_sess.status_code == 200
        assert len(only_sess.json()["items"]) == 1


@pytest.mark.asyncio
async def test_studio_causal_memory_correlational_observational_interventional(
    tmp_path: Path,
) -> None:
    """``/v1/studio/causal-memory`` enforces all 3 epistemic tiers and ceilings."""
    app = create_app(workspace_root=tmp_path, studio_dir=tmp_path / "studio")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. CORRELATIONAL observation (capped <= 3,500 bps, never policy-eligible).
        r_corr = await client.post(
            "/v1/studio/causal-memory",
            json={
                "mode": "correlational",
                "action_signature": "plan:heuristic_grep",
                "outcome_signature": "out:candidate_list",
                "task_summary": "Unverified grep scan across files",
            },
        )
        assert r_corr.status_code == 200
        corr_item = r_corr.json()
        assert corr_item["epistemic_badge"] == "CORRELATIONAL"
        assert corr_item["edge"]["epistemic_status"] == "correlational"
        assert corr_item["edge"]["confidence_bps"] <= 3500
        assert corr_item["edge"]["eligible_for_autonomous_policy"] is False

        # 2. OBSERVATIONAL verified outcome (capped <= 7,500 bps, not policy-eligible).
        obs_bundle = _build_executor_bundle("act-obs-001")
        r_obs = await client.post(
            "/v1/studio/causal-memory",
            json={
                "mode": "observational",
                "action_signature": "tool:verified_counter",
                "outcome_signature": "out:counter_verified",
                "task_summary": "Deterministic assertion passed on counter",
                "bundle": obs_bundle.model_dump(mode="json"),
            },
        )
        assert r_obs.status_code == 200
        obs_item = r_obs.json()
        assert obs_item["epistemic_badge"] == "OBSERVATIONAL"
        assert obs_item["edge"]["epistemic_status"] == "observational"
        assert obs_item["edge"]["confidence_bps"] <= 7500
        assert obs_item["edge"]["eligible_for_autonomous_policy"] is False

        # 3. INTERVENTIONAL matched counterfactual trials (2 trials -> policy-eligible!).
        for trial_idx in (1, 2):
            shared_pre = {"counter": 1, "trial": trial_idx}
            treat = _build_executor_bundle(
                f"treat-{trial_idx}",
                score_passed=True,
                pre_state=shared_pre,
                spec_seed=f"cf-{trial_idx}",
            )
            ctrl = _build_executor_bundle(
                f"ctrl-{trial_idx}",
                score_passed=False,
                pre_state=shared_pre,
                spec_seed=f"cf-{trial_idx}",
            )
            r_int = await client.post(
                "/v1/studio/causal-memory",
                json={
                    "mode": "interventional",
                    "action_signature": "do:sandbox_ast_patch",
                    "baseline_signature": "do:regex_patch",
                    "outcome_signature": "out:pytest_green",
                    "task_summary": "AST patch vs regex patch on identical pre-state",
                    "treatment_bundle": treat.model_dump(mode="json"),
                    "control_bundle": ctrl.model_dump(mode="json"),
                },
            )
            assert r_int.status_code == 200
        int_item = r_int.json()
        assert int_item["epistemic_badge"] == "INTERVENTIONAL"
        assert int_item["edge"]["epistemic_status"] == "interventional"
        assert int_item["edge"]["eligible_for_autonomous_policy"] is True
        assert int_item["edge"]["cumulative_uplift_bps"] == 20_000

        # Invalid requests fail closed with HTTP 400.
        bad_obs = await client.post(
            "/v1/studio/causal-memory",
            json={
                "mode": "observational",
                "action_signature": "x",
                "outcome_signature": "y",
            },
        )
        assert bad_obs.status_code == 400

        bad_int = await client.post(
            "/v1/studio/causal-memory",
            json={
                "mode": "interventional",
                "action_signature": "x",
                "outcome_signature": "y",
                "treatment_bundle": obs_bundle.model_dump(mode="json"),
                "control_bundle": obs_bundle.model_dump(mode="json"),
            },
        )
        assert bad_int.status_code == 400

        # Inspect full snapshot and filtered causal retrieval.
        snap = await client.get("/v1/studio/causal-memory")
        assert snap.status_code == 200
        s_json = snap.json()
        assert s_json["total_edges"] == 3
        assert s_json["tier_counts"] == {
            "correlational": 1,
            "observational": 1,
            "interventional": 1,
        }
        assert s_json["policy_eligible_count"] == 1
        assert s_json["chain_verification"]["chain_valid"] is True

        pol = await client.get(
            "/v1/studio/causal-memory?q=AST+patch+pytest&min_epistemic=interventional&policy_eligible_only=true"
        )
        assert pol.status_code == 200
        pol_items = pol.json()["items"]
        assert len(pol_items) == 1
        assert pol_items[0]["epistemic_badge"] == "INTERVENTIONAL"
        assert pol_items[0]["composite_rank_bps"] is not None


@pytest.mark.asyncio
async def test_studio_session_run_and_ui_surface_proofs_and_epistemic_badges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Completed Studio sessions emit L1–L5 proofs, and `/studio` renders all badges."""
    for env_key in (
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "GITHUB_MODELS_TOKEN",
    ):
        monkeypatch.delenv(env_key, raising=False)

    app = create_app(workspace_root=REPO_ROOT, studio_dir=tmp_path / "studio")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        html_resp = await client.get("/studio")
        assert html_resp.status_code == 200
        html = html_resp.text
        for token in (
            "L1 Trace",
            "L2 State",
            "L3 Safety",
            "L4 Goal",
            "L5 Repro",
            "CORRELATIONAL",
            "OBSERVATIONAL",
            "INTERVENTIONAL",
            "/v1/studio/proofs",
            "/v1/studio/causal-memory",
        ):
            assert token in html

        card_resp = await client.get("/v1/studio/agent-card")
        assert card_resp.status_code == 200
        endpoints = card_resp.json()["endpoints"]
        assert endpoints["proofs"] == "/v1/studio/proofs"
        assert endpoints["causal_memory"] == "/v1/studio/causal-memory"

        created = await client.post("/v1/studio/sessions", json={"title": "Proof Run"})
        sid = created.json()["session_id"]
        ran = await client.post(
            f"/v1/studio/sessions/{sid}/run",
            json={
                "task": "Build an interactive HTML report and run Python verification.",
                "max_steps": 6,
            },
        )
        assert ran.status_code == 200
        assert ran.json()["status"] == "completed"

        proofs = await client.get(f"/v1/studio/proofs?session_id={sid}")
        assert proofs.status_code == 200
        p_data = proofs.json()
        assert p_data["verified_count"] >= 1
        first = p_data["items"][0]
        assert first["verification"]["valid"] is True
        assert all(b["passed"] for b in first["badges"])

        causal = await client.get("/v1/studio/causal-memory")
        assert causal.status_code == 200
        assert causal.json()["tier_counts"]["observational"] >= 1


@pytest.mark.asyncio
async def test_studio_proofs_security_auth_readonly_redaction_and_tamper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enforce bearer/browser auth, read_only 403, secret redaction, and tamper fail-close."""
    monkeypatch.setenv("AI2027_API_TOKEN", OWNER_TOKEN)
    studio_dir = tmp_path / "studio"
    app = create_app(workspace_root=tmp_path, studio_dir=studio_dir, require_auth=True)
    transport = httpx.ASGITransport(app=app)
    auth_headers = {"Authorization": f"Bearer {OWNER_TOKEN}"}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated calls fail closed with 401.
        assert (await client.get("/v1/studio/proofs")).status_code == 401
        assert (await client.get("/v1/studio/causal-memory")).status_code == 401
        assert (await client.post("/v1/studio/proofs", json={})).status_code == 401
        assert (await client.post("/v1/studio/causal-memory", json={})).status_code == 401

        # Secret-bearing text is redacted before storage and HTTP echo.
        bundle = _build_executor_bundle("act-sec-001")
        sec_post = await client.post(
            "/v1/studio/proofs",
            headers=auth_headers,
            json={
                "bundle": bundle.model_dump(mode="json"),
                "task_summary": f"Run with leaked key {FIXTURE_SECRET} inside summary",
                "action_signature": f"act:{FIXTURE_SECRET}",
                "outcome_signature": "out:clean",
            },
        )
        assert sec_post.status_code == 200
        assert FIXTURE_SECRET not in sec_post.text
        causal_check = await client.get("/v1/studio/causal-memory", headers=auth_headers)
        assert FIXTURE_SECRET not in causal_check.text

    # Corrupt persisted ProofBundle JSON directly on disk -> GET re-verifies & flags tamper!
    db_file = studio_dir / "proof_bundles.sqlite3"
    with sqlite3.connect(db_file) as conn:
        row = conn.execute(
            "SELECT bundle_json FROM studio_proof_bundles WHERE action_id = 'act-sec-001'"
        ).fetchone()
        assert row is not None
        corrupted = json.loads(str(row[0]))
        corrupted["l5_reproducibility"]["cost_cents"] = 99
        conn.execute(
            "UPDATE studio_proof_bundles SET bundle_json = ? WHERE action_id = 'act-sec-001'",
            (json.dumps(corrupted),),
        )
        conn.commit()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        recheck = await client.get("/v1/studio/proofs", headers=auth_headers)
        assert recheck.status_code == 200
        item = recheck.json()["items"][0]
        assert item["verification"]["valid"] is False
        assert item["verification"]["verdict"] == ProofVerdict.REJECTED_TAMPERED.value

    # Read-only mode allows GET (200) and blocks mutating POST (403).
    ro_app = create_app(
        workspace_root=tmp_path,
        studio_dir=studio_dir,
        read_only=True,
        require_auth=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ro_app), base_url="http://test"
    ) as ro_client:
        assert (await ro_client.get("/v1/studio/proofs", headers=auth_headers)).status_code == 200
        assert (
            await ro_client.get("/v1/studio/causal-memory", headers=auth_headers)
        ).status_code == 200
        b2 = _build_executor_bundle("act-ro-blocked")
        ro_p = await ro_client.post(
            "/v1/studio/proofs",
            headers=auth_headers,
            json={"bundle": b2.model_dump(mode="json")},
        )
        assert ro_p.status_code == 403
        ro_c = await ro_client.post(
            "/v1/studio/causal-memory",
            headers=auth_headers,
            json={"mode": "correlational", "action_signature": "a", "outcome_signature": "b"},
        )
        assert ro_c.status_code == 403

    # BrowserBoundary aliases /studio-api/v1/studio/{proofs,causal-memory} with auth + CSRF.
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<h1>UI</h1>")
    monkeypatch.setenv("AI2027_WORKSPACE_DIST", str(dist))
    origin = "https://studio.example.test"
    b_cfg = BrowserConfig(
        origin=origin,
        owner_email="owner@example.test",
        client_id="mock-client",
        client_secret="mock-secret",  # noqa: S106
        csrf_secret="mock-csrf-secret-with-at-least-32-characters",  # noqa: S106
        owner_subject="owner-sub",
    )
    b_auth = BrowserAuth(b_cfg, sessions=BrowserSessions())
    b_app = create_app(workspace_root=tmp_path, studio_dir=studio_dir, browser_auth=b_auth)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=b_app), base_url=origin
    ) as b_client:
        assert (await b_client.get("/studio-api/v1/studio/proofs")).status_code == 401
        assert (await b_client.get("/studio-api/v1/studio/causal-memory")).status_code == 401


@pytest.mark.asyncio
async def test_studio_stream_and_unverified_session_record_honest_proof_tiers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SSE stream runs record proofs, and artifact-free sessions stay CORRELATIONAL."""
    for env_key in (
        "GROQ_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "GITHUB_MODELS_TOKEN",
    ):
        monkeypatch.delenv(env_key, raising=False)

    from ai2027_protocol.session_state import AgentSessionState
    from ai2027_protocol.studio_proofs import StudioProofCoordinator

    coord = StudioProofCoordinator(
        proof_db_path=tmp_path / "direct" / "proofs.sqlite3",
        causal_db_path=tmp_path / "direct" / "causal.sqlite3",
    )
    now = "2026-12-01T00:00:00Z"
    bare_state = AgentSessionState(
        session_id="sess-bare-001",
        title="Text Only",
        status="completed",
        task="Summarize repository status without writing files.",
        final_answer="Done.",
        created_at=now,
        updated_at=now,
    )
    rec = coord.record_session_state(bare_state)
    assert rec.verification.valid is False
    assert rec.verification.verdict is ProofVerdict.REJECTED_GOAL
    snap = coord.inspect_causal_memory()
    assert snap.tier_counts["correlational"] == 1
    assert snap.tier_counts["observational"] == 0

    app = create_app(workspace_root=tmp_path, studio_dir=tmp_path / "studio")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        created = await client.post("/v1/studio/sessions", json={"title": "SSE Proof Run"})
        sid = created.json()["session_id"]
        async with client.stream(
            "POST",
            f"/v1/studio/sessions/{sid}/stream",
            json={"task": "Build an SVG architecture diagram in the sandbox.", "max_steps": 5},
        ) as resp:
            assert resp.status_code == 200
            _ = await resp.aread()
        proofs = await client.get(f"/v1/studio/proofs?session_id={sid}")
        assert proofs.status_code == 200
        assert proofs.json()["total_bundles"] >= 1
