#!/usr/bin/env python3
"""Hermetic unit and cold-start onboarding tests for scripts/verify_project_evidence.py."""
from __future__ import annotations

import ast
import copy
import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts import verify_project_evidence as vpe

ROOT = Path(__file__).resolve().parent.parent


class ProjectMemoryEvidenceTests(unittest.TestCase):
    def _build_fixture_repo(self) -> tuple[tempfile.TemporaryDirectory[str], Path, dict[str, object]]:
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        for rel in vpe.REQUIRED_MEMORY_FILES:
            src = ROOT / rel
            dst = base / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        report_rel = "docs/evidence/reports/2026-11-29-baseline-verification.json"
        (base / report_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / report_rel, base / report_rel)

        reg = json.loads((base / "docs/evidence/registry.json").read_text(encoding="utf-8"))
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
            as_of=dt.date(2026, 11, 29),
            check_git=True,
        )
        self.assertTrue(report["ok"], msg=report["errors"])
        self.assertEqual(report["warnings"], [])
        self.assertGreaterEqual(report["capability_count"], 25)
        self.assertGreaterEqual(report["status_counts"]["PROVEN"], 15)
        self.assertGreaterEqual(report["status_counts"]["FAILED"], 1)
        self.assertGreaterEqual(report["status_counts"]["STALE"], 1)
        self.assertGreaterEqual(report["status_counts"]["SIMULATED"], 1)
        self.assertGreaterEqual(report["status_counts"]["DECLARED"], 3)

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
        self.assertTrue(any("CAP-PY27-STUDIO-API-001" in e and "age_exceeded" in e for e in res["errors"]))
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
        self.assertIn("CAP-PY27-STUDIO-API-001 [0.0.0.0:8080]", brief["local_or_container_runtime_proven"])
        self.assertEqual(brief["public_production_proven_now"], [])
        self.assertTrue(any("CAP-BOT-SCHEDULED-001" in item for item in brief["failed_capabilities"]))
        self.assertTrue(any("CAP-PAGES-PUBLIC-HTTP-001" in item for item in brief["stale_capabilities"]))
        self.assertGreaterEqual(len(brief["protected_invariants"]), 5)


if __name__ == "__main__":
    unittest.main()
