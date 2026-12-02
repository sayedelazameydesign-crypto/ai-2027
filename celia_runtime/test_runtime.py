#!/usr/bin/env python3
"""Hermetic cross-platform tests for CELIA Multi-Environment Runtime (ADR 0008).

Runs offline on both Linux (ubuntu-latest + dev sandbox) and Windows
(windows-latest), exercising real native OS adapters on each host while proving
non-native adapters honestly report ``UNAVAILABLE`` instead of faking ``VERIFIED``.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from typing import Any
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from celia_runtime import (  # noqa: E402
    EnvironmentCapabilities,
    EnvironmentKind,
    EnvironmentManager,
    EvidenceLedger,
    ExecutionTarget,
    IndependentVerifier,
    OperatorGrant,
    PermissionGateway,
    PermissionLevel,
    PrivilegedGrant,
    REPLAY_LEDGER_ENV_VAR,
    ResourceBudgetError,
    TRUSTED_OPERATION_MIN_LEVELS,
    compute_request_digest,
    SandboxPathError,
    StepStatus,
    TaskOrchestrator,
    TaskPlan,
    TaskStep,
    build_default_memory_profile,
    register_default_adapters,
    resolve_confined_path,
    resolve_replay_ledger_path,
)
from celia_runtime.cli import main as cli_main  # noqa: E402
from kernel2027 import UnsafeValueError, sha256_file  # noqa: E402


class _FixtureHTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        html = (
            b"<!doctype html><html><head><title>AI-2027 Repo Dashboard</title></head>"
            b"<body><a href='/pulls'>PRs</a><a href='/actions'>CI</a></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        del format, args


class CeliaRuntimeTests(unittest.TestCase):
    def test_permission_tiers_fail_closed_and_l4_anti_replay(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-tiers-") as tmp:
            gateway = PermissionGateway(
                auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=Path(tmp) / "l4_ledger.log"
            )
            s_read = TaskStep("s_read", EnvironmentKind.PYTHON, "inspect", required_level=PermissionLevel.READ_ONLY)
            s_sbox = TaskStep("s_sbox", EnvironmentKind.PYTHON, "run_code", required_level=PermissionLevel.SANDBOX_EXEC)
            s_write = TaskStep(
                "s_write", EnvironmentKind.PYTHON, "write_artifact", required_level=PermissionLevel.APPROVED_WRITE
            )
            s_priv = TaskStep(
                "s_priv", EnvironmentKind.LINUX, "install_pkg", required_level=PermissionLevel.PRIVILEGED_OPS
            )

            self.assertTrue(gateway.evaluate(task_id="t1", step=s_read).approved)
            self.assertFalse(gateway.evaluate(task_id="t1", step=s_sbox).approved)
            self.assertFalse(gateway.evaluate(task_id="t1", step=s_write).approved)
            self.assertFalse(gateway.evaluate(task_id="t1", step=s_priv).approved)

            # Cannot set auto_ceiling to APPROVED_WRITE or PRIVILEGED_OPS
            with self.assertRaises(ValueError):
                PermissionGateway(auto_ceiling=PermissionLevel.APPROVED_WRITE)

            # Explicit operator grant unlocks L3 step; the write grant must be
            # bound to the exact approved request digest.
            gateway.register_operator_grant(
                OperatorGrant(
                    task_id="t1",
                    step_id="s_write",
                    operation="write_artifact",
                    approver="sayed",
                    granted=True,
                    request_digest=compute_request_digest("t1", s_write),
                )
            )
            self.assertTrue(gateway.evaluate(task_id="t1", step=s_write).approved)
            # A digest-less write grant must NOT approve an APPROVED_WRITE step.
            gateway2 = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=Path(tmp) / "l4_ledger.log")
            gateway2.register_operator_grant(
                OperatorGrant(task_id="t1", step_id="s_write", operation="write_artifact", approver="sayed", granted=True)
            )
            no_digest = gateway2.evaluate(task_id="t1", step=s_write)
            self.assertFalse(no_digest.approved)
            self.assertIn("lacks request digest", no_digest.note)

            # Explicit denial blocks even L1
            gateway.register_operator_grant(
                OperatorGrant(task_id="t1", step_id="s_read", operation="inspect", approver="sayed", granted=False)
            )
            self.assertFalse(gateway.evaluate(task_id="t1", step=s_read).approved)

            # Level 4 requires a grant bound to task+step+operation+request digest,
            # and blocks replay on second use.
            wrong_scope = PrivilegedGrant(
                task_id="t1",
                step_id="s_priv",
                environment=EnvironmentKind.WINDOWS,
                operation="install_pkg",
                approver="sayed",
                reason="wrong env",
                nonce="nonce-12345678",
                request_digest=compute_request_digest("t1", s_priv),
            )
            gateway.register_privileged_grant(wrong_scope)
            self.assertFalse(gateway.evaluate(task_id="t1", step=s_priv).approved)

            valid_l4 = PrivilegedGrant(
                task_id="t1",
                step_id="s_priv",
                environment=EnvironmentKind.LINUX,
                operation="install_pkg",
                approver="sayed",
                reason="approved maintenance window",
                nonce="nonce-87654321",
                request_digest=compute_request_digest("t1", s_priv),
            )
            gateway.register_privileged_grant(valid_l4)
            first_l4 = gateway.evaluate(task_id="t1", step=s_priv)
            self.assertTrue(first_l4.approved)
            self.assertEqual(first_l4.decided_by, "human:sayed")

            replay_l4 = gateway.evaluate(task_id="t1", step=s_priv)
            self.assertFalse(replay_l4.approved)
            self.assertIn("replay blocked", replay_l4.note)

    def test_ram_governor_4gb_profile_and_zero_cost_worker_validation(self) -> None:
        profile = build_default_memory_profile(4096)
        self.assertEqual(profile.max_heavy_concurrent, 1)
        manager = register_default_adapters(EnvironmentManager(memory_profile=profile))

        browser_caps = EnvironmentCapabilities(
            environment=EnvironmentKind.BROWSER,
            available=True,
            supported_targets=(ExecutionTarget.LOCAL_ON_DEMAND,),
            estimated_ram_mb=640,
            heavy=True,
            summary="browser",
        )
        ps_caps = EnvironmentCapabilities(
            environment=EnvironmentKind.POWERSHELL,
            available=True,
            supported_targets=(ExecutionTarget.LOCAL_ON_DEMAND,),
            estimated_ram_mb=384,
            heavy=True,
            summary="powershell",
        )

        with manager.acquire_lease(capabilities=browser_caps, target=ExecutionTarget.LOCAL_ON_DEMAND):
            with self.assertRaises(ResourceBudgetError):
                with manager.acquire_lease(capabilities=ps_caps, target=ExecutionTarget.LOCAL_ON_DEMAND):
                    pass

        # Sequential switch evicts warm lease cleanly on 4 GB host
        with manager.acquire_lease(capabilities=ps_caps, target=ExecutionTarget.LOCAL_ON_DEMAND):
            pass
        self.assertEqual(manager.eviction_count, 1)
        self.assertEqual(manager.warm_environment, EnvironmentKind.POWERSHELL)

        # Remote worker refuses plaintext non-loopback HTTP and unverified cloud spend
        remote_step = TaskStep(
            "s_remote",
            EnvironmentKind.LINUX,
            "inspect",
            preferred_target=ExecutionTarget.REMOTE_FREE_WORKER,
        )
        target, problem = manager.resolve_target(remote_step, browser_caps)
        self.assertIsNone(target)
        self.assertIn("MAX_SPEND_USD=0", problem or "")

        with self.assertRaises(UnsafeValueError):
            manager.register_free_remote_worker(EnvironmentKind.LINUX, "http://example.com/worker")

        clean = manager.register_free_remote_worker(EnvironmentKind.LINUX, "https://worker.example.com")
        self.assertEqual(clean, "https://worker.example.com")
        resolved, _ = manager.resolve_target(remote_step, browser_caps)
        self.assertEqual(resolved, ExecutionTarget.REMOTE_FREE_WORKER)

    def test_confined_path_and_independent_verifier_security(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for unsafe in (
                "../outside.txt",
                "/etc/passwd",
                "C:\\Windows\\system.ini",
                "notes.txt:Zone.Identifier",
                "CON.txt",
                "trailingdot./file.txt",
                "%2e%2e/escape.txt",
            ):
                with self.assertRaises(SandboxPathError, msg=f"Should reject {unsafe!r}"):
                    resolve_confined_path(root, unsafe)

            verifier = IndependentVerifier()
            missing = verifier.verify_artifacts(workspace_dir=root, expected_artifacts=("absent.json",))
            self.assertFalse(missing.ok)

            real_file = resolve_confined_path(root, "sub/result.txt")
            real_file.parent.mkdir(parents=True, exist_ok=True)
            real_file.write_text("verified-payload", encoding="utf-8")
            present = verifier.verify_artifacts(workspace_dir=root, expected_artifacts=("sub/result.txt",))
            self.assertTrue(present.ok)
            self.assertEqual(present.verified_artifacts["sub/result.txt"], sha256_file(real_file))

    def test_evidence_ledger_redacts_secrets_and_detects_tampering(self) -> None:
        custom_secret = "celia-fixture-" + ("9" * 18)
        synth_gh_pat = "ghp_" + ("a" * 28)
        ledger = EvidenceLedger(known_secrets=(custom_secret,))
        row = ledger.record_event(
            kind="step.executed",
            task_id="task-sec",
            payload={
                "stdout": f"github={synth_gh_pat} custom={custom_secret}",
                "api_key": "plain-looking-value-in-sensitive-field",
            },
        )
        self.assertNotIn(synth_gh_pat, row["payload_json"])
        self.assertNotIn(custom_secret, row["payload_json"])
        self.assertNotIn("plain-looking-value-in-sensitive-field", row["payload_json"])
        self.assertIn("[REDACTED]", row["payload_json"])

        ok, count, problem = ledger.check_integrity()
        self.assertTrue(ok)
        self.assertEqual(count, 1)
        self.assertIsNone(problem)

        tampered = ledger.to_rows()
        tampered[0]["payload_json"] = tampered[0]["payload_json"].replace("[REDACTED]", "LEAKED")
        with self.assertRaises(ValueError):
            EvidenceLedger(initial_rows=tampered)

    def test_cross_environment_execution_context_handoff_and_host_honesty(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), _FixtureHTTPHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        canary_secret = "AIza" + ("X" * 32)
        old_val = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = canary_secret
        try:
            with tempfile.TemporaryDirectory() as ws_tmp:
                ws = Path(ws_tmp)
                manager = register_default_adapters(
                    EnvironmentManager(memory_profile=build_default_memory_profile(4096))
                )
                s4_write_step = TaskStep(
                    step_id="s4_approved_write",
                    environment=EnvironmentKind.PYTHON,
                    operation="write_artifact",
                    required_level=PermissionLevel.APPROVED_WRITE,
                    expected_artifacts=("notes/input.txt",),
                    params={"path": "notes/input.txt", "content": "approved-seed"},
                )
                gateway = PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC)
                gateway.register_operator_grant(
                    OperatorGrant(
                        task_id="celia-e2e-01",
                        step_id="s4_approved_write",
                        operation="write_artifact",
                        approver="sayed",
                        granted=True,
                        request_digest=compute_request_digest("celia-e2e-01", s4_write_step),
                    )
                )
                orchestrator = TaskOrchestrator(
                    manager=manager,
                    permissions=gateway,
                    ledger=EvidenceLedger(known_secrets=(canary_secret,)),
                )

                if os.name == "posix":
                    native_shell_step = TaskStep(
                        step_id="s2_native_shell",
                        environment=EnvironmentKind.LINUX,
                        operation="run_command",
                        required_level=PermissionLevel.SANDBOX_EXEC,
                        params={
                            "argv": [
                                "sh",
                                "-c",
                                'test -z "${GEMINI_API_KEY:-}" && printf "posix-clean"',
                            ]
                        },
                    )
                    non_native_step = TaskStep(
                        step_id="s3_non_native_os",
                        environment=EnvironmentKind.WINDOWS,
                        operation="inspect",
                        required_level=PermissionLevel.READ_ONLY,
                        continue_on_unavailable=True,
                    )
                else:
                    native_shell_step = TaskStep(
                        step_id="s2_native_shell",
                        environment=EnvironmentKind.POWERSHELL,
                        operation="run_script",
                        required_level=PermissionLevel.SANDBOX_EXEC,
                        params={
                            "script_path": "check_env.ps1",
                            "script": (
                                "if (-not [string]::IsNullOrEmpty($env:GEMINI_API_KEY)) { exit 9 }\n"
                                "Write-Output 'pwsh-clean'\n"
                            ),
                        },
                    )
                    non_native_step = TaskStep(
                        step_id="s3_non_native_os",
                        environment=EnvironmentKind.LINUX,
                        operation="inspect",
                        required_level=PermissionLevel.READ_ONLY,
                        continue_on_unavailable=True,
                    )

                plan = TaskPlan(
                    task_id="celia-e2e-01",
                    goal="Inspect project page, verify shell isolation, and build verified Python report",
                    steps=(
                        TaskStep(
                            step_id="s1_browser",
                            environment=EnvironmentKind.BROWSER,
                            operation="inspect_url",
                            required_level=PermissionLevel.READ_ONLY,
                            params={"url": f"http://127.0.0.1:{port}", "allow_localhost": True},
                        ),
                        native_shell_step,
                        non_native_step,
                        s4_write_step,
                        TaskStep(
                            step_id="s5_python_report",
                            environment=EnvironmentKind.PYTHON,
                            operation="run_code",
                            required_level=PermissionLevel.SANDBOX_EXEC,
                            expected_artifacts=("reports/summary.json",),
                            params={
                                "script_path": "build_summary.py",
                                "code": (
                                    "import json, os\n"
                                    "from pathlib import Path\n"
                                    "assert 'GEMINI_API_KEY' not in os.environ\n"
                                    "ctx = json.loads(Path(os.environ['CELIA_CONTEXT_JSON']).read_text(encoding='utf-8'))\n"
                                    "page = ctx['step_outputs']['s1_browser']['structured']\n"
                                    "seed = Path('notes/input.txt').read_text(encoding='utf-8')\n"
                                    "Path('reports').mkdir(exist_ok=True)\n"
                                    "Path('reports/summary.json').write_text(\n"
                                    "    json.dumps({'title': page['title'], 'links': page['links'], 'seed': seed}),\n"
                                    "    encoding='utf-8',\n"
                                    ")\n"
                                ),
                            },
                        ),
                    ),
                )

                report = orchestrator.run_plan(plan, workspace_dir=ws)
                self.assertEqual(
                    report.overall_status,
                    StepStatus.VERIFIED,
                    msg=[(r.step_id, r.status.value, r.exit_code, r.error, r.stderr) for r in report.receipts],
                )
                self.assertEqual(report.completed_steps, 5)
                self.assertTrue(report.ledger_verified)

                by_id = {r.step_id: r for r in report.receipts}
                self.assertEqual(by_id["s1_browser"].status, StepStatus.VERIFIED)
                self.assertTrue(by_id["s1_browser"].structured["untrusted_page_data"])
                self.assertEqual(by_id["s2_native_shell"].status, StepStatus.VERIFIED)
                self.assertEqual(by_id["s3_non_native_os"].status, StepStatus.UNAVAILABLE)
                self.assertEqual(by_id["s4_approved_write"].status, StepStatus.VERIFIED)
                self.assertEqual(by_id["s5_python_report"].status, StepStatus.VERIFIED)

                summary_data = json.loads((ws / "reports" / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary_data["title"], "AI-2027 Repo Dashboard")
                self.assertEqual(summary_data["links"], ["/pulls", "/actions"])
                self.assertEqual(summary_data["seed"], "approved-seed")
        finally:
            if old_val is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_val
            server.shutdown()
            server.server_close()

    def test_checkpoint_save_and_resume_preserves_context_and_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / "ws"
            ckpt = base / "ckpt.json"

            plan = TaskPlan(
                task_id="celia-resume-01",
                goal="Test interruption and lossless resume",
                steps=(
                    TaskStep(
                        step_id="step_1",
                        environment=EnvironmentKind.PYTHON,
                        operation="inspect",
                        required_level=PermissionLevel.READ_ONLY,
                    ),
                    TaskStep(
                        step_id="step_2",
                        environment=EnvironmentKind.PYTHON,
                        operation="run_code",
                        required_level=PermissionLevel.SANDBOX_EXEC,
                        expected_artifacts=("resumed.json",),
                        params={
                            "script_path": "resume_check.py",
                            "code": (
                                "import json, os\n"
                                "from pathlib import Path\n"
                                "ctx = json.loads(Path(os.environ['CELIA_CONTEXT_JSON']).read_text(encoding='utf-8'))\n"
                                "assert 'step_1' in ctx['step_outputs']\n"
                                "Path('resumed.json').write_text(json.dumps({'ok': True}), encoding='utf-8')\n"
                            ),
                        },
                    ),
                ),
            )

            orch1 = TaskOrchestrator(
                manager=register_default_adapters(EnvironmentManager()),
                permissions=PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC),
            )
            part1 = orch1.run_plan(plan, workspace_dir=ws, checkpoint_path=ckpt, max_steps=1)
            self.assertEqual(part1.completed_steps, 1)
            first_sha = part1.receipts[0].receipt_sha256

            orch2 = TaskOrchestrator(
                manager=register_default_adapters(EnvironmentManager()),
                permissions=PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC),
            )
            part2 = orch2.run_plan(plan, workspace_dir=ws, checkpoint_path=ckpt)
            self.assertEqual(part2.completed_steps, 2)
            self.assertEqual(part2.overall_status, StepStatus.VERIFIED)
            self.assertEqual(part2.receipts[0].receipt_sha256, first_sha)
            self.assertTrue(part2.ledger_verified)

    def test_cli_probe_and_verify_multi_env_commands(self) -> None:
        buf_probe = io.StringIO()
        with patch("sys.stdout", buf_probe):
            rc_probe = cli_main(["probe", "--ram-mb", "4096", "--json"])
        self.assertEqual(rc_probe, 0)
        probe_json = json.loads(buf_probe.getvalue())
        self.assertEqual(probe_json["memory_profile"]["max_heavy_concurrent"], 1)
        self.assertEqual(
            set(probe_json["environments"].keys()),
            {"browser", "linux", "windows", "powershell", "python"},
        )

        buf_verify = io.StringIO()
        with patch("sys.stdout", buf_verify):
            rc_verify = cli_main(["verify-multi-env", "--json"])
        self.assertEqual(rc_verify, 0)
        verify_json = json.loads(buf_verify.getvalue())
        self.assertEqual(verify_json["overall_status"], "verified")
        self.assertTrue(verify_json["ledger_verified"])

    def test_cli_authority_view_reports_real_state(self) -> None:
        """Executive Authority 2026 view must reflect ONLY real enforcement state."""
        with tempfile.TemporaryDirectory(prefix="celia-authority-") as tmp:
            ledger = Path(tmp) / "authority_ledger.log"
            buf = io.StringIO()
            with patch("sys.stdout", buf):
                rc = cli_main(["authority", "--ledger", str(ledger), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertIn("سلطة التنفيذ 2026", payload["view"])
            # The view is explicitly a diagnostic screen, not an execution interface.
            self.assertTrue(payload["diagnostic_only"])
            gateway_view = payload["gateway"]
            self.assertEqual(gateway_view["auto_ceiling"], "READ_ONLY")
            self.assertEqual(
                gateway_view["operation_floor_summary"]["summary_by_level"],
                {"APPROVED_WRITE": 2, "PRIVILEGED_OPS": 2, "SANDBOX_EXEC": 4, "READ_ONLY": 3},
            )
            self.assertIn(
                "celia_runtime/permissions.py",
                gateway_view["operation_floor_summary"]["names_source"],
            )
            # The hand-written floors summary in cli.py must stay in sync with
            # the real TRUSTED_OPERATION_MIN_LEVELS table: the CLI prints only
            # this constant summary (never names derived from the table) so no
            # secret-shaped operation label ever reaches stdout.
            computed_floors: dict[str, int] = {}
            for floor_level in TRUSTED_OPERATION_MIN_LEVELS.values():
                computed_floors[floor_level.name] = computed_floors.get(floor_level.name, 0) + 1
            self.assertEqual(
                gateway_view["operation_floor_summary"]["summary_by_level"],
                computed_floors,
            )
            self.assertTrue(gateway_view["l4_single_use"])
            self.assertTrue(gateway_view["l4_durable_by_default"])
            self.assertTrue(gateway_view["replay_ledger"]["configured"])
            self.assertTrue(gateway_view["replay_ledger"]["same_resolution_as_runtime"])
            self.assertIn("explicit --ledger", gateway_view["replay_ledger"]["source"])
            self.assertEqual(gateway_view["replay_ledger"]["path"], str(ledger))
            self.assertEqual(gateway_view["replay_ledger"]["path_provenance"], "explicit_argument")
            self.assertFalse(gateway_view["replay_ledger"]["exists"])
            self.assertEqual(gateway_view["replay_ledger"]["consumed_entries_loaded"], 0)
            # Ladder is the real 4-tier model, fail-closed at the top.
            ladder_names = [entry["name"] for entry in payload["permission_ladder"]]
            self.assertEqual(
                ladder_names,
                ["READ_ONLY", "SANDBOX_EXEC", "APPROVED_WRITE", "PRIVILEGED_OPS"],
            )
            self.assertEqual(payload["permission_ladder"][-1]["kernel_risk"], "critical")
            # External approvals stay distinct from the in-engine gateway.
            self.assertTrue(payload["external_approvals"]["distinct_from_gateway"])

            # Human-readable mode is Arabic-first and mentions the same rules.
            buf_text = io.StringIO()
            with patch("sys.stdout", buf_text):
                rc_text = cli_main(["authority", "--ledger", str(ledger)])
            self.assertEqual(rc_text, 0)
            text = buf_text.getvalue()
            self.assertIn("سلطة التنفيذ 2026", text)
            self.assertIn("شاشة تشخيصية", text)
            self.assertIn("ربط موافقات L3", text)
            self.assertIn("ربط موافقات L4", text)
            self.assertIn("الأرضيات الموثوقة للعمليات", text)
            self.assertNotIn("TRUSTED_OPERATION_MIN_LEVELS", text)

            # Without --ledger the view inspects the SAME resolved ledger the
            # default runtime gateway uses (env-var resolution proven here).
            # The env-derived path is NOT echoed (no clear-text environment
            # values in output); provenance + existence + counts are shown.
            env_ledger = Path(tmp) / "env_resolved_ledger.log"
            buf_mem = io.StringIO()
            with patch("sys.stdout", buf_mem), patch.dict(os.environ, {"AI2027_L4_REPLAY_LEDGER": str(env_ledger)}):
                rc_mem = cli_main(["authority", "--json"])
            self.assertEqual(rc_mem, 0)
            mem_payload = json.loads(buf_mem.getvalue())
            self.assertNotIn(str(env_ledger), buf_mem.getvalue())
            mem_rl = mem_payload["gateway"]["replay_ledger"]
            self.assertTrue(mem_rl["configured"])
            self.assertEqual(mem_rl["mode"], "durable_file")
            self.assertIsNone(mem_rl["path"])
            self.assertEqual(mem_rl["path_provenance"], "environment_or_user_state")
            self.assertIn("default runtime gateway", mem_rl["source"])
            self.assertNotIn("exists", mem_rl)
            self.assertNotIn("consumed_keys_loaded", mem_rl)
            self.assertIn("detail_note", mem_rl)

            # The env-resolved gateway really points at the env-var location
            # (verified WITHOUT echoing it through the CLI view).
            with patch.dict(os.environ, {"AI2027_L4_REPLAY_LEDGER": str(env_ledger)}):
                resolved = resolve_replay_ledger_path()
            self.assertEqual(resolved, env_ledger)


if __name__ == "__main__":
    unittest.main(verbosity=2)
