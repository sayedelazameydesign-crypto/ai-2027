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
from unittest import mock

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


class ProjectMemoryEvidenceTests(unittest.TestCase):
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


class GitDriftErrorVsDriftTests(unittest.TestCase):
    """The evidence gateway must separate genuine code drift from git tooling
    failures. A git error (missing binary, timeout, non-diff exit code) must
    still fail closed, but must never be reported as if content had drifted."""

    ANCHOR = "661b656b8630b299c6fc915d24ffceda2c79da70"

    def _cap(self, requires_zero: bool = True) -> dict[str, object]:
        return {
            "verification": {
                "verified_at": "2026-11-29",
                "run_head_sha": self.ANCHOR,
                "verified_commit_sha": self.ANCHOR,
            },
            "freshness_policy": {
                "mode": "CODE_COUPLED",
                "max_age_days": 90,
                "requires_zero_code_drift": requires_zero,
            },
            "source": {"watched_paths": ["scripts/kernel_guard.py"]},
        }

    def _fake_run(self, diff_rc: int = 0, status_rc: int = 0, status_out: str = ""):
        def run(args, *, cwd=None, capture_output=False, text=False, timeout=None, check=False):
            sub = args[1] if len(args) > 1 else ""
            if sub == "diff":
                return subprocess.CompletedProcess(args, diff_rc, "", "")
            if sub == "status":
                return subprocess.CompletedProcess(args, status_rc, status_out, "")
            return subprocess.CompletedProcess(args, 0, "", "")

        return run

    def _evaluate(self, **run_patch: object):
        with mock.patch.object(vpe.subprocess, "run", side_effect=self._fake_run(**run_patch)):
            return vpe.evaluate_freshness(
                self._cap(), repo_root=ROOT, as_of=dt.date(2026, 11, 29),
                check_git=True, target_ref="HEAD",
            )

    def test_clean_diff_and_status_yields_fresh(self) -> None:
        fresh, reason = self._evaluate(diff_rc=0, status_rc=0, status_out="")
        self.assertEqual(fresh, "FRESH")
        self.assertEqual(reason, "within_policy_and_zero_drift")

    def test_committed_content_drift_reports_code_drift_reason(self) -> None:
        fresh, reason = self._evaluate(diff_rc=1)
        self.assertEqual(fresh, "STALE")
        self.assertTrue(reason.startswith("code_drift_since_"))

    def test_working_tree_drift_reports_code_drift_reason(self) -> None:
        fresh, reason = self._evaluate(
            diff_rc=0, status_rc=0, status_out=" M scripts/kernel_guard.py\n"
        )
        self.assertEqual(fresh, "STALE")
        self.assertTrue(reason.startswith("code_drift_since_"))

    def test_git_error_exit_code_is_distinct_from_drift(self) -> None:
        fresh, reason = self._evaluate(diff_rc=128)
        self.assertEqual(fresh, "STALE")
        self.assertTrue(reason.startswith("git_error_during_drift_check("))
        self.assertFalse(reason.startswith("code_drift_since_"))

    def test_git_timeout_is_distinct_from_drift(self) -> None:
        with mock.patch.object(
            vpe.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 15)
        ):
            fresh, reason = vpe.evaluate_freshness(
                self._cap(), repo_root=ROOT, as_of=dt.date(2026, 11, 29),
                check_git=True, target_ref="HEAD",
            )
        self.assertEqual(fresh, "STALE")
        self.assertTrue(reason.startswith("git_error_during_drift_check("))
        self.assertFalse(reason.startswith("code_drift_since_"))

    def test_git_binary_missing_is_distinct_from_drift(self) -> None:
        with mock.patch.object(
            vpe.subprocess, "run", side_effect=FileNotFoundError("git not found")
        ):
            fresh, reason = vpe.evaluate_freshness(
                self._cap(), repo_root=ROOT, as_of=dt.date(2026, 11, 29),
                check_git=True, target_ref="HEAD",
            )
        self.assertEqual(fresh, "STALE")
        self.assertTrue(reason.startswith("git_error_during_drift_check("))
        self.assertFalse(reason.startswith("code_drift_since_"))

    def test_git_invoke_wraps_infrastructure_failures(self) -> None:
        with mock.patch.object(vpe.subprocess, "run", side_effect=FileNotFoundError("no git")):
            with self.assertRaises(vpe.GitInvocationError):
                vpe._git_invoke(ROOT, ["diff", "--quiet", "a", "b"])
        with mock.patch.object(
            vpe.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 15)
        ):
            with self.assertRaises(vpe.GitInvocationError):
                vpe._git_invoke(ROOT, ["diff", "--quiet", "a", "b"])

    def test_git_has_code_drift_returns_tristate(self) -> None:
        # Ill-formed anchor => DRIFT (fail-closed), no git call needed.
        self.assertIs(
            vpe._git_has_code_drift(ROOT, "zzz", "HEAD", ["scripts/kernel_guard.py"]),
            vpe.DriftVerdict.DRIFT,
        )
        # Empty watched paths => CLEAN (nothing to compare).
        self.assertIs(
            vpe._git_has_code_drift(ROOT, self.ANCHOR, "HEAD", []),
            vpe.DriftVerdict.CLEAN,
        )
        with mock.patch.object(vpe.subprocess, "run", side_effect=self._fake_run(diff_rc=1)):
            self.assertIs(
                vpe._git_has_code_drift(ROOT, self.ANCHOR, "HEAD", ["scripts/kernel_guard.py"]),
                vpe.DriftVerdict.DRIFT,
            )
        with mock.patch.object(vpe.subprocess, "run", side_effect=self._fake_run(diff_rc=128)):
            self.assertIs(
                vpe._git_has_code_drift(ROOT, self.ANCHOR, "HEAD", ["scripts/kernel_guard.py"]),
                vpe.DriftVerdict.ERROR,
            )
        with mock.patch.object(
            vpe.subprocess, "run", side_effect=subprocess.TimeoutExpired(["git"], 15)
        ):
            self.assertIs(
                vpe._git_has_code_drift(ROOT, self.ANCHOR, "HEAD", ["scripts/kernel_guard.py"]),
                vpe.DriftVerdict.ERROR,
            )

    def test_requires_zero_code_drift_false_skips_probe(self) -> None:
        # When zero-drift is not required, git must not even be invoked.
        cap = self._cap(requires_zero=False)
        with mock.patch.object(
            vpe.subprocess, "run", side_effect=AssertionError("git must not run")
        ):
            fresh, reason = vpe.evaluate_freshness(
                cap, repo_root=ROOT, as_of=dt.date(2026, 11, 29),
                check_git=True, target_ref="HEAD",
            )
        self.assertEqual(fresh, "FRESH")


if __name__ == "__main__":
    unittest.main()
