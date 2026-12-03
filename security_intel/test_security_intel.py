#!/usr/bin/env python3
"""Hermetic tests for AI-2027 Security Intelligence P0/P1 ($0, offline).

Gates:
  A. Finding lifecycle: free text is refused; only structured, checkable
     evidence (repo test node / CI run / PR review / commit URL) can move a
     finding; illegal transitions are refused; test evidence must exist.
  B. Scanner redaction, adversarial: a fake secret on the SAME line as eval()
     / verify=False / shell=True never reaches the findings JSON, the rendered
     dashboard, CLI stdout, or the workflow artifact guard.
  C. Known fixtures: exact per-line fingerprints; a real secret next to a
     canary (same file, same rule) stays an untagged CANDIDATE; nothing is
     auto-rejected; registry entries are not stale.
  D. Local executor routing is zero-cost and is not model routing.
  E. Local coordinator: read-only plan; writes refused without approval.
  F. RemediationGate: writes only with a valid ADR-0006 passkey-signed
     assertion bound to the exact fix; single-use across restart; every
     outcome audited in a hash-chained log; tampered audit -> no write.
  G. Dashboard truthfulness.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from celia_runtime import PermissionGateway, PermissionLevel  # noqa: E402
from security_intel import (  # noqa: E402
    REMEDIATION_ACTION,
    DangerousPatternScanner,
    Finding,
    FindingStatus,
    FindingsBundle,
    LocalExecutorRouter,
    LocalSecurityCoordinator,
    ProposedFix,
    RemediationDenied,
    RemediationGate,
    RouteDecision,
    SecurityTaskType,
    SecretPatternScanner,
    Severity,
    VerificationKind,
    VerificationRecord,
    WorkflowPermissionScanner,
    render_dashboard,
    run_full_scan,
)
from security_intel.__main__ import main as cli_main  # noqa: E402
from security_intel.artifact_guard import find_secret_shapes  # noqa: E402
from security_intel import known_fixtures  # noqa: E402
from security_intel.known_fixtures import KNOWN_FIXTURES, fixture_fingerprint  # noqa: E402
from security_intel import remediation as remediation_module  # noqa: E402
from security_intel.scanners import DANGEROUS_RULES  # noqa: E402
from security_intel.remediation import _governed_executor  # noqa: E402

REPO = "sayedelazameydesign-crypto/ai-2027"
# Fake credentials are assembled at runtime so this file never contains a
# literal credential shape (the pre-commit secret gate scans it).
FAKE_GH_TOKEN = "gh" + "p_" + "Qx7Lm2Pz9Rt4Vb8Nc3Kw6Hy1Jd5Fg0Ts2Ae4Uo"
# An opaque value with no credential-like name or shape: the secret engine does
# NOT detect it, so its absence from outputs proves code excerpts are gone.
FAKE_OPAQUE_CANARY = "Tr0ub4dor" + "-opaque-canary"


def _finding(**overrides: object) -> Finding:
    base: dict[str, object] = dict(
        scanner="secret_scan", rule_id="aws_access_key", severity=Severity.CRITICAL,
        path="docs/x.md", line=3, title="AWS key shape", description="candidate",
        redacted_excerpt="AKIAIO…(20 chars)",
    )
    base.update(overrides)
    return Finding(**base)  # type: ignore[arg-type]


def _review(ref: str = f"https://github.com/{REPO}/pull/250#pullrequestreview-123456") -> VerificationRecord:
    return VerificationRecord(kind=VerificationKind.REVIEW, reference=ref, verified_by="sayedelazamey")


class FindingLifecycleTests(unittest.TestCase):
    def test_01_free_text_and_unverifiable_references_are_refused(self) -> None:
        finding = _finding()
        self.assertEqual(finding.status, FindingStatus.CANDIDATE)
        # The exact string the previous model accepted is now refused.
        with self.assertRaises(ValueError):
            finding.with_status(FindingStatus.CONFIRMED, "manual review by sayed")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Finding(**{**_finding().__dict__, "status": FindingStatus.CONFIRMED, "verification": None,
                       "finding_id": ""})
        bad_refs = [
            (VerificationKind.REVIEW, "manual review by sayed"),
            (VerificationKind.REVIEW, "https://github.com/someone-else/repo/pull/1#pullrequestreview-9"),
            (VerificationKind.REVIEW, f"http://github.com/{REPO}/pull/1#pullrequestreview-9"),
            (VerificationKind.CI_RUN, f"https://github.com/{REPO}/actions/runs/12"),
            (VerificationKind.CI_RUN, f"https://github.com/{REPO}/actions/runs/46979301284?x=1"),
            (VerificationKind.COMMIT, f"https://github.com/{REPO}/commit/abc123"),
            (VerificationKind.TEST, "tests pass"),
            (VerificationKind.TEST, "../outside/test_x.py::test_a"),
        ]
        for kind, ref in bad_refs:
            with self.subTest(kind=kind, ref=ref), self.assertRaises(ValueError):
                VerificationRecord(kind=kind, reference=ref, verified_by="sayedelazamey")
        with self.assertRaises(ValueError):
            VerificationRecord(kind=VerificationKind.REVIEW,
                               reference=f"https://github.com/{REPO}/pull/1#issuecomment-5",
                               verified_by="manual review by sayed")

    def test_02_structured_evidence_and_transition_rules(self) -> None:
        finding = _finding()
        confirmed = finding.with_status(FindingStatus.CONFIRMED, _review())
        self.assertEqual(confirmed.status, FindingStatus.CONFIRMED)
        self.assertEqual(confirmed.to_dict()["verification"]["kind"], "review")
        commit = VerificationRecord(
            kind=VerificationKind.COMMIT,
            reference=f"https://github.com/{REPO}/commit/" + "a" * 40,
            verified_by="sayedelazamey",
        )
        # Commit evidence can remediate a CONFIRMED finding but cannot confirm one.
        self.assertEqual(confirmed.with_status(FindingStatus.REMEDIATED, commit).status, FindingStatus.REMEDIATED)
        with self.assertRaises(ValueError):
            finding.with_status(FindingStatus.CONFIRMED, commit)
        # Illegal transitions.
        with self.assertRaises(ValueError):
            finding.with_status(FindingStatus.REMEDIATED, commit)
        rejected = finding.with_status(FindingStatus.REJECTED, _review())
        with self.assertRaises(ValueError):
            rejected.with_status(FindingStatus.CONFIRMED, _review())

    def test_03_test_evidence_must_exist_in_the_checkout(self) -> None:
        good = VerificationRecord(
            kind=VerificationKind.TEST,
            reference="security_intel/test_security_intel.py::FindingLifecycleTests::test_03_test_evidence_must_exist_in_the_checkout",
            verified_by="sayedelazamey",
        )
        with self.assertRaises(ValueError):  # must be checked against a checkout
            _finding().with_status(FindingStatus.REJECTED, good)
        self.assertEqual(
            _finding().with_status(FindingStatus.REJECTED, good, repo_root=REPO_ROOT).status,
            FindingStatus.REJECTED,
        )
        missing = VerificationRecord(
            kind=VerificationKind.TEST,
            reference="security_intel/test_security_intel.py::FindingLifecycleTests::test_does_not_exist",
            verified_by="sayedelazamey",
        )
        with self.assertRaises(ValueError):
            _finding().with_status(FindingStatus.REJECTED, missing, repo_root=REPO_ROOT)

    def test_04_bundle_digest_tamper_evident_and_deduped(self) -> None:
        f1 = _finding(scanner="code_scan", rule_id="eval_or_exec", path="a/b.py", line=10, redacted_excerpt="")
        f2 = _finding(scanner="code_scan", rule_id="eval_or_exec", path="a/b.py", line=10, redacted_excerpt="")
        bundle = FindingsBundle([f1, f2])
        self.assertEqual(len(bundle.findings), 1)
        digest = bundle.digest()
        self.assertEqual(bundle.digest(), digest)
        bundle.apply_verification(f1.finding_id, FindingStatus.REJECTED, _review())
        self.assertNotEqual(bundle.digest(), digest)
        with self.assertRaises(ValueError):
            bundle.apply_verification(f1.finding_id, FindingStatus.CANDIDATE, _review())


    def test_24_evidence_repository_is_pinned_not_caller_supplied(self) -> None:
        other = "attacker-org/lookalike"
        with self.assertRaises(TypeError):
            VerificationRecord(kind=VerificationKind.REVIEW,  # type: ignore[call-arg]
                               reference=f"https://github.com/{other}/pull/1#pullrequestreview-123456",
                               verified_by="sayedelazamey", repo=other)
        for kind, ref in (
            (VerificationKind.REVIEW, f"https://github.com/{other}/pull/1#pullrequestreview-123456"),
            (VerificationKind.CI_RUN, f"https://github.com/{other}/actions/runs/46989032575"),
            (VerificationKind.COMMIT, f"https://github.com/{other}/commit/" + "b" * 40),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                VerificationRecord(kind=kind, reference=ref, verified_by="sayedelazamey")
        record = _review()
        self.assertEqual(record.repo, REPO)
        with self.assertRaises(ValueError):
            dataclasses.replace(record, repo=other)  # type: ignore[call-arg]
        forged = object.__new__(VerificationRecord)
        for name, value in (("kind", VerificationKind.REVIEW), ("verified_by", "sayedelazamey"),
                            ("verified_at", record.verified_at), ("repo", other),
                            ("reference", f"https://github.com/{other}/pull/1#pullrequestreview-1")):
            object.__setattr__(forged, name, value)
        with self.assertRaises(ValueError):
            forged.__post_init__()  # re-validation also refuses a smuggled repo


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

    def test_05_secret_values_are_masked_by_the_engine(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-redact-") as tmp:
            root = self._fixture_root(Path(tmp))
            bundle = SecretPatternScanner().scan(root)
            hits = [f for f in bundle.findings if f.rule_id == "github_token"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].status, FindingStatus.CANDIDATE)
            self.assertIn("…(40 chars)", hits[0].redacted_excerpt)
            self.assertNotIn("ghp_" + "a" * 36, json.dumps(bundle.to_dict()))

    def test_06_adversarial_secret_on_same_line_as_dangerous_construct_never_leaks(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-adversarial-") as tmp:
            root = Path(tmp) / "repo"
            (root / "svc").mkdir(parents=True)
            (root / "svc" / "leaky.py").write_text(
                f"cfg = eval('{{\"token\": \"{FAKE_GH_TOKEN}\"}}')\n"
                f"r = requests.get(u, headers={{'Authorization': '{FAKE_GH_TOKEN}'}}, verify=False)\n"
                f"subprocess.run('login --password {FAKE_OPAQUE_CANARY}', shell=True)\n"
                f"obj = pickle.loads(fetch('{FAKE_OPAQUE_CANARY}'))\n",
                encoding="utf-8",
            )
            out = Path(tmp) / "bundle.json"
            dash = Path(tmp) / "dashboard.html"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                rc = cli_main(["scan", "--root", str(root), "--out", str(out), "--dashboard", str(dash)])
            self.assertEqual(rc, 0)
            payload = json.loads(out.read_text(encoding="utf-8"))
            code_rules = {f["rule_id"] for f in payload["findings"] if f["scanner"] == "code_scan"}
            # The dangerous constructs ARE detected on those lines...
            self.assertTrue({"eval_or_exec", "tls_verify_disabled", "subprocess_shell_true", "pickle_loads"} <= code_rules)
            self.assertTrue(all(f["redacted_excerpt"] == "" for f in payload["findings"] if f["scanner"] == "code_scan"))
            # ...but no raw value survives anywhere that gets published.
            published = {
                "findings JSON": out.read_text(encoding="utf-8"),
                "dashboard HTML": dash.read_text(encoding="utf-8"),
                "CLI stdout": stdout.getvalue(),
            }
            for label, text in published.items():
                for raw in (FAKE_GH_TOKEN, FAKE_OPAQUE_CANARY, FAKE_GH_TOKEN[4:20]):
                    with self.subTest(surface=label, value_prefix=raw[:3]):
                        self.assertNotIn(raw, text)
            # The workflow's artifact guard (same engine) finds nothing to block.
            self.assertEqual(find_secret_shapes([out, dash]), [])
            # And the guard DOES block if a raw value ever reaches an artifact.
            leaked = Path(tmp) / "leaked.json"
            leaked.write_text(json.dumps({"redacted_excerpt": FAKE_GH_TOKEN}), encoding="utf-8")
            hits = find_secret_shapes([leaked])
            self.assertEqual(len(hits), 1)
            self.assertNotIn(FAKE_GH_TOKEN, hits[0])
            with contextlib.redirect_stdout(io.StringIO()) as guard_out:
                self.assertEqual(cli_main(["guard-artifacts", str(leaked)]), 1)
            self.assertNotIn(FAKE_GH_TOKEN, guard_out.getvalue())

    def test_26_generated_report_does_not_re_detect_its_own_rule_text(self) -> None:
        # Fixed point: scanning a tree that contains a previously generated
        # bundle + dashboard must add no code_scan findings for those files.
        with tempfile.TemporaryDirectory(prefix="secintel-fixedpoint-") as tmp:
            root = Path(tmp) / "repo"
            (root / "svc").mkdir(parents=True)
            (root / "svc" / "bad.py").write_text(
                "eval(x)\nexec(y)\npickle.loads(b)\nyaml.load(s)\n"
                "subprocess.run(c, shell=True)\nrequests.get(u, verify=False)\n",
                encoding="utf-8",
            )
            reports = root / "docs" / "reports"
            reports.mkdir(parents=True)
            counts = []
            for _ in range(3):
                with contextlib.redirect_stdout(io.StringIO()):
                    cli_main(["scan", "--root", str(root), "--out", str(reports / "bundle.json"),
                              "--dashboard", str(reports / "dashboard.html")])
                payload = json.loads((reports / "bundle.json").read_text(encoding="utf-8"))
                self.assertEqual({f["path"] for f in payload["findings"] if f["scanner"] == "code_scan"},
                                 {"svc/bad.py"})
                counts.append(sum(payload["count_by_status"].values()))
            self.assertEqual(len(set(counts)), 1, counts)  # stable across regenerations
        for rule in DANGEROUS_RULES:
            for other in DANGEROUS_RULES:
                self.assertIsNone(other.pattern.search(rule.title), (rule.rule_id, other.rule_id))
                self.assertIsNone(other.pattern.search(rule.description), (rule.rule_id, other.rule_id))

    def test_07_dangerous_and_workflow_scanners_produce_candidates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-code-") as tmp:
            root = self._fixture_root(Path(tmp))
            code_bundle = DangerousPatternScanner().scan(root)
            rule_ids = {f.rule_id for f in code_bundle.findings}
            self.assertIn("eval_or_exec", rule_ids)
            self.assertIn("tls_verify_disabled", rule_ids)
            self.assertTrue(all(f.redacted_excerpt == "" for f in code_bundle.findings))
            wf_bundle = WorkflowPermissionScanner().scan(root)
            self.assertEqual(len(wf_bundle.findings), 1)
            self.assertEqual(wf_bundle.findings[0].path, ".github/workflows/loose.yml")

    def test_08_full_scan_merges_and_skips_dependency_dirs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-full-") as tmp:
            root = self._fixture_root(Path(tmp))
            (root / "venv").mkdir(parents=True, exist_ok=True)
            (root / "venv" / "leak.py").write_text("token = 'ghp_" + "b" * 36 + "'\n", encoding="utf-8")
            bundle = run_full_scan(root)
            self.assertFalse(any(f.path.startswith("venv/") for f in bundle.findings))
            self.assertEqual({f.scanner for f in bundle.findings}, {"secret_scan", "code_scan", "workflow_scan"})


class KnownFixtureTests(unittest.TestCase):
    def test_09_real_secret_next_to_known_canary_is_not_suppressed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-fixture-") as tmp:
            root = Path(tmp) / "repo"
            (root / "tests").mkdir(parents=True)
            canary_line = "token = 'ghp_" + "c" * 36 + "'"
            real_line = f"token = '{FAKE_GH_TOKEN}'"
            target = root / "tests" / "test_x.py"
            target.write_text(canary_line + "\n" + real_line + "\n", encoding="utf-8")
            fp = fixture_fingerprint("github_token", "tests/test_x.py", canary_line)
            registry = {fp: ("github_token", "tests/test_x.py", "deliberate canary")}
            with patch.dict(known_fixtures.KNOWN_FIXTURES, registry, clear=True):
                bundle = SecretPatternScanner().scan(root)
                by_line = {f.line: f for f in bundle.findings if f.rule_id == "github_token"}
                self.assertEqual(set(by_line), {1, 2})
                self.assertEqual(by_line[1].fixture_id, fp[:16])
                self.assertIsNone(by_line[2].fixture_id, "a real secret next to a canary must stay untagged")
                # Nothing is auto-rejected: both remain CANDIDATE.
                self.assertTrue(all(f.status == FindingStatus.CANDIDATE for f in bundle.findings))
                # Same rule + same path but the canary line was edited -> no match.
                target.write_text(canary_line.replace("c" * 36, "d" * 36) + "\n", encoding="utf-8")
                edited = SecretPatternScanner().scan(root)
                self.assertTrue(all(f.fixture_id is None for f in edited.findings))
                # Non-matching findings never carry a fingerprint in the report.
                serialized = json.dumps(bundle.to_dict())
                self.assertNotIn(fixture_fingerprint("github_token", "tests/test_x.py", real_line)[:16], serialized)

    def test_10_registered_fixtures_are_not_stale(self) -> None:
        self.assertTrue(KNOWN_FIXTURES)
        files = {path for (_, path, _) in KNOWN_FIXTURES.values()}
        with tempfile.TemporaryDirectory(prefix="secintel-registry-") as tmp:
            root = Path(tmp)
            for rel in files:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes((REPO_ROOT / rel).read_bytes())
            bundle = run_full_scan(root)
        tagged = [f for f in bundle.findings if f.fixture_id]
        for fp, (rule_id, path, _why) in KNOWN_FIXTURES.items():
            matches = [f for f in tagged if f.fixture_id == fp[:16]]
            with self.subTest(fixture=fp[:16]):
                self.assertEqual(len(matches), 1, "each registered fixture must match exactly one line")
                self.assertEqual((matches[0].rule_id, matches[0].path), (rule_id, path))
                self.assertEqual(matches[0].status, FindingStatus.CANDIDATE)


class LocalRoutingAndCoordinatorTests(unittest.TestCase):
    def test_11_local_router_is_zero_cost_and_not_model_routing(self) -> None:
        router = LocalExecutorRouter()
        decision = router.route(SecurityTaskType.SECRET_SCAN, environ={"AI2027_MAX_SPEND_USD": "0"})
        self.assertEqual(decision.cost_usd, 0.0)
        self.assertFalse(decision.network)
        self.assertTrue(decision.executor.startswith("security_intel.scanners."))
        with self.assertRaises(ValueError):
            RouteDecision(task_type=SecurityTaskType.SECRET_SCAN, executor="paid_api", cost_usd=0.01, network=True)
        import security_intel.executor_routing as routing_module
        self.assertIn("it is not LLM / AI model routing", routing_module.__doc__ or "")
        import security_intel.local_coordinator as coordinator_module
        self.assertIn("not a Hermes integration", coordinator_module.__doc__ or "")

    def test_12_plan_is_read_only_and_writes_need_approval(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-coord-") as tmp:
            gateway = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY,
                                        replay_ledger_path=Path(tmp) / "l.log")
            coordinator = LocalSecurityCoordinator(gateway)
            plan = coordinator.plan_p0()
            self.assertTrue(plan and all(t.permission_level == PermissionLevel.READ_ONLY for t in plan))
            root = Path(tmp) / "repo"
            (root / "src").mkdir(parents=True)
            (root / "src" / "m.py").write_text("x = eval('2+2')\n", encoding="utf-8")
            self.assertGreaterEqual(len(coordinator.execute_scan(root).findings), 1)
            step = coordinator.request_remediation_step(task_id="fix-1", path="docs/a.md", description="d")
            self.assertEqual(step.required_level, PermissionLevel.APPROVED_WRITE)
            with self.assertRaises(PermissionError):
                gateway.enforce(task_id="fix-1", step=step)


class RemediationGateTests(unittest.TestCase):
    # Deterministic TEST-ONLY key (derived from a public label, not a secret).
    SEED = hashlib.sha256(b"security-intel-unit-test-approval-key").digest()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="secintel-remediate-")
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        (self.root / "app").mkdir(parents=True)
        self.ledger = self.tmp / "state" / "ledger.log"
        self.audit = self.tmp / "state" / "remediation-audit.jsonl"
        self.ed = _governed_executor().ed25519
        self.pub_hex = self.ed.secret_public_key(self.SEED).hex()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _gate(self, pub_hex: str | None = "default") -> RemediationGate:
        gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=self.ledger)
        key = self.pub_hex if pub_hex == "default" else pub_hex
        with patch.dict("os.environ", {}, clear=False) as env:
            env.pop("PA_APPROVAL_SIGNING_PUBKEY", None)
            return RemediationGate(self.root, gw, audit_log_path=self.audit, verification_public_key=key)

    def _fix(self, content: str = "fixed content\n", path: str = "app/notes.txt",
             expected: str | None = "current") -> ProposedFix:
        """``expected="current"``: bind the approval to the target as it is NOW."""
        finding = _finding(scanner="code_scan", rule_id="eval_or_exec", path="app/notes.txt",
                           line=1, title="eval", redacted_excerpt="")
        if expected == "current":
            target = self.root / path
            expected = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
        return ProposedFix(finding=finding, path=path, new_content=content, diff_summary="replace line",
                           expected_original_sha256=expected)

    def _assertion(self, fix: ProposedFix, task_id: str, *, approval_id: str = "appr-0001-remediation",
                   decision: str = "grant", action: str = REMEDIATION_ACTION, minutes: int = 10,
                   seed: bytes | None = None, payload_hash: str | None = None) -> dict[str, str]:
        exp = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ph = payload_hash or fix.approval_payload_hash(task_id)
        msg = _governed_executor().canonical_assertion_message(approval_id, action, ph, decision, exp)
        sig = self.ed.sign(msg, seed or self.SEED)
        return {"approval_id": approval_id, "action": action, "payload_hash": ph,
                "decision": decision, "exp": exp, "signature": base64.b64encode(sig).decode()}

    def _audit_kinds(self) -> list[tuple[str, str | None]]:
        rows = [json.loads(line) for line in self.audit.read_text(encoding="utf-8").splitlines()]
        out = []
        for row in rows:
            body = json.loads(row["payload_json"])
            out.append((body["kind"], body["payload"].get("reason")))
        return out

    def test_13_no_programmatic_or_free_text_approval_path_exists(self) -> None:
        gate = self._gate()
        self.assertFalse(hasattr(gate, "register_human_approval"))
        with self.assertRaises(TypeError):
            gate.apply(self._fix(), task_id="fix-13", approver="sayed")  # type: ignore[call-arg]
        with self.assertRaises(RemediationDenied):
            gate.apply(self._fix(), task_id="fix-13", assertion={"approver": "sayed", "decision": "grant"})
        self.assertFalse((self.root / "app" / "notes.txt").exists())

    def test_14_no_configured_approval_key_denies_every_write(self) -> None:
        gate = self._gate(pub_hex=None)
        fix = self._fix()
        with self.assertRaises(RemediationDenied) as ctx:
            gate.apply(fix, task_id="fix-14", assertion=self._assertion(fix, "fix-14"))
        self.assertEqual(ctx.exception.reason, "assertion_verification_key_missing")
        self.assertFalse((self.root / "app" / "notes.txt").exists())
        self.assertEqual(self._audit_kinds(), [("remediation.denied", "assertion_verification_key_missing")])

    def test_15_signed_approval_writes_once_and_is_single_use_across_restart(self) -> None:
        fix = self._fix()
        assertion = self._assertion(fix, "fix-15")
        written = self._gate().apply(fix, task_id="fix-15", assertion=assertion)
        self.assertEqual(written.read_text(encoding="utf-8"), "fixed content\n")
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-15", assertion=assertion)  # new gateway = restart
        self.assertEqual(ctx.exception.reason, "approval_already_consumed")
        self.assertEqual(
            self._audit_kinds(),
            [("remediation.write_intent", None), ("remediation.applied", None),
             ("remediation.denied", "approval_already_consumed")],
        )
        self.assertEqual(self._gate().interrupted_writes(), [])
        audit_text = self.audit.read_text(encoding="utf-8")
        self.assertNotIn("fixed content", audit_text)
        self.assertNotIn(self.pub_hex, audit_text)

    def test_16_tampered_or_invalid_assertions_are_refused(self) -> None:
        fix = self._fix()
        other_seed = hashlib.sha256(b"some-other-signer").digest()
        tampered_fix = self._fix(content="MALICIOUS CONTENT\n")
        cases = {
            "content changed after approval": (tampered_fix, self._assertion(fix, "fix-16"),
                                               "assertion_field_mismatch:payload_hash"),
            "different task id": (fix, self._assertion(fix, "fix-OTHER"), "assertion_field_mismatch:payload_hash"),
            "wrong signer": (fix, self._assertion(fix, "fix-16", seed=other_seed), "assertion_signature_invalid"),
            "expired": (fix, self._assertion(fix, "fix-16", minutes=-1), "assertion_expired"),
            "deny decision": (fix, self._assertion(fix, "fix-16", decision="deny"), "assertion_invalid_decision"),
            "other action": (fix, self._assertion(fix, "fix-16", action="pa.send_email"),
                             "assertion_field_mismatch:action"),
            "bad approval id": (fix, self._assertion(fix, "fix-16", approval_id="x"), "assertion_malformed"),
        }
        forged = self._assertion(fix, "fix-16")
        forged["payload_hash"] = tampered_fix.approval_payload_hash("fix-16")
        cases["field edited after signing"] = (tampered_fix, forged, "assertion_signature_invalid")
        for label, (candidate_fix, assertion, reason) in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(RemediationDenied) as ctx:
                    self._gate().apply(candidate_fix, task_id="fix-16", assertion=assertion)
                self.assertEqual(ctx.exception.reason, reason)
        self.assertFalse((self.root / "app" / "notes.txt").exists())

    def test_17_path_escape_and_git_writes_refused(self) -> None:
        gate = self._gate()
        for path in ("../outside.txt", ".git/hooks/pre-commit"):
            fix = self._fix(path=path)
            with self.subTest(path=path), self.assertRaises(ValueError):
                gate.apply(fix, task_id="fix-17", assertion=self._assertion(fix, "fix-17"))

    def test_18_tampered_audit_log_blocks_writes(self) -> None:
        fix = self._fix()
        with self.assertRaises(RemediationDenied):
            self._gate(pub_hex=None).apply(fix, task_id="fix-18", assertion=None)  # creates 1 audit row
        rows = self.audit.read_text(encoding="utf-8").splitlines()
        self.audit.write_text(rows[0].replace("remediation.denied", "remediation.applied") + "\n", encoding="utf-8")
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-18", assertion=self._assertion(fix, "fix-18"))
        self.assertEqual(ctx.exception.reason, "audit_log_chain_invalid")
        self.assertFalse((self.root / "app" / "notes.txt").exists())

    def test_19_requires_durable_single_use_ledger(self) -> None:
        mem = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=None,
                                durable_required=False)
        with self.assertRaises(ValueError):
            RemediationGate(self.root, mem, audit_log_path=self.audit, verification_public_key=self.pub_hex)


    # -- symlink-safe write (review of PR #251) --------------------------------
    def _plant_symlink(self, link: Path, dest: Path) -> None:
        try:
            os.symlink(dest, link, target_is_directory=dest.is_dir())
        except (OSError, NotImplementedError) as exc:  # e.g. Windows without symlink privilege
            if os.environ.get("SECINTEL_REQUIRE_SYMLINKS") == "1":
                raise  # CI on Windows must exercise the symlink attacks, not skip them
            self.skipTest(f"symlinks unavailable: {exc}")

    def _symlink_attacks(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        victim = outside / "victim.txt"
        victim.write_text("ORIGINAL\n", encoding="utf-8")
        target = self.root / "app" / "notes.txt"
        target.write_text("old\n", encoding="utf-8")
        # 1. The temp name the previous implementation used, pre-planted as a
        #    symlink to a file outside the root: must NOT be followed.
        self._plant_symlink(self.root / "app" / ".notes.txt.secintel-tmp", victim)
        fix = self._fix(content="patched\n")
        written = self._gate().apply(fix, task_id="fix-21a",
                                     assertion=self._assertion(fix, "fix-21a", approval_id="appr-21a-tmp-link"))
        self.assertEqual(victim.read_text(encoding="utf-8"), "ORIGINAL\n")
        self.assertFalse(written.is_symlink())
        self.assertEqual(written.read_text(encoding="utf-8"), "patched\n")
        self.assertTrue((self.root / "app" / ".notes.txt.secintel-tmp").is_symlink())  # untouched
        self.assertEqual([p.name for p in (self.root / "app").iterdir() if p.name.endswith(".secintel-tmp")],
                         [".notes.txt.secintel-tmp"])  # no temp file left behind
        # 2. The target itself is a symlink to an outside file.
        self._plant_symlink(self.root / "app" / "linked.txt", victim)
        fix = self._fix(content="evil\n", path="app/linked.txt")
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-21b",
                               assertion=self._assertion(fix, "fix-21b", approval_id="appr-21b-target-link"))
        self.assertEqual(ctx.exception.reason, "target_is_symlink")
        # 3. A parent directory component is a symlink to an outside directory.
        self._plant_symlink(self.root / "escape", outside)
        fix = self._fix(content="evil\n", path="escape/victim.txt")
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-21c",
                               assertion=self._assertion(fix, "fix-21c", approval_id="appr-21c-parent-link"))
        self.assertEqual(ctx.exception.reason, "parent_component_not_a_directory")
        self.assertEqual(victim.read_text(encoding="utf-8"), "ORIGINAL\n")
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["victim.txt"])
        kinds = self._audit_kinds()
        self.assertIn(("remediation.write_failed", "target_is_symlink"), kinds)
        self.assertIn(("remediation.write_failed", "parent_component_not_a_directory"), kinds)
        self.assertEqual(self._gate().interrupted_writes(), [])

    def test_21_symlink_planted_at_temp_target_or_parent_never_escapes_root(self) -> None:
        self._symlink_attacks()

    def test_22_portable_fallback_write_path_resists_the_same_symlink_attacks(self) -> None:
        # The Windows code path (no dir_fd), exercised on every OS.
        with patch.object(remediation_module, "_DIR_FD_WRITES", False):
            self._symlink_attacks()

    # -- two-phase audit ----------------------------------------------------------
    def test_23_write_intent_precedes_effect_and_interrupted_writes_are_reported(self) -> None:
        real_append = remediation_module._AuditTx.append

        def failing_on(kind_to_fail: str):
            def _append(log, *, kind, task_id, payload):  # type: ignore[no-untyped-def]
                if kind == kind_to_fail:
                    raise OSError("injected audit failure")
                return real_append(log, kind=kind, task_id=task_id, payload=payload)
            return _append

        target = self.root / "app" / "notes.txt"
        # Intent cannot be recorded -> no write (approval stays consumed: fail-closed).
        fix = self._fix(content="phase-one\n")
        assertion = self._assertion(fix, "fix-23a", approval_id="appr-23a-intent")
        with patch.object(remediation_module._AuditTx, "append", failing_on("remediation.write_intent")):
            with self.assertRaises(OSError):
                self._gate().apply(fix, task_id="fix-23a", assertion=assertion)
        self.assertFalse(target.exists())
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-23a", assertion=assertion)
        self.assertEqual(ctx.exception.reason, "approval_already_consumed")
        # Effect happens but the outcome record cannot be appended -> the caller
        # gets durability_uncertain (post-replace) and the intent stays open.
        fix = self._fix(content="phase-two\n")
        with patch.object(remediation_module._AuditTx, "append", failing_on("remediation.applied")):
            with self.assertRaises(remediation_module.RemediationDurabilityUncertain) as uctx:
                self._gate().apply(fix, task_id="fix-23b",
                                   assertion=self._assertion(fix, "fix-23b", approval_id="appr-23b-outcome"))
        self.assertEqual(uctx.exception.reason, "error_after_replace:OSError")
        self.assertEqual(target.read_text(encoding="utf-8"), "phase-two\n")
        interrupted = self._gate().interrupted_writes()
        self.assertEqual([i["approval_id"] for i in interrupted], ["appr-23b-outcome"])
        self.assertEqual(interrupted[0]["payload_hash"], fix.approval_payload_hash("fix-23b"))
        self.assertNotIn("phase-two", self.audit.read_text(encoding="utf-8"))


    # -- round 3: durability, audit-log hardening, concurrency, write failures ----
    def _dir_fsync_fails(self):  # type: ignore[no-untyped-def]
        real_fsync = os.fsync

        def fsync(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(5, "injected directory fsync failure")
            real_fsync(fd)
        return patch.object(remediation_module.os, "fsync", fsync)

    def _assert_uncertain(self, fix: ProposedFix, task_id: str, approval_id: str, reason_prefix: str) -> None:
        with self.assertRaises(remediation_module.RemediationDurabilityUncertain) as ctx:
            self._gate_apply_with(fix, task_id, approval_id)
        self.assertTrue(ctx.exception.reason.startswith(reason_prefix), ctx.exception.reason)
        on_disk = (self.root / fix.path).read_bytes()
        self.assertEqual(on_disk, fix.new_content.encode("utf-8"))  # replaced...
        pending = {p["approval_id"]: p for p in self._gate().interrupted_writes()}
        self.assertEqual(pending[approval_id]["state"], "durability_uncertain")  # ...but not "applied"
        self.assertEqual(pending[approval_id]["new_content_sha256"], hashlib.sha256(on_disk).hexdigest())
        kinds = [k for k, _ in self._audit_kinds()]
        self.assertEqual(kinds[-2:], ["remediation.write_intent", "remediation.durability_uncertain"])

    def _gate_apply_with(self, fix: ProposedFix, task_id: str, approval_id: str) -> Path:
        return self._gate().apply(fix, task_id=task_id,
                                  assertion=self._assertion(fix, task_id, approval_id=approval_id))

    def test_27_failed_directory_fsync_is_durability_uncertain_never_applied(self) -> None:
        # Create the audit log and the L4 ledger first: creating either one with a
        # failing directory fsync is (correctly) refused before any write.
        self._gate_apply_with(self._fix(content="prime\n", path="app/prime.txt"), "fix-27p", "appr-27p-prime")
        if os.name == "nt":
            # Real Windows: a directory created on the way cannot be fsynced...
            self._assert_uncertain(self._fix(content="w1\n", path="newdir/a.txt"), "fix-27a",
                                   "appr-27a-newdir", "new_directory_not_synced_on_windows")
            # ...and a write-through move that reports failure after moving is uncertain.
            real = remediation_module._replace_durable_windows

            def moved_then_failed(src: Path, dst: Path) -> None:
                real(src, dst)
                raise OSError(5, "injected write-through failure")
            with patch.object(remediation_module, "_replace_durable_windows", moved_then_failed):
                self._assert_uncertain(self._fix(content="w2\n"), "fix-27b", "appr-27b-move",
                                       "write_through_move_reported_failure")
            return
        for label, dirfd in (("dir-fd path", True), ("portable path", False)):
            with self.subTest(path=label), patch.object(remediation_module, "_DIR_FD_WRITES", dirfd), \
                    self._dir_fsync_fails():
                self._assert_uncertain(self._fix(content=f"{label}\n"), f"fix-27-{dirfd}",
                                       f"appr-27-{int(dirfd)}-dirsync", "parent_dir_fsync_failed")
        with self._dir_fsync_fails():
            self._assert_uncertain(self._fix(content="nd\n", path="brand/new/a.txt"), "fix-27c",
                                   "appr-27c-newdir", "new_directory_fsync_failed")

    def test_28_audit_log_path_symlink_hardlink_directory_and_parent_swap_refused(self) -> None:
        outside = self.tmp / "outside-audit.jsonl"
        outside.write_text("UNTOUCHED\n", encoding="utf-8")
        fix = self._fix()
        self.audit.parent.mkdir(parents=True, exist_ok=True)

        def expect_refused(reason: str) -> None:
            gate = self._gate()
            with self.assertRaises(RemediationDenied) as ctx:
                gate.apply(fix, task_id="fix-28", assertion=self._assertion(fix, "fix-28"))
            self.assertEqual(ctx.exception.reason, reason)
            with self.assertRaises(RemediationDenied):
                gate.interrupted_writes()
            self.assertFalse((self.root / "app" / "notes.txt").exists())
            self.assertEqual(outside.read_text(encoding="utf-8"), "UNTOUCHED\n")

        self._plant_symlink(self.audit, outside)                       # symlink at the log path
        expect_refused("audit_log_not_regular_file")
        self.audit.unlink()
        os.link(outside, self.audit)                                   # hard link to another file
        expect_refused("audit_log_not_regular_file")
        self.audit.unlink()
        self.audit.mkdir()                                             # directory at the log path
        expect_refused("audit_log_not_regular_file")
        self.audit.rmdir()
        gate = self._gate()                                            # parent swapped after construction
        state = self.audit.parent
        state.rename(self.tmp / "state-real")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self._plant_symlink(state, elsewhere)
        with self.assertRaises(RemediationDenied) as ctx:
            gate.apply(fix, task_id="fix-28", assertion=self._assertion(fix, "fix-28"))
        self.assertEqual(ctx.exception.reason, "audit_log_parent_not_canonical")
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_29_audit_log_creation_fsyncs_parent_and_fails_closed(self) -> None:
        calls: list[tuple[int, int]] = []

        def record(fd: int) -> None:
            st = os.fstat(fd)
            calls.append((st.st_dev, st.st_ino))
        with patch.object(remediation_module, "_fsync_dir_fd", record):
            log = remediation_module._AuditLog(self.audit)
            log.append(kind="t.one", task_id="t", payload={})
            log.append(kind="t.two", task_id="t", payload={})
        if os.name == "nt":
            self.assertEqual(calls, [])  # documented: POSIX-only (NTFS journals the entry)
            return
        pst = os.stat(self.audit.parent)
        self.assertEqual(calls, [(pst.st_dev, pst.st_ino)])  # once, on creation only
        self.audit.unlink()

        def broken(_fd: int) -> None:
            raise OSError(5, "injected parent fsync failure")
        fix = self._fix()
        with patch.object(remediation_module, "_fsync_dir_fd", broken):
            with self.assertRaises(RemediationDenied) as ctx:
                self._gate().apply(fix, task_id="fix-29", assertion=self._assertion(fix, "fix-29"))
        self.assertEqual(ctx.exception.reason, "audit_log_parent_sync_failed")
        self.assertFalse(self.audit.exists())  # no half-created log left behind
        self.assertFalse((self.root / "app" / "notes.txt").exists())

    def test_30_concurrent_processes_cannot_fork_the_audit_chain(self) -> None:
        go = self.tmp / "go"
        code = (
            "import sys, time, pathlib\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
            "from security_intel.remediation import _AuditLog\n"
            "log = _AuditLog(pathlib.Path(sys.argv[1]))\n"
            "go = pathlib.Path(sys.argv[2])\n"
            "while not go.exists():\n    time.sleep(0.005)\n"
            "for i in range(25):\n    log.append(kind='t.concurrent', task_id=sys.argv[3], payload={'i': i})\n"
        )
        procs = [subprocess.Popen([sys.executable, "-c", code, str(self.audit), str(go), f"w{n}"])
                 for n in range(4)]
        time.sleep(0.5)
        go.write_text("go", encoding="utf-8")
        self.assertEqual([p.wait(timeout=120) for p in procs], [0, 0, 0, 0])
        records = remediation_module._AuditLog(self.audit).records()  # verifies the whole chain
        self.assertEqual(len(records), 100)
        self.assertEqual(sorted({r["task_id"] for r in records}), ["w0", "w1", "w2", "w3"])

    def test_31_injected_write_failure_leaves_target_and_directory_clean(self) -> None:
        target = self.root / "app" / "notes.txt"
        target.write_text("original\n", encoding="utf-8")
        real_write_all = remediation_module._write_all

        def failing(fd: int, data: bytes, what: str = "remediation target") -> None:
            if what == "remediation target":
                os.write(fd, data[:3])
                raise OSError(28, "injected ENOSPC")
            real_write_all(fd, data, what)
        modes = (True, False) if remediation_module._DIR_FD_WRITES else (False,)
        for dirfd in modes:
            with self.subTest(dir_fd=dirfd), patch.object(remediation_module, "_DIR_FD_WRITES", dirfd), \
                    patch.object(remediation_module, "_write_all", failing):
                fix = self._fix(content=f"never-{dirfd}\n")
                with self.assertRaises(OSError):
                    self._gate_apply_with(fix, f"fix-31-{dirfd}", f"appr-31-{int(dirfd)}-enospc")
            self.assertEqual(target.read_text(encoding="utf-8"), "original\n")
            self.assertEqual([p.name for p in target.parent.iterdir()], ["notes.txt"])  # temp removed
            self.assertEqual(self._audit_kinds()[-1], ("remediation.write_failed", "OSError"))
        self.assertEqual(self._gate().interrupted_writes(), [])

    # -- round 4: pinned audit-log directory, lost updates, post-replace errors,
    #    multi-process L4 replay through apply() ------------------------------------
    def test_32_audit_log_parent_replaced_by_ordinary_directory_or_log_replaced_is_refused(self) -> None:
        fix = self._fix()
        target = self.root / "app" / "notes.txt"
        state = self.audit.parent
        # (a) The parent directory is replaced by an ORDINARY directory of the same
        #     name (realpath is unchanged, so a canonical-path check alone misses it).
        self._gate_apply_with(self._fix(content="prime\n", path="app/prime.txt"), "fix-32p", "appr-32p-prime")
        gate = self._gate()
        state.rename(self.tmp / "state-original")
        state.mkdir()
        for call in (lambda: gate.apply(fix, task_id="fix-32a", assertion=self._assertion(fix, "fix-32a")),
                     gate.interrupted_writes, gate._audit.records):
            with self.assertRaises(RemediationDenied) as ctx:
                call()
            self.assertEqual(ctx.exception.reason, "audit_log_parent_replaced")
        self.assertEqual(list(state.iterdir()), [])  # nothing written into the impostor
        self.assertFalse(target.exists())
        state.rmdir()
        (self.tmp / "state-original").rename(state)
        # (b) The log itself deleted after first use: refused, a fresh chain never restarts.
        log = remediation_module._AuditLog(self.audit)
        self.audit.unlink()
        with self.assertRaises(RemediationDenied) as ctx:
            log.append(kind="t.after_delete", task_id="t", payload={})
        self.assertEqual(ctx.exception.reason, "audit_log_missing")
        self.assertFalse(self.audit.exists())
        # (c) The log replaced by another (valid, empty) regular file: refused.
        log = remediation_module._AuditLog(self.audit)
        log.append(kind="t.first", task_id="t", payload={})
        replacement = self.tmp / "replacement.jsonl"
        replacement.write_bytes(b"")
        os.replace(replacement, self.audit)
        with self.assertRaises(RemediationDenied) as ctx:
            log.append(kind="t.second", task_id="t", payload={})
        self.assertEqual(ctx.exception.reason, "audit_log_replaced")
        self.assertEqual(self.audit.read_bytes(), b"")

    def test_33_parent_directory_swap_during_an_append_cannot_redirect_the_log(self) -> None:
        state = self.audit.parent
        state.mkdir(parents=True, exist_ok=True)
        log = remediation_module._AuditLog(self.audit)  # pins the directory identity
        moved, events = self.tmp / "state-moved", []
        real_open = remediation_module._AuditLog._open_file

        def swap_then_open(self_log, pfd, *, create):  # type: ignore[no-untyped-def]
            if not events:  # race window: AFTER the directory is pinned, BEFORE the log open
                try:
                    state.rename(moved)
                    state.mkdir()
                    events.append("swapped")
                except PermissionError:
                    events.append("rename_blocked")
            return real_open(self_log, pfd, create=create)
        with patch.object(remediation_module._AuditLog, "_open_file", swap_then_open):
            log.append(kind="t.raced", task_id="t", payload={})
        if os.name == "nt":
            # The pinned handle (no FILE_SHARE_DELETE) makes the swap itself fail.
            self.assertEqual(events, ["rename_blocked"])
            self.assertEqual([r["kind"] for r in log.records()], ["t.raced"])
            return
        self.assertEqual(events, ["swapped"])
        # The append landed in the pinned (original, now renamed) directory via its
        # dir fd; the impostor directory at the old path got nothing.
        self.assertEqual(list(state.iterdir()), [])
        rows = (moved / self.audit.name).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 1)
        self.assertIn("t.raced", rows[0])
        with self.assertRaises(RemediationDenied) as ctx:
            log.append(kind="t.next", task_id="t", payload={})
        self.assertEqual(ctx.exception.reason, "audit_log_parent_replaced")
        self.assertEqual(list(state.iterdir()), [])

    def test_34_approval_is_bound_to_the_reviewed_original_content(self) -> None:
        target = self.root / "app" / "notes.txt"
        target.write_text("reviewed v1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self._fix(expected="not-a-digest")
        modes = (True, False) if remediation_module._DIR_FD_WRITES else (False,)
        for dirfd in modes:
            with self.subTest(dir_fd=dirfd), patch.object(remediation_module, "_DIR_FD_WRITES", dirfd):
                stale = self._fix(content=f"fix-{dirfd}\n")  # approved against "reviewed v1"
                target.write_text(f"concurrent edit {dirfd}\n", encoding="utf-8")
                with self.assertRaises(RemediationDenied) as ctx:
                    self._gate_apply_with(stale, f"fix-34a-{dirfd}", f"appr-34a-{int(dirfd)}-stale")
                self.assertEqual(ctx.exception.reason, remediation_module.TARGET_CHANGED)
                self.assertEqual(target.read_text(encoding="utf-8"), f"concurrent edit {dirfd}\n")
                self.assertEqual(self._audit_kinds()[-1], ("remediation.write_failed", remediation_module.TARGET_CHANGED))
                # A "create new file" approval (expected None) cannot overwrite an existing file.
                create_only = self._fix(content="create\n", expected=None)
                with self.assertRaises(RemediationDenied) as ctx:
                    self._gate_apply_with(create_only, f"fix-34b-{dirfd}", f"appr-34b-{int(dirfd)}-create")
                self.assertEqual(ctx.exception.reason, remediation_module.TARGET_CHANGED)
                # Re-targeting a signed approval to other original content breaks the signature.
                fresh = self._fix(content=f"ok-{dirfd}\n")
                retargeted = dataclasses.replace(fresh, expected_original_sha256="0" * 64)
                with self.assertRaises(RemediationDenied):
                    self._gate().apply(retargeted, task_id=f"fix-34c-{dirfd}",
                                       assertion=self._assertion(fresh, f"fix-34c-{dirfd}",
                                                                 approval_id=f"appr-34c-{int(dirfd)}-retarget"))
                self.assertEqual(target.read_text(encoding="utf-8"), f"concurrent edit {dirfd}\n")
                # The approval matching the current content applies.
                self._gate_apply_with(fresh, f"fix-34d-{dirfd}", f"appr-34d-{int(dirfd)}-fresh")
                self.assertEqual(target.read_text(encoding="utf-8"), f"ok-{dirfd}\n")
        self.assertEqual(self._gate().interrupted_writes(), [])

    _CHILD = "\n".join([
        "import json, sys, time",
        "from pathlib import Path",
        "sys.path.insert(0, sys.argv[1])",
        "from celia_runtime import PermissionGateway, PermissionLevel",
        "from security_intel import ProposedFix, remediation",
        "from security_intel.remediation import RemediationDenied, RemediationGate",
        "from security_intel.test_security_intel import _finding",
        "spec = json.loads(sys.argv[2])",
        "real_write_all = remediation._write_all",
        "def slow_write_all(fd, data, what='remediation target'):",
        "    if what == 'remediation target':",
        "        time.sleep(0.4)  # widen the check -> replace window deterministically",
        "    return real_write_all(fd, data, what)",
        "remediation._write_all = slow_write_all",
        "import celia_runtime.permissions as perms",
        "real_os_write = perms.os.write",
        "def slow_ledger_write(fd, data):",
        "    if bytes(data[:3]) == b'v2|':",
        "        time.sleep(0.4)  # widen the L4 ledger check -> append window too",
        "    return real_os_write(fd, data)",
        "if spec.get('slow_ledger'):",
        "    perms.os.write = slow_ledger_write",
        "gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=Path(spec['ledger']))",
        "gate = RemediationGate(Path(spec['root']), gw, audit_log_path=Path(spec['audit']),",
        "                       verification_public_key=spec['pub'])",
        "finding = _finding(scanner='code_scan', rule_id='eval_or_exec', path='app/notes.txt', line=1,",
        "                   title='eval', redacted_excerpt='')",
        "fix = ProposedFix(finding=finding, path=spec['path'], new_content=spec['content'],",
        "                  diff_summary='replace line', expected_original_sha256=spec['expected'])",
        "go = Path(spec['go'])",
        "while not go.exists():",
        "    time.sleep(0.002)",
        "try:",
        "    gate.apply(fix, task_id=spec['task'], assertion=spec['assertion'])",
        "    print('APPLIED')",
        "except RemediationDenied as exc:",
        "    print('DENIED:' + exc.reason)",
    ])

    def _race(self, specs: list[dict[str, object]], go_name: str) -> list[str]:
        go = self.tmp / go_name
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.pop("PA_APPROVAL_SIGNING_PUBKEY", None)
        base = {"ledger": str(self.ledger), "root": str(self.root), "audit": str(self.audit),
                "pub": self.pub_hex, "go": str(go)}
        procs = [subprocess.Popen([sys.executable, "-c", self._CHILD, str(REPO_ROOT), json.dumps({**base, **spec})],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                  encoding="utf-8", errors="replace")
                 for spec in specs]
        time.sleep(2.0 if os.name == "nt" else 1.0)  # every child imported and polling
        go.write_text("go", encoding="utf-8")
        outs = [p.communicate(timeout=300) for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * len(procs), msg=outs)
        return [o[0].strip() for o in outs]

    def test_35_concurrent_processes_writing_one_target_cannot_lose_an_update(self) -> None:
        target = self.root / "app" / "notes.txt"
        target.write_text("reviewed original\n", encoding="utf-8")
        self._gate_apply_with(self._fix(content="prime\n", path="app/prime.txt"), "fix-35p", "appr-35p-prime")
        specs = []
        for n in range(2):
            fix = self._fix(content=f"update from writer {n}\n")  # both reviewed the same original
            specs.append({"path": fix.path, "content": fix.new_content, "expected": fix.expected_original_sha256,
                          "task": f"fix-35-{n}",
                          "assertion": self._assertion(fix, f"fix-35-{n}", approval_id=f"appr-35-{n}-race")})
        results = self._race(specs, "go-35")
        self.assertEqual(sorted(results), ["APPLIED", "DENIED:" + remediation_module.TARGET_CHANGED], results)
        winner = results.index("APPLIED")
        self.assertEqual(target.read_text(encoding="utf-8"), f"update from writer {winner}\n")
        kinds = self._audit_kinds()[-4:]  # serialised: intent, applied, intent, write_failed
        self.assertEqual([k for k, _ in kinds], ["remediation.write_intent", "remediation.applied",
                                                 "remediation.write_intent", "remediation.write_failed"])
        self.assertEqual(kinds[-1][1], remediation_module.TARGET_CHANGED)
        self.assertEqual(self._gate().interrupted_writes(), [])
        self.assertEqual([p.name for p in target.parent.iterdir() if p.name.startswith(".")], [])

    def test_36_concurrent_processes_with_one_signed_approval_write_exactly_once(self) -> None:
        target = self.root / "app" / "notes.txt"
        self._gate_apply_with(self._fix(content="prime\n", path="app/prime.txt"), "fix-36p", "appr-36p-prime")
        fix = self._fix(content="single-use\n")
        assertion = self._assertion(fix, "fix-36", approval_id="appr-36-shared")  # same id + signature
        spec = {"path": fix.path, "content": fix.new_content, "expected": fix.expected_original_sha256,
                "task": "fix-36", "assertion": assertion, "slow_ledger": True}
        results = self._race([spec, spec, spec], "go-36")
        self.assertEqual(sorted(results), ["APPLIED", "DENIED:approval_already_consumed",
                                           "DENIED:approval_already_consumed"], results)
        self.assertEqual(target.read_text(encoding="utf-8"), "single-use\n")
        kinds = [k for k, _ in self._audit_kinds()]
        self.assertEqual(kinds.count("remediation.write_intent"), 2)  # prime + the single winner
        self.assertEqual(kinds.count("remediation.applied"), 2)
        # Restart: the ledger chain is valid and the approval stays consumed.
        gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=self.ledger)
        status = gw.replay_ledger_status()
        self.assertTrue(status["integrity_ok"], status)
        self.assertEqual(status["consumed_entries_loaded"], 2)
        with self.assertRaises(RemediationDenied) as ctx:
            self._gate().apply(fix, task_id="fix-36", assertion=assertion)
        self.assertEqual(ctx.exception.reason, "approval_already_consumed")
        self.assertEqual(self._gate().interrupted_writes(), [])

    def test_37_every_exception_after_replace_is_durability_uncertain(self) -> None:
        self._gate_apply_with(self._fix(content="prime\n", path="app/prime.txt"), "fix-37p", "appr-37p-prime")
        if os.name == "nt":
            real = remediation_module._replace_durable_windows

            def moved_then_raised(src: Path, dst: Path) -> None:
                real(src, dst)
                raise RuntimeError("injected post-move failure")
            with patch.object(remediation_module, "_replace_durable_windows", moved_then_raised):
                self._assert_uncertain(self._fix(content="nt\n"), "fix-37nt", "appr-37nt-move",
                                       "write_through_move_reported_failure:RuntimeError")
            return
        real_replace = os.replace

        def replaced_then_raised(*args, **kwargs):  # type: ignore[no-untyped-def]
            real_replace(*args, **kwargs)
            raise OSError(5, "injected EIO after rename")
        for dirfd in (True, False):
            with self.subTest(case="rename reported failure", dir_fd=dirfd), \
                    patch.object(remediation_module, "_DIR_FD_WRITES", dirfd), \
                    patch.object(remediation_module.os, "replace", replaced_then_raised):
                self._assert_uncertain(self._fix(content=f"r-{dirfd}\n"), f"fix-37a-{dirfd}",
                                       f"appr-37a-{int(dirfd)}-rename", "replace_reported_failure_after_move:OSError")
        # os.close(dfd) failing after the replace (dir-fd path).
        real_close, fired = os.close, []
        new_content = b"close-fails\n"

        def close_fails_once(fd: int) -> None:
            target = self.root / "app" / "notes.txt"
            if not fired and stat.S_ISDIR(os.fstat(fd).st_mode) and target.exists() \
                    and target.read_bytes() == new_content:
                fired.append(fd)
                real_close(fd)
                raise OSError(9, "injected close failure")
            real_close(fd)
        with self.subTest(case="close after replace"), patch.object(remediation_module, "_DIR_FD_WRITES", True), \
                patch.object(remediation_module.os, "close", close_fails_once):
            self._assert_uncertain(self._fix(content=new_content.decode()), "fix-37b", "appr-37b-close",
                                   "error_after_replace:OSError")
        self.assertEqual(len(fired), 1)
        # A non-OSError after the replace (portable path) is uncertain too, not write_failed.
        def boom(_p: Path) -> None:
            raise RuntimeError("injected non-OSError after replace")
        with self.subTest(case="non-OSError after replace"), patch.object(remediation_module, "_DIR_FD_WRITES", False), \
                patch.object(remediation_module, "_fsync_dir", boom):
            self._assert_uncertain(self._fix(content="rt\n"), "fix-37c", "appr-37c-runtime",
                                   "error_after_replace:RuntimeError")
        self.assertNotIn("remediation.write_failed", [k for k, _ in self._audit_kinds()])


class DashboardTests(unittest.TestCase):
    def test_20_dashboard_truthful_and_leak_free(self) -> None:
        tagged = _finding(path="tests/t.py", line=4, fixture_id="0123456789abcdef")
        bundle = FindingsBundle([_finding(), tagged])
        html = render_dashboard(bundle, generated_note="note")
        self.assertIn("لوحة الفحص الأمني", html)
        self.assertIn("CANDIDATE", html)
        self.assertIn("AKIAIO…(20 chars)", html)
        self.assertIn("تجهيز اختبار معروف 0123456789abcdef", html)
        self.assertIn("ليس تكاملًا مع Hermes", html)
        self.assertIn("ليس توجيهًا بين نماذج", html)
        self.assertNotIn("$0.01", html)

    def test_25_committed_snapshot_is_labelled_with_its_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="secintel-snapshot-") as tmp:
            root = Path(tmp) / "repo"
            (root / "svc").mkdir(parents=True)
            (root / "svc" / "a.py").write_text("x = 1\n", encoding="utf-8")
            out, dash = Path(tmp) / "b.json", Path(tmp) / "d.html"
            label = "tree abc1234 · 2026-12-02 · NOT the current CI result"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(["scan", "--root", str(root), "--out", str(out), "--dashboard", str(dash),
                               "--snapshot-label", label])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["scan_context"]["snapshot_label"], label)
            self.assertIn("لقطة تاريخية: " + label, dash.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
