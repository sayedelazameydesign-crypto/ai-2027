#!/usr/bin/env python3
"""Hermetic tests for AI-2027 Security Intelligence P0/P1 ($0, offline).

Gates:
  1. Finding lifecycle honesty (no CONFIRMED/REJECTED without verification_ref)
  2. Bundle digest determinism + tamper evidence + dedupe
  3. Secret scanner redaction (full matched values NEVER leave the scanner)
  4. Dangerous-pattern scanner candidate production
  5. Workflow permissions scanner
  6. Zero-cost routing (paid/network routes refused; budget enforced)
  7. Hermes adapter: read-only plan executes; writes refused without a grant
  8. RemediationGate: apply requires a digest-bound human grant (fail-closed)
  9. Digest binding: post-approval content change voids the approval
 10. Dashboard truthfulness (Arabic-first, no secret values, counts correct)
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from celia_runtime import (  # noqa: E402
    PermissionGateway,
    PermissionLevel,
)
from security_intel import (  # noqa: E402
    DangerousPatternScanner,
    Finding,
    FindingStatus,
    FindingsBundle,
    HermesSecurityAdapter,
    ProposedFix,
    RemediationGate,
    RouteDecision,
    SecurityTaskType,
    SecretPatternScanner,
    Severity,
    WorkflowPermissionScanner,
    render_dashboard,
    run_full_scan,
)
from security_intel.model_routing import ZeroCostModelRouter  # noqa: E402


class FindingLifecycleTests(unittest.TestCase):
    def test_01_confirmation_requires_independent_verification_ref(self) -> None:
        finding = Finding(
            scanner="secret_scan", rule_id="aws_access_key_id", severity=Severity.CRITICAL,
            path="docs/x.md", line=3, title="AWS key shape",
            description="candidate", redacted_excerpt="AKIA…[REDACTED len=20]",
        )
        self.assertEqual(finding.status, FindingStatus.CANDIDATE)
        with self.assertRaises(ValueError):
            finding.with_status(FindingStatus.CONFIRMED, "   ")
        confirmed = finding.with_status(FindingStatus.CONFIRMED, "manual review by sayed")
        self.assertEqual(confirmed.status, FindingStatus.CONFIRMED)

    def test_02_bundle_digest_tamper_evident_and_deduped(self) -> None:
        f1 = Finding(scanner="code_scan", rule_id="eval_or_exec", severity=Severity.MEDIUM,
                     path="a/b.py", line=10, title="eval", description="d")
        f2 = Finding(scanner="code_scan", rule_id="eval_or_exec", severity=Severity.MEDIUM,
                     path="a/b.py", line=10, title="eval", description="d")
        bundle = FindingsBundle([f1, f2])
        self.assertEqual(len(bundle.findings), 1)
        digest = bundle.digest()
        self.assertEqual(bundle.digest(), digest)
        bundle.apply_verification(f1.finding_id, FindingStatus.REJECTED, "fixture check #1")
        self.assertNotEqual(bundle.digest(), digest)
        with self.assertRaises(ValueError):
            bundle.apply_verification(f1.finding_id, FindingStatus.CANDIDATE, "nope")


class ScannerTests(unittest.TestCase):
    def _fixture_root(self, tmp: Path) -> Path:
        root = tmp / "repo"
        (root / "app").mkdir(parents=True)
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / "app" / "code.py").write_text(
            "token = 'ghp_" + "a" * 36 + "'\n"
            "result = eval(user_input)\n"
            "session = requests.post(url, data=p, verify=False)\n",
            encoding="utf-8",
        )
        (root / ".github" / "workflows" / "loose.yml").write_text(
            "name: loose\non: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps: []\n",
            encoding="utf-8",
        )
        (root / ".github" / "workflows" / "pinned.yml").write_text(
            "name: pinned\npermissions:\n  contents: read\non: push\njobs: {}\n",
            encoding="utf-8",
        )
        return root

    def test_03_secret_values_are_redacted_and_never_persisted(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-redact-") as tmp:
            root = self._fixture_root(Path(tmp))
            bundle = SecretPatternScanner().scan(root)
            github_pat_rule_hits = [
                f for f in bundle.findings if f.rule_id == "github_token"
            ]
            self.assertEqual(len(github_pat_rule_hits), 1)
            hit = github_pat_rule_hits[0]
            self.assertEqual(hit.status, FindingStatus.CANDIDATE)
            # Engine-style masking: prefix hint + length, never the value.
            self.assertIn("…(40 chars)", hit.redacted_excerpt)
            self.assertTrue(hit.redacted_excerpt.startswith("ghp_aa"))
            # The full fake token value must not exist anywhere in the bundle.
            full_token = "ghp_" + "a" * 36
            self.assertNotIn(full_token, json.dumps(bundle.to_dict()))

    def test_04_dangerous_and_workflow_scanners_produce_candidates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-code-") as tmp:
            root = self._fixture_root(Path(tmp))
            code_bundle = DangerousPatternScanner().scan(root)
            rule_ids = {f.rule_id for f in code_bundle.findings}
            self.assertIn("eval_or_exec", rule_ids)
            self.assertIn("tls_verify_disabled", rule_ids)
            wf_bundle = WorkflowPermissionScanner().scan(root)
            self.assertEqual(len(wf_bundle.findings), 1)
            self.assertEqual(wf_bundle.findings[0].path, ".github/workflows/loose.yml")

    def test_05_full_scan_merges_and_skips_dependency_dirs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-full-") as tmp:
            root = self._fixture_root(Path(tmp))
            (root / "venv").mkdir(parents=True, exist_ok=True)
            venv_file = root / "venv" / "leak.py"
            venv_file.write_text("token = 'ghp_" + "b" * 36 + "'\n", encoding="utf-8")
            bundle = run_full_scan(root)
            self.assertFalse(any(f.path.startswith("venv/") for f in bundle.findings))
            scanners = {f.scanner for f in bundle.findings}
            self.assertEqual(scanners, {"secret_scan", "code_scan", "workflow_scan"})


class ZeroCostRoutingTests(unittest.TestCase):
    def test_06_router_refuses_paid_or_network_and_enforces_budget(self) -> None:
        router = ZeroCostModelRouter()
        decision = router.route(
            SecurityTaskType.SECRET_SCAN, environ={"AI2027_MAX_SPEND_USD": "0"}
        )
        self.assertEqual(decision.cost_usd, 0.0)
        self.assertFalse(decision.network)
        with self.assertRaises(ValueError):
            RouteDecision(
                task_type=SecurityTaskType.SECRET_SCAN,
                executor="paid_api", cost_usd=0.01, network=True,
            )


class HermesAdapterTests(unittest.TestCase):
    def test_07_plan_is_read_only_and_scan_executes_through_gateway(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-hermes-") as tmp:
            adapter = HermesSecurityAdapter()
            plan = adapter.plan_p0()
            self.assertTrue(plan)
            self.assertTrue(
                all(t.permission_level == PermissionLevel.READ_ONLY for t in plan)
            )
            root = Path(tmp) / "repo"
            (root / "src").mkdir(parents=True)
            (root / "src" / "m.py").write_text("x = eval('2+2')\n", encoding="utf-8")
            bundle = adapter.execute_scan(root)
            self.assertGreaterEqual(len(bundle.findings), 1)

    def test_08_remediation_step_requires_gateway_grant_fail_closed(self) -> None:
        adapter = HermesSecurityAdapter()
        step = adapter.request_remediation_step(
            task_id="fix-1", path="docs/a.md", description="rotate pattern"
        )
        self.assertEqual(step.required_level, PermissionLevel.APPROVED_WRITE)
        with self.assertRaises(PermissionError):
            adapter.gateway.enforce(task_id="fix-1", step=step)


class RemediationGateTests(unittest.TestCase):
    def _fix(self, finding: Finding) -> ProposedFix:
        return ProposedFix(
            finding=finding,
            path="app/notes.txt",
            new_content="fixed content\n",
            diff_summary="replace vulnerable line",
        )

    def _finding(self) -> Finding:
        return Finding(
            scanner="code_scan", rule_id="eval_or_exec", severity=Severity.MEDIUM,
            path="app/notes.txt", line=1, title="eval", description="d",
        )

    def test_09_apply_requires_bound_grant_and_binds_exact_digest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-gate-") as tmp:
            root = Path(tmp)
            (root / "app").mkdir()
            gateway = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY)
            gate = RemediationGate(root, gateway)
            fix = self._fix(self._finding())
            # No grant yet -> fail-closed PermissionError, file untouched.
            with self.assertRaises(PermissionError):
                gate.apply(fix, task_id="fix-9", approver="sayed")
            self.assertFalse((root / "app" / "notes.txt").exists())

            # Human approves the EXACT fix -> digest-bound grant -> allowed.
            gate.register_human_approval(task_id="fix-9", fix=fix, approver="sayed", note="approved")
            written = gate.apply(fix, task_id="fix-9", approver="sayed")
            self.assertTrue(written.is_file())
            self.assertEqual(written.read_text(encoding="utf-8"), "fixed content\n")

    def test_10_post_approval_change_and_path_escape_are_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-gate2-") as tmp:
            root = Path(tmp)
            (root / "app").mkdir()
            gateway = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY)
            gate = RemediationGate(root, gateway)
            fix = self._fix(self._finding())
            gate.register_human_approval(task_id="fix-10", fix=fix, approver="sayed")
            # Tamper the content AFTER approval: the step digest changes -> denied.
            tampered = ProposedFix(
                finding=fix.finding, path=fix.path,
                new_content="MALICIOUS CONTENT\n", diff_summary=fix.diff_summary,
            )
            with self.assertRaises(PermissionError):
                gate.apply(tampered, task_id="fix-10", approver="sayed")
            # Path escape outside the scan root -> refused before any I/O.
            escape = ProposedFix(
                finding=fix.finding, path="../outside.txt",
                new_content="x\n", diff_summary="escape",
            )
            with self.assertRaises(ValueError):
                gate.apply(escape, task_id="fix-10", approver="sayed")


class DashboardTests(unittest.TestCase):
    def test_11_dashboard_truthful_and_leak_free(self) -> None:
        finding = Finding(
            scanner="secret_scan", rule_id="aws_access_key_id", severity=Severity.CRITICAL,
            path="docs/x.md", line=2, title="AWS key shape", description="d",
            redacted_excerpt="AKIA…[REDACTED len=20]",
        )
        bundle = FindingsBundle([finding])
        html = render_dashboard(bundle, generated_note="note")
        self.assertIn("لوحة الفحص الأمني", html)
        self.assertIn("CANDIDATE", html)
        self.assertIn("مرشّحة", html)
        self.assertIn("AKIA…[REDACTED len=20]", html)
        self.assertNotIn("$0.01", html)
        self.assertIn("$0", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
