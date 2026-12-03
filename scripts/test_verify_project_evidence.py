#!/usr/bin/env python3
"""Hermetic unit and cold-start onboarding tests for scripts/verify_project_evidence.py."""
from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import verify_project_evidence as vpe

ROOT = Path(__file__).resolve().parent.parent
BASELINE_REPORT_REL = "docs/evidence/reports/2026-11-29-baseline-verification.json"


def _registry_artifact_paths(reg: dict[str, object]) -> list[str]:
    """Every distinct evidence artifact referenced by the registry (re-anchors add more)."""
    paths = {BASELINE_REPORT_REL}
    for cap in reg["capabilities"]:  # type: ignore[union-attr]
        art = cap["verification"].get("evidence_artifact_path")
        if art:
            paths.add(art)
    return sorted(paths)


def _live_as_of() -> dt.date:
    """Validate the live registry as of its newest verification, never before 2026-11-29."""
    reg = json.loads((ROOT / "docs/evidence/registry.json").read_text(encoding="utf-8"))
    newest = max(
        dt.date.fromisoformat(cap["verification"]["verified_at"]) for cap in reg["capabilities"]
    )
    # Never let a future-dated claim drag the reference date forward and hide
    # itself: the CLI validates against today, so the live test must too.
    today = dt.datetime.now(dt.timezone.utc).date()
    if newest > today:
        raise AssertionError(f"registry has a future verified_at ({newest} > {today})")
    return max(dt.date(2026, 11, 29), newest)


class _EvidenceFixtureMixin:
    """Shared hermetic fixture builder for the evidence-policy test classes."""

    def _build_fixture_repo(self) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, object]]:
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        for rel in vpe.REQUIRED_MEMORY_FILES:
            src = ROOT / rel
            dst = base / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        reg = json.loads((base / "docs/evidence/registry.json").read_text(encoding="utf-8"))
        for report_rel in _registry_artifact_paths(reg):
            (base / report_rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / report_rel, base / report_rel)
        for cap in reg["capabilities"]:
            for key in ("paths", "watched_paths"):
                for rel in cap["source"][key]:
                    target = base / rel
                    if not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text("# fixture\n", encoding="utf-8")
        return tmp, base, reg


class ProjectMemoryEvidenceTests(_EvidenceFixtureMixin, unittest.TestCase):
    def test_live_repository_passes_strict_validation_with_git_drift_checks(self) -> None:
        report = vpe.validate_repository(
            ROOT,
            as_of=_live_as_of(),
            check_git=True,
        )
        self.assertTrue(report["ok"], msg=report["errors"])
        self.assertEqual(report["warnings"], [])
        self.assertGreaterEqual(report["capability_count"], 25)
        self.assertGreaterEqual(report["status_counts"]["PROVEN"], 26)
        self.assertGreaterEqual(report["status_counts"]["FAILED"], 1)
        self.assertEqual(report["status_counts"]["STALE"], 0)
        self.assertGreaterEqual(report["status_counts"]["SIMULATED"], 1)
        self.assertGreaterEqual(report["status_counts"]["DECLARED"], 1)

    def test_rejects_executable_command_fields_in_registry_json(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        mutated = copy.deepcopy(reg)
        mutated["capabilities"][0]["verification"]["command"] = "rm -rf /"
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("executable command keys are forbidden" in e for e in res["errors"]))

    def test_rejects_proven_claim_with_simulated_backend_or_container_prod_mislabeling(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        mutated = copy.deepcopy(reg)
        for cap in mutated["capabilities"]:
            if cap["id"] == "CAP-CONN-PROVIDERS-001":
                cap["claim_status"] = "PROVEN"
            if cap["id"] == "CAP-PY27-STUDIO-API-001":
                cap["proof_level"] = "PRODUCTION"
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("CAP-CONN-PROVIDERS-001" in e for e in res["errors"]))
        self.assertTrue(any("0.0.0.0:8080 must never be classified PRODUCTION" in e for e in res["errors"]))

    def test_rejects_tampered_evidence_artifact_sha256(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        report_file = base / "docs/evidence/reports/2026-11-29-baseline-verification.json"
        report_file.write_text(report_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("evidence_artifact_sha256 mismatch" in e for e in res["errors"]))

    def test_staleness_policy_distinguishes_runtime_14d_from_unit_90d(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        # 20 days after 2026-11-29: RUNTIME_COUPLED (14d) expires -> PROVEN becomes invalid,
        # whereas CODE_COUPLED (90d) remains fresh.
        res = vpe.validate_repository(base, as_of=dt.date(2026, 12, 20), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(any("CAP-PY27-RADAR-001" in e and "age_exceeded" in e for e in res["errors"]))
        self.assertFalse(any("CAP-PY27-CAUSAL-MEM-001" in e for e in res["errors"]))

    def test_validator_source_never_uses_shell_true_or_dynamic_exec(self) -> None:
        src = (ROOT / "scripts/verify_project_evidence.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec", "compile"}:
                    self.fail(f"forbidden dynamic execution call: {node.func.id}")
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value:
                        self.fail("subprocess with shell=True is forbidden")

    def test_cold_start_onboarding_brief_answers_all_required_questions(self) -> None:
        brief = vpe.build_onboarding_brief(ROOT)
        self.assertTrue(brief["evidence_registry_valid"])
        self.assertEqual(brief["verified_main_baseline_sha"], "661b656b8630b299c6fc915d24ffceda2c79da70")
        self.assertIn("CAP-PY27-RADAR-001 [0.0.0.0:8080]", brief["local_or_container_runtime_proven"])
        self.assertTrue(
            any("CAP-PAGES-PUBLIC-HTTP-001" in item for item in brief["public_production_proven_now"])
        )
        self.assertTrue(
            any("CAP-SUPABASE-EDGE-001" in item for item in brief["public_production_proven_now"])
        )
        self.assertTrue(any("CAP-BOT-SCHEDULED-001" in item for item in brief["failed_capabilities"]))
        self.assertEqual(brief["stale_capabilities"], [])
        self.assertTrue(any("CAP-PAGES-PUBLIC-HTTP-001" in item for item in brief["proven_capabilities"]))
        self.assertTrue(any("CAP-SUPABASE-EDGE-001" in item for item in brief["proven_capabilities"]))
        self.assertTrue(any("CAP-BOT-CORE-001" in item for item in brief["proven_capabilities"]))
        self.assertIn("CAP-PY27-STUDIO-API-001 [0.0.0.0:8080]", brief["local_or_container_runtime_proven"])
        self.assertTrue(any("CAP-PY27-STUDIO-API-001" in item for item in brief["proven_capabilities"]))
        self.assertTrue(any("CAP-PY27-OLLAMA-LIVE-001" in item for item in brief["proven_capabilities"]))
        self.assertTrue(any("CAP-SUBSTRATE-K8S-LIVE-001" in item for item in brief["proven_capabilities"]))
        self.assertTrue(any("CAP-UI-GATEWAY-001" in item for item in brief["proven_capabilities"]))
        self.assertIn("working_tree_clean", brief)
        self.assertEqual(len(brief["roadmap_priorities"]), 3)
        self.assertTrue(all(p["items"] for p in brief["roadmap_priorities"]))
        self.assertGreaterEqual(len(brief["protected_invariants"]), 5)

    def test_fail01_rejects_mismatched_run_head_sha_and_verified_commit_sha(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        mutated = copy.deepcopy(reg)
        mutated["capabilities"][0]["verification"]["verified_commit_sha"] = (
            "661b656b8630b299c6fc915d24ffceda2c79da70"
        )
        mutated["capabilities"][0]["verification"]["workflow_run_id"] = "46238106523"
        mutated["capabilities"][0]["verification"]["workflow_run_url"] = (
            "https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46238106523"
        )
        mutated["capabilities"][0]["verification"]["run_head_sha"] = (
            "0ae58ee2d9b7b1d85a1569b9f81f7d1b6048d896"
        )
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(
            any("must equal verified_commit_sha" in e for e in res["errors"]),
            msg=res["errors"],
        )

    def test_fail02_rejects_failed_workflow_run_claimed_as_passed_proven(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        mutated = copy.deepcopy(reg)
        failed_sha = "c66ec509736f98d3dc4ad3f90413f24cade976d7"
        mutated["capabilities"][0]["verification"]["verified_commit_sha"] = failed_sha
        mutated["capabilities"][0]["verification"]["workflow_run_id"] = "46254589644"
        mutated["capabilities"][0]["verification"]["workflow_run_url"] = (
            "https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46254589644"
        )
        mutated["capabilities"][0]["verification"]["run_head_sha"] = failed_sha
        mutated["capabilities"][0]["verification"]["result"] = "passed"
        mutated["capabilities"][0]["claim_status"] = "PROVEN"
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(
            any("contradicts workflow run 46254589644 conclusion 'failure'" in e for e in res["errors"]),
            msg=res["errors"],
        )

    def test_fail03_rejects_proven_capability_without_ci_workflow_run(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        mutated = copy.deepcopy(reg)
        mutated["capabilities"][0]["verification"]["workflow_run_id"] = None
        mutated["capabilities"][0]["verification"]["workflow_run_url"] = None
        mutated["capabilities"][0]["verification"]["run_head_sha"] = None
        mutated["capabilities"][0]["claim_status"] = "PROVEN"
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(
            any("PROVEN requires a verified CI workflow_run_id" in e for e in res["errors"]),
            msg=res["errors"],
        )

    def test_rejects_fabricated_workflow_run_id_with_populated_or_empty_runs_map(self) -> None:
        # Subcase A: Populated github_actions_runs_on_main + fabricated workflow_run_id
        tmp_a, base_a, reg_a = self._build_fixture_repo()
        self.addCleanup(tmp_a.cleanup)
        mutated_a = copy.deepcopy(reg_a)
        fake_id = "99999999999"
        mutated_a["capabilities"][0]["verification"]["workflow_run_id"] = fake_id
        mutated_a["capabilities"][0]["verification"]["workflow_run_url"] = (
            f"https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/{fake_id}"
        )
        mutated_a["capabilities"][0]["verification"]["result"] = "passed"
        mutated_a["capabilities"][0]["claim_status"] = "PROVEN"
        (base_a / "docs/evidence/registry.json").write_text(json.dumps(mutated_a), encoding="utf-8")

        res_a = vpe.validate_repository(base_a, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res_a["ok"])
        self.assertTrue(
            any(f"workflow_run_id {fake_id} not present in evidence artifact" in e for e in res_a["errors"]),
            msg=res_a["errors"],
        )

        # Subcase B (Empty-map bypass regression): github_actions_runs_on_main == [] with matching SHA-256
        tmp_b, base_b, reg_b = self._build_fixture_repo()
        self.addCleanup(tmp_b.cleanup)
        report_path = base_b / "docs/evidence/reports/2026-11-29-baseline-verification.json"
        rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
        rep_obj["github_actions_runs_on_main"] = []
        report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
        empty_runs_digest = vpe.sha256_file(report_path)

        mutated_b = copy.deepcopy(reg_b)
        for cap in mutated_b["capabilities"]:
            cap["verification"]["evidence_artifact_sha256"] = empty_runs_digest
        mutated_b["capabilities"][0]["verification"]["workflow_run_id"] = fake_id
        mutated_b["capabilities"][0]["verification"]["workflow_run_url"] = (
            f"https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/{fake_id}"
        )
        mutated_b["capabilities"][0]["verification"]["result"] = "passed"
        mutated_b["capabilities"][0]["claim_status"] = "PROVEN"
        (base_b / "docs/evidence/registry.json").write_text(json.dumps(mutated_b), encoding="utf-8")

        res_b = vpe.validate_repository(base_b, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res_b["ok"])
        self.assertTrue(
            any(f"workflow_run_id {fake_id} not present in evidence artifact" in e for e in res_b["errors"]),
            msg=res_b["errors"],
        )

    def test_rejects_duplicate_or_malformed_runs_in_evidence_artifact(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        report_path = base / "docs/evidence/reports/2026-11-29-baseline-verification.json"
        rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
        # Attempt to shadow failed run 46254589644 by appending a duplicate entry with conclusion='success'
        rep_obj["github_actions_runs_on_main"].append(
            {
                "workflow_name": "Shadowed run",
                "run_id": "46254589644",
                "head_sha": "c66ec509736f98d3dc4ad3f90413f24cade976d7",
                "conclusion": "success",
            }
        )
        report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
        dup_digest = vpe.sha256_file(report_path)

        mutated = copy.deepcopy(reg)
        for cap in mutated["capabilities"]:
            cap["verification"]["evidence_artifact_sha256"] = dup_digest
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")

        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res["ok"])
        self.assertTrue(
            any("duplicate run_id 46254589644" in e for e in res["errors"]),
            msg=res["errors"],
        )

    def test_ref_scoped_runs_key_is_accepted_and_requires_honest_ref_fields(self) -> None:
        # Subcase A: renaming the runs key to the ref-scoped form (with honest
        # head_ref/event per entry) must validate EXACTLY like the legacy key.
        # Compare full error lists of two identical fixtures to stay agnostic
        # of the fixture's own verification dates.
        tmp_a, base_a, reg_a = self._build_fixture_repo()
        self.addCleanup(tmp_a.cleanup)
        res_legacy = vpe.validate_repository(base_a, as_of=dt.date(2026, 11, 29), check_git=False)

        tmp_b, base_b, reg_b = self._build_fixture_repo()
        self.addCleanup(tmp_b.cleanup)
        for rel in _registry_artifact_paths(reg_b):
            report_path = base_b / rel
            rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
            if "github_actions_runs_on_main" in rep_obj:
                legacy_runs = rep_obj.pop("github_actions_runs_on_main")
                rep_obj["github_actions_runs_on_refs"] = [
                    {**r, "head_ref": "main", "event": "push"} for r in legacy_runs
                ]
                report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
        mutated_b = copy.deepcopy(reg_b)
        for cap in mutated_b["capabilities"]:
            cap["verification"]["evidence_artifact_sha256"] = vpe.sha256_file(
                base_b / cap["verification"]["evidence_artifact_path"]
            )
        (base_b / "docs/evidence/registry.json").write_text(json.dumps(mutated_b), encoding="utf-8")
        res_ref = vpe.validate_repository(base_b, as_of=dt.date(2026, 11, 29), check_git=False)

        self.assertEqual(res_legacy["errors"], res_ref["errors"])
        self.assertFalse(
            any("github_actions_runs_on_refs" in e or "github_actions_runs_on_main" in e for e in res_ref["errors"]),
            msg=res_ref["errors"],
        )

        # Subcase B: ref-scoped entries without an honest head_ref are rejected.
        tmp2, base2, reg2 = self._build_fixture_repo()
        self.addCleanup(tmp2.cleanup)
        for rel in _registry_artifact_paths(reg2):
            report_path2 = base2 / rel
            rep2 = json.loads(report_path2.read_text(encoding="utf-8"))
            if "github_actions_runs_on_main" in rep2:
                legacy_runs2 = rep2.pop("github_actions_runs_on_main")
                rep2["github_actions_runs_on_refs"] = [{**r, "head_ref": "   "} for r in legacy_runs2]
                report_path2.write_text(json.dumps(rep2, indent=2), encoding="utf-8")
        mutated2 = copy.deepcopy(reg2)
        for cap in mutated2["capabilities"]:
            cap["verification"]["evidence_artifact_sha256"] = vpe.sha256_file(
                base2 / cap["verification"]["evidence_artifact_path"]
            )
        (base2 / "docs/evidence/registry.json").write_text(json.dumps(mutated2), encoding="utf-8")

        res2 = vpe.validate_repository(base2, as_of=dt.date(2026, 11, 29), check_git=False)
        self.assertFalse(res2["ok"])
        self.assertTrue(
            any("github_actions_runs_on_refs" in e for e in res2["errors"]),
            msg=res2["errors"],
        )

    def test_code_drift_working_tree_and_shallow_clone_policies_are_enforced_honestly(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)

        def git(*args: str, cwd: Path = base) -> str:
            proc = subprocess.run(
                ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
            )
            return proc.stdout.strip()

        git("init")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        git("add", ".")
        git("commit", "-m", "initial")
        c1 = git("rev-parse", "HEAD")

        report_rels = _registry_artifact_paths(reg)
        digests: dict[str, str] = {}
        for report_rel in report_rels:
            report_path = base / report_rel
            rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
            runs = rep_obj.get(
                "github_actions_runs_on_refs",
                rep_obj.get("github_actions_runs_on_main"),
            )
            self.assertIsInstance(runs, list, msg=report_rel)
            for r in runs:
                r["head_sha"] = c1
            report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
            digests[report_rel] = vpe.sha256_file(report_path)

        mutated = copy.deepcopy(reg)
        mutated["baseline_commit_sha"] = c1
        for cap in mutated["capabilities"]:
            cap["verification"]["verified_commit_sha"] = c1
            # Pin the whole fixture to c1 *and* its as_of date, per-artifact digest.
            cap["verification"]["verified_at"] = "2026-11-29"
            art = cap["verification"].get("evidence_artifact_path") or BASELINE_REPORT_REL
            cap["verification"]["evidence_artifact_sha256"] = digests[art]
            if cap["verification"]["workflow_run_id"] is not None:
                cap["verification"]["run_head_sha"] = c1
            if cap["claim_status"] == "STALE":
                cap["claim_status"] = "PROVEN"
        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")
        git("add", *report_rels, "docs/evidence/registry.json")
        git("commit", "-m", "pin registry and report runs to c1")

        clean = vpe.validate_repository(
            base, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=True
        )
        self.assertTrue(clean["ok"], msg=clean["errors"])

        # WARN-02: Uncommitted working-tree edit to a watched path must be caught BEFORE commit!
        watched_file = base / "scripts/kernel_guard.py"
        watched_file.write_text("# uncommitted working tree edit\n", encoding="utf-8")
        dirty_wt = vpe.validate_repository(
            base, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=True
        )
        self.assertFalse(dirty_wt["ok"])
        self.assertTrue(any("code_drift_since_" in e for e in dirty_wt["errors"]))

        # Committed code drift on watched path must also fail PROVEN!
        git("add", "scripts/kernel_guard.py")
        git("commit", "-m", "drift watched path")
        drifted = vpe.validate_repository(
            base, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=True
        )
        self.assertFalse(drifted["ok"])
        self.assertTrue(any("code_drift_since_" in e for e in drifted["errors"]))

        # Reset watched path back to c1 in a new clean branch state to test shallow clone
        git("checkout", c1, "--", "scripts/kernel_guard.py")
        git("commit", "-m", "restore watched path to c1 state")
        restored = vpe.validate_repository(
            base, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=True
        )
        self.assertTrue(restored["ok"], msg=restored["errors"])

        # Shallow clone of base (`--depth 1`) passes default check_git=True (like ci.yml)
        # while refusing --require-full-git (like evidence-verification.yml).
        shallow_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(shallow_tmp.cleanup)
        shallow_dir = Path(shallow_tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", f"file://{base}", str(shallow_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
        shallow_ok = vpe.validate_repository(
            shallow_dir, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=False
        )
        self.assertTrue(shallow_ok["ok"], msg=shallow_ok["errors"])
        self.assertTrue(shallow_ok["git_shallow_clone"])

        shallow_refused = vpe.validate_repository(
            shallow_dir, as_of=dt.date(2026, 11, 29), check_git=True, require_full_git=True
        )
        self.assertFalse(shallow_refused["ok"])
        self.assertTrue(any("shallow_git_clone_refused" in e for e in shallow_refused["errors"]))


class PolicyHardeningTests(_EvidenceFixtureMixin, unittest.TestCase):
    """P1–P5 policy hardening for scripts/verify_project_evidence.py.

    P1: run_map carries (head_sha, conclusion, head_ref, event); PROVEN claims
        backed by non-main runs require mainline reachability of the verified
        commit (fail-closed in full-history repos).
    P2: _git_commit_presence tri-state (PRESENT / ABSENT / UNKNOWN) replaces the
        binary check; shallow clones report UNKNOWN instead of false ABSENT.
    P3: capability_trust_tiers is a read-only onboarding view wired into
        build_onboarding_brief.
    P4: every new policy check is gated by effective_check_git.
    P5: the class itself is the comprehensive coverage layer for P1–P5.
    """

    P1_REPORT_REL = "docs/evidence/reports/p1-policy-hardening-fixture.json"
    P1_RUN_ID = "90000000001"
    P1_RUN_URL = "https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/90000000001"
    P1_FEATURE_REF = "feature/p1-hardening"
    SCRATCH_REL = "p1_hardening_scratch.txt"

    def _git(self, *args: str, cwd: Path) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
        )
        return proc.stdout.strip()

    def _build_p1_fixture(
        self, *, merge_feature: bool = False
    ) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, object], str, str]:
        """Full-git fixture: c1 on main, c2 on an unmerged feature branch.

        CAP-KERNEL-001 is re-anchored to a PROVEN claim backed by a
        pull_request run on the feature ref at c2. Every other artifact run is
        pinned to c1 so the rest of the registry validates cleanly.
        """
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)

        def git(*args: str) -> str:
            return self._git(*args, cwd=base)

        git("init")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        git("add", ".")
        git("commit", "-m", "initial")
        git("branch", "-M", "main")
        c1 = git("rev-parse", "HEAD")

        report_rels = _registry_artifact_paths(reg)
        digests: dict[str, str] = {}
        for report_rel in report_rels:
            report_path = base / report_rel
            rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
            runs = rep_obj.get(
                "github_actions_runs_on_refs", rep_obj.get("github_actions_runs_on_main")
            )
            self.assertIsInstance(runs, list, msg=report_rel)
            for r in runs:
                r["head_sha"] = c1
            report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
            digests[report_rel] = vpe.sha256_file(report_path)

        # Feature branch c2: touches only a scratch file no capability watches.
        git("checkout", "-b", self.P1_FEATURE_REF)
        (base / self.SCRATCH_REL).write_text("# feature work\n", encoding="utf-8")
        git("add", self.SCRATCH_REL)
        git("commit", "-m", "feature work")
        c2 = git("rev-parse", "HEAD")
        git("checkout", "main")

        # P1 evidence artifact: a ref-scoped run on the feature ref at c2.
        p1_report = {
            "report_id": "EVIDENCE-P1-POLICY-HARDENING-FIXTURE",
            "generated_at": "2026-11-29T00:00:00Z",
            "repository": "sayedelazameydesign-crypto/ai-2027",
            "purpose": "P1 fixture: PROVEN claim backed by a pull_request run on a non-main ref.",
            "github_actions_runs_on_refs": [
                {
                    "workflow_name": "P1 Policy Hardening Fixture",
                    "workflow_file": ".github/workflows/p1-fixture.yml",
                    "run_id": self.P1_RUN_ID,
                    "run_url": self.P1_RUN_URL,
                    "head_ref": self.P1_FEATURE_REF,
                    "event": "pull_request",
                    "head_sha": c2,
                    "conclusion": "success",
                }
            ],
        }
        p1_path = base / self.P1_REPORT_REL
        p1_path.parent.mkdir(parents=True, exist_ok=True)
        p1_path.write_text(json.dumps(p1_report, indent=2), encoding="utf-8")
        p1_digest = vpe.sha256_file(p1_path)

        mutated = copy.deepcopy(reg)
        mutated["baseline_commit_sha"] = c1
        for cap in mutated["capabilities"]:  # type: ignore[union-attr]
            ver = cap["verification"]  # type: ignore[index]
            ver["verified_commit_sha"] = c1
            ver["verified_at"] = "2026-11-29"
            art = ver.get("evidence_artifact_path") or BASELINE_REPORT_REL
            ver["evidence_artifact_sha256"] = digests[art]
            if ver.get("workflow_run_id") is not None:
                ver["run_head_sha"] = c1

        target = next(
            c for c in mutated["capabilities"] if c["id"] == "CAP-KERNEL-001"  # type: ignore[union-attr]
        )
        tv = target["verification"]  # type: ignore[index]
        tv["verified_commit_sha"] = c2
        tv["workflow_run_id"] = self.P1_RUN_ID
        tv["workflow_run_url"] = self.P1_RUN_URL
        tv["run_head_sha"] = c2
        tv["result"] = "passed"
        tv["test_count"] = 152
        tv["verified_at"] = "2026-11-29"
        tv["evidence_artifact_path"] = self.P1_REPORT_REL
        tv["evidence_artifact_sha256"] = p1_digest
        target["claim_status"] = "PROVEN"

        (base / "docs/evidence/registry.json").write_text(json.dumps(mutated), encoding="utf-8")
        # Commit EVERYTHING under docs/evidence (registry + all mutated reports +
        # the new P1 report): git clone only carries committed content, so any
        # mutated report left uncommitted would silently revert to its original
        # head_sha inside the shallow clone and break digest/run cross-checks.
        git("add", "docs/evidence")
        git("commit", "-m", "pin registry and P1 fixture report")

        if merge_feature:
            git("merge", "--no-ff", self.P1_FEATURE_REF, "-m", "merge feature into main")
        return tmp, base, mutated, c1, c2

    # -- P1: run_map ref/event + mainline reachability ----------------------

    def test_p1_run_map_records_head_ref_and_event(self) -> None:
        tmp, base, reg = self._build_fixture_repo()
        self.addCleanup(tmp.cleanup)
        report_path = base / "docs/evidence/reports/2026-11-29-baseline-verification.json"
        rep_obj = json.loads(report_path.read_text(encoding="utf-8"))
        legacy_runs = rep_obj.pop("github_actions_runs_on_main")
        rep_obj["github_actions_runs_on_refs"] = [
            {**r, "head_ref": "feature/x", "event": "pull_request"} for r in legacy_runs
        ]
        report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")

        _, run_map, errs = vpe._load_evidence_artifact_runs(
            report_path, "docs/evidence/reports/2026-11-29-baseline-verification.json"
        )
        self.assertEqual(errs, [])
        for rid, entry in run_map.items():
            self.assertEqual(len(entry), 4, msg=rid)
            self.assertEqual(entry[2], "feature/x")
            self.assertEqual(entry[3], "pull_request")

        # Legacy key implies main/push rather than fabricating per-entry refs.
        rep_obj["github_actions_runs_on_main"] = legacy_runs
        del rep_obj["github_actions_runs_on_refs"]
        report_path.write_text(json.dumps(rep_obj, indent=2), encoding="utf-8")
        _, legacy_map, errs = vpe._load_evidence_artifact_runs(
            report_path, "docs/evidence/reports/2026-11-29-baseline-verification.json"
        )
        self.assertEqual(errs, [])
        for rid, entry in legacy_map.items():
            self.assertEqual(entry[2], "main")
            self.assertEqual(entry[3], "push")

    def test_p1_rejects_proven_claim_backed_by_non_main_run_unreachable_from_main(self) -> None:
        tmp, base, _reg, _c1, _c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertFalse(res["ok"])
        self.assertTrue(
            any(
                "CAP-KERNEL-001" in e
                and f"workflow run {self.P1_RUN_ID}" in e
                and "not reachable from main" in e
                for e in res["errors"]
            ),
            msg=res["errors"],
        )
        self.assertFalse(any("verified_commit_sha missing in git" in e for e in res["errors"]))
        self.assertEqual(
            res["git_commit_presence"]["reachability_from_main"]["CAP-KERNEL-001"],
            "UNREACHABLE",
        )

    def test_p1_accepts_proven_claim_backed_by_pr_run_whose_commit_reaches_main(self) -> None:
        # The CAP-CELIA-RT-001 pattern: the CI run executed on a PR branch, but
        # the verified commit was merged into the mainline — the claim stands.
        tmp, base, _reg, _c1, _c2 = self._build_p1_fixture(merge_feature=True)
        self.addCleanup(tmp.cleanup)
        res = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertTrue(res["ok"], msg=res["errors"])
        self.assertEqual(res["warnings"], [])
        self.assertEqual(
            res["git_commit_presence"]["reachability_from_main"]["CAP-KERNEL-001"],
            "REACHABLE",
        )

    def test_p1_reachability_check_is_gated_off_in_shallow_clone(self) -> None:
        tmp, base, _reg, _c1, _c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        shallow_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(shallow_tmp.cleanup)
        shallow_dir = Path(shallow_tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", f"file://{base}", str(shallow_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
        res = vpe.validate_repository(shallow_dir, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertTrue(res["ok"], msg=res["errors"])
        self.assertTrue(res["git_shallow_clone"])
        self.assertFalse(any("reachable from main" in e for e in res["errors"]))
        # Gated off: no reachability diagnostics were computed at all.
        self.assertNotIn("reachability_from_main", res["git_commit_presence"])

    # -- P2: tri-state commit presence ---------------------------------------

    def test_p2_commit_presence_is_tri_state(self) -> None:
        tmp, base, _reg, c1, c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        self.assertEqual(vpe._git_commit_presence(base, c1), "PRESENT")
        self.assertEqual(vpe._git_commit_presence(base, c2), "PRESENT")
        self.assertEqual(vpe._git_commit_presence(base, "0" * 40), "ABSENT")

        shallow_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(shallow_tmp.cleanup)
        shallow_dir = Path(shallow_tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", f"file://{base}", str(shallow_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
        # c2 was never fetched into the shallow clone: UNKNOWN, not ABSENT.
        self.assertEqual(vpe._git_commit_presence(shallow_dir, c2), "UNKNOWN")

    def test_p2_absent_shas_fail_only_in_full_repo(self) -> None:
        tmp, base, _reg, _c1, _c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        bogus = "1" * 40
        mutated_path = base / "docs/evidence/registry.json"
        reg = json.loads(mutated_path.read_text(encoding="utf-8"))
        reg["baseline_commit_sha"] = bogus
        for cap in reg["capabilities"]:
            cap["verification"]["verified_commit_sha"] = bogus
        mutated_path.write_text(json.dumps(reg), encoding="utf-8")

        full = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertFalse(full["ok"])
        self.assertTrue(
            any("baseline_commit_sha not found in git history" in e for e in full["errors"])
        )
        self.assertTrue(
            any("verified_commit_sha missing in git" in e for e in full["errors"])
        )

        shallow_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(shallow_tmp.cleanup)
        shallow_dir = Path(shallow_tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", f"file://{base}", str(shallow_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
        shallow = vpe.validate_repository(shallow_dir, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertTrue(shallow["ok"], msg=shallow["errors"])
        self.assertEqual(shallow["git_commit_presence"]["baseline_commit_sha"], "UNKNOWN")

    # -- P3: read-only onboarding trust tiers --------------------------------

    def test_p3_onboarding_brief_exposes_trust_tiers_read_only(self) -> None:
        reg_path = ROOT / "docs/evidence/registry.json"
        before = reg_path.read_bytes()
        brief = vpe.build_onboarding_brief(ROOT)
        self.assertEqual(reg_path.read_bytes(), before, "onboarding brief must not modify data")

        tiers = brief["capability_trust_tiers"]
        self.assertIn("tiers", tiers)
        # Environment-agnostic: the flag must honestly mirror the checkout's
        # git depth (shallow locally, full in the CI full-git runner).
        self.assertEqual(tiers["git_history_available"], not vpe._git_is_shallow_repo(ROOT))
        t = tiers["tiers"]
        for key in (
            "main_ci_backed",
            "pr_run_backed_main_commit",
            "pr_run_backed_unreachable",
            "pr_run_backed_unverifiable",
            "proven_without_ci_run",
        ):
            self.assertIn(key, t)
        # CAP-CELIA-RT-001 and CAP-SEC-INTEL-001 were re-anchored to the
        # squash-merge commit of PR #251 (bb66961) after their previous PR
        # branch anchor was squashed away; their backing runs now declare
        # main, so every PROVEN capability is main_ci_backed in any checkout.
        self.assertEqual(len(t["main_ci_backed"]), 27)
        self.assertIn("CAP-CELIA-RT-001", t["main_ci_backed"])
        self.assertIn("CAP-SEC-INTEL-001", t["main_ci_backed"])
        self.assertEqual(t["pr_run_backed_unverifiable"], [])
        self.assertEqual(t["pr_run_backed_unreachable"], [])

    def test_p3_trust_tiers_classify_full_git_fixture(self) -> None:
        tmp, base, reg, _c1, _c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        tiers = vpe.capability_trust_tiers(base, reg)
        self.assertTrue(tiers["git_history_available"])
        t = tiers["tiers"]
        self.assertIn("CAP-KERNEL-001", t["pr_run_backed_unreachable"])
        # 27 PROVEN in the fixture: CAP-KERNEL-001 is the P1 subject; the
        # other 26 declare main-backed runs (the live registry was re-anchored
        # to the PR #251 squash-merge commit, so CAP-CELIA-RT-001 and
        # CAP-SEC-INTEL-001 are main_ci_backed now).
        self.assertEqual(len(t["main_ci_backed"]), 26)
        self.assertIn("CAP-CELIA-RT-001", t["main_ci_backed"])
        self.assertIn("CAP-SEC-INTEL-001", t["main_ci_backed"])
        self.assertEqual(t["pr_run_backed_unreachable"], ["CAP-KERNEL-001"])

        tmp2, base2, reg2, _c1b, _c2b = self._build_p1_fixture(merge_feature=True)
        self.addCleanup(tmp2.cleanup)
        tiers2 = vpe.capability_trust_tiers(base2, reg2)
        t2 = tiers2["tiers"]
        self.assertIn("CAP-KERNEL-001", t2["pr_run_backed_main_commit"])
        self.assertNotIn("CAP-KERNEL-001", t2["pr_run_backed_unreachable"])

    # -- P4: effective_check_git gating + P5: source invariants -------------

    def test_p4_new_policy_checks_are_effective_check_git_gated(self) -> None:
        # Same unreachable-PROVEN fixture: full repo fails, shallow clone passes.
        tmp, base, _reg, _c1, _c2 = self._build_p1_fixture(merge_feature=False)
        self.addCleanup(tmp.cleanup)
        full = vpe.validate_repository(base, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertFalse(full["ok"])

        shallow_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(shallow_tmp.cleanup)
        shallow_dir = Path(shallow_tmp.name) / "shallow"
        subprocess.run(
            ["git", "clone", "--depth", "1", f"file://{base}", str(shallow_dir)],
            capture_output=True,
            text=True,
            check=True,
        )
        shallow = vpe.validate_repository(shallow_dir, as_of=dt.date(2026, 11, 29), check_git=True)
        self.assertTrue(shallow["ok"], msg=shallow["errors"])
        self.assertTrue(shallow["git_shallow_clone"])

    def test_p5_validator_source_defines_tri_state_policy_helpers(self) -> None:
        src = (ROOT / "scripts/verify_project_evidence.py").read_text(encoding="utf-8")
        self.assertIn("def _git_commit_presence", src)
        self.assertIn("def _git_is_reachable_from_main", src)
        self.assertIn("def capability_trust_tiers", src)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec", "compile"}:
                    self.fail(f"forbidden dynamic execution call: {node.func.id}")
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value:
                        self.fail("subprocess with shell=True is forbidden")


if __name__ == "__main__":
    unittest.main()
