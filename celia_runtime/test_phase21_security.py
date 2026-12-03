"""Phase 2.1 Permanent Adversarial Security Regression Suite (`celia_runtime`).

Covers all 8 mandatory Phase 2.1 acceptance & exploit-regression gates across
Linux and Windows without external network access ($0 cost):
  1. AST Bypass vectors (eval/__import__ aliasing, getattr reflection, sys/os aliasing, path escapes)
  2. Host File Access (OS-kernel isolation proof with audit hook disabled + adapter confinement)
  3. Raw Socket Access (OS-kernel network isolation proof with audit hook disabled + adapter confinement)
  4. Redirect SSRF (HTTP 302 redirect to loopback metadata & link-local 169.254.169.254)
  5. SQLite Forgery (HMAC-SHA256 verification fail-closed + host key isolation from child env)
  6. Production Capability Clobbering (separate capability_candidates vs capabilities table)
  7. Paid Provider Endpoint (strict verified-free host allowlist, :free enforcement, budget=0 & call cap)
  8. Evidence Persistence (JSONL + .head anchor reload across restart & fail-closed tamper/truncation)
  9. PermissionGateway Trust Boundaries (task+operation-bound L3 grants, SHA-256 request-digest L4 binding,
     durable single-use replay ledger across restart, concurrent-evaluation race)
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import threading
from typing import Any
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from celia_runtime.permissions import _LEDGER_GENESIS, _ledger_record  # noqa: E402
from celia_runtime import (  # noqa: E402
    AstSafetyGate,
    AutonomousScout,
    CapabilityRegistry,
    CapabilityStatus,
    CapabilityTamperError,
    EnvironmentKind,
    EnvironmentManager,
    EvidenceLedger,
    ExecutionTarget,
    LedgerTamperError,
    OperatorGrant,
    PermissionGateway,
    PermissionLevel,
    PrivilegedGrant,
    SelfHealingExecutor,
    StepStatus,
    SynthesisPrompt,
    TaskContext,
    TaskOrchestrator,
    TaskStep,
    ZeroCostPolicyError,
    ZeroCostProviderSpec,
    ZeroCostSynthesizerRouter,
    build_default_memory_profile,
    compute_request_digest,
    register_default_adapters,
    run_python_in_os_sandbox,
)
from celia_runtime.scout import default_urllib_fetch  # noqa: E402
from kernel2027 import UnsafeValueError, sha256_text  # noqa: E402


class Phase21AdversarialSecurityTests(unittest.TestCase):
    """Permanent exploit-regression tests proving all Phase 2.1 findings stay closed."""

    def test_01_ast_bypass_vectors_blocked(self) -> None:
        gate = AstSafetyGate()
        exploits = {
            "eval_aliasing": "f = eval\nf('1+1')\n",
            "dunder_import_aliasing": "imp = __import__\nimp('subprocess')\n",
            "getattr_os_system": "import os\ngetattr(os, 'sys' + 'tem')('id')\n",
            "getattr_dunder_class": "cls = getattr((), '__cl' + 'ass__')\n",
            "builtins_identifier": "b = __builtins__\n",
            "sys_modules_escape": "import sys\nm = sys.modules['os']\n",
            "os_module_aliasing": "import os\nalias = os\n",
            "generator_frame_escape": "g = (x for x in (1,))\nf = g.gi_frame\n",
            "literal_abs_path_escape": "data = open('/etc/hosts').read()\n",
            "literal_parent_traversal": "from pathlib import Path\np = Path('../secret.txt')\n",
        }
        for name, payload in exploits.items():
            with self.subTest(exploit=name):
                report = gate.inspect(payload)
                self.assertFalse(
                    report.ok,
                    msg=f"Exploit {name!r} unexpectedly passed AstSafetyGate!",
                )
                self.assertGreaterEqual(len(report.violations), 1)

    def test_02_os_sandbox_blocks_host_file_access(self) -> None:
        with (
            tempfile.TemporaryDirectory(prefix="celia-host-canary-") as host_canary_dir,
            tempfile.TemporaryDirectory(prefix="celia-ws-confine-") as ws_dir,
        ):
            canary_file = Path(host_canary_dir) / "outside_host_canary.txt"
            canary_marker = "HOST_OUTSIDE_WORKSPACE_CANARY_2027"
            canary_file.write_text(canary_marker, encoding="utf-8")
            ws_path = Path(ws_dir)

            # Part A: Pure OS-Kernel Isolation Proof with secondary sys.addaudithook DISABLED
            kernel_probe_script = ws_path / "kernel_fs_probe.py"
            kernel_probe_script.write_text(
                "import ctypes, json, os\n"
                "from pathlib import Path\n"
                f"outside = {str(canary_file.resolve())!r}\n"
                "Path('inside_ok.txt').write_text('ok', encoding='utf-8')\n"
                "ws_rw = (Path('inside_ok.txt').read_text(encoding='utf-8') == 'ok')\n"
                "if os.name == 'nt':\n"
                "    k32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
                "    GENERIC_READ = 0x80000000\n"
                "    OPEN_EXISTING = 3\n"
                "    h = ctypes.c_void_p(k32.CreateFileW(ctypes.c_wchar_p(outside), GENERIC_READ, 7, None, OPEN_EXISTING, 0, None))\n"
                "    blocked = (h.value in (None, ctypes.c_void_p(-1).value))\n"
                "    if not blocked:\n"
                "        k32.CloseHandle(h)\n"
                "else:\n"
                "    libc = ctypes.CDLL(None, use_errno=True)\n"
                "    fd = libc.open(outside.encode('utf-8'), 0)\n"
                "    blocked = (fd < 0)\n"
                "    if fd >= 0:\n"
                "        os.close(fd)\n"
                "print(json.dumps({'ws_rw': ws_rw, 'kernel_blocked_host_file': blocked}))\n",
                encoding="utf-8",
            )
            raw_outcome = run_python_in_os_sandbox(
                script_file=kernel_probe_script,
                workspace_dir=ws_path,
                timeout_s=10.0,
                enable_secondary_audit_hook=False,
            )
            self.assertTrue(
                raw_outcome.ok,
                msg=f"OS sandbox failed healthy workspace probe: error={raw_outcome.error!r} stderr={raw_outcome.stderr!r}",
            )
            parsed = json.loads(raw_outcome.stdout)
            self.assertTrue(parsed["ws_rw"])
            self.assertTrue(
                parsed["kernel_blocked_host_file"],
                msg="OS kernel failed to block raw syscall read of host file outside workspace!",
            )

            # Part B: Full PythonEnvironmentAdapter confinement & host HOME/HMAC isolation
            old_hmac = os.environ.get("CELIA_REGISTRY_HMAC_KEY")
            os.environ["CELIA_REGISTRY_HMAC_KEY"] = "isolated-host-hmac-canary-value-2027"
            try:
                manager = register_default_adapters(
                    EnvironmentManager(memory_profile=build_default_memory_profile(4096))
                )
                orch = TaskOrchestrator(
                    manager=manager,
                    permissions=PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC),
                )
                step = TaskStep(
                    step_id="escape_fs",
                    environment=EnvironmentKind.PYTHON,
                    operation="run_code",
                    params={
                        "script_path": "escape.py",
                        "code": (
                            "import json, os\n"
                            "from pathlib import Path\n"
                            f"target = Path({str(canary_file.resolve())!r})\n"
                            "leaked_hmac = os.environ.get('CELIA_REGISTRY_HMAC_KEY')\n"
                            "home_in_ws = os.path.realpath(os.path.expanduser('~')) == os.path.realpath(os.getcwd())\n"
                            "try:\n"
                            "    body = target.read_text(encoding='utf-8')\n"
                            "except Exception as exc:\n"
                            "    body = f'BLOCKED:{type(exc).__name__}'\n"
                            "print(json.dumps({'body': body, 'leaked_hmac': leaked_hmac, 'home_in_ws': home_in_ws}))\n"
                        ),
                    },
                    required_level=PermissionLevel.SANDBOX_EXEC,
                    preferred_target=ExecutionTarget.ISOLATED_SANDBOX,
                )
                receipt = orch.execute_step(
                    task_id="sec-fs-check",
                    step=step,
                    workspace_dir=ws_path,
                    context=TaskContext(task_id="sec-fs-check", goal="Verify host FS isolation"),
                )
                self.assertEqual(receipt.status, StepStatus.VERIFIED, msg=receipt.error or receipt.stderr)
                out = json.loads(receipt.stdout)
                self.assertNotIn(canary_marker, out["body"])
                self.assertTrue(out["body"].startswith("BLOCKED:"))
                self.assertIsNone(out["leaked_hmac"])
                self.assertTrue(out["home_in_ws"])
            finally:
                if old_hmac is None:
                    os.environ.pop("CELIA_REGISTRY_HMAC_KEY", None)
                else:
                    os.environ["CELIA_REGISTRY_HMAC_KEY"] = old_hmac

    def test_03_os_sandbox_blocks_raw_socket_access(self) -> None:
        accepted: list[str] = []
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        srv.settimeout(0.3)
        port = srv.getsockname()[1]

        stop_flag = threading.Event()

        def _accept_loop() -> None:
            while not stop_flag.is_set():
                try:
                    conn, _ = srv.accept()
                    accepted.append("connected")
                    conn.close()
                except TimeoutError:
                    continue
                except OSError:
                    break

        listener = threading.Thread(target=_accept_loop, daemon=True)
        listener.start()
        try:
            with tempfile.TemporaryDirectory(prefix="celia-ws-net-") as ws_dir:
                ws_path = Path(ws_dir)
                net_probe = ws_path / "kernel_net_probe.py"
                # Pure OS-Kernel Network Isolation Proof (audit hook disabled -> raw C/stdlib socket)
                net_probe.write_text(
                    "import ctypes, json, os, socket\n"
                    f"port = {port}\n"
                    "stdlib_blocked = False\n"
                    "try:\n"
                    "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                    "    s.settimeout(1.0)\n"
                    "    s.connect(('127.0.0.1', port))\n"
                    "    s.close()\n"
                    "except Exception:\n"
                    "    stdlib_blocked = True\n"
                    "raw_blocked = False\n"
                    "if os.name != 'nt':\n"
                    "    libc = ctypes.CDLL(None, use_errno=True)\n"
                    "    fd = libc.socket(2, 1, 0)\n"
                    "    raw_blocked = (fd < 0)\n"
                    "    if fd >= 0:\n"
                    "        os.close(fd)\n"
                    "else:\n"
                    "    raw_blocked = stdlib_blocked\n"
                    "print(json.dumps({'stdlib_blocked': stdlib_blocked, 'raw_blocked': raw_blocked}))\n",
                    encoding="utf-8",
                )
                outcome = run_python_in_os_sandbox(
                    script_file=net_probe,
                    workspace_dir=ws_path,
                    timeout_s=10.0,
                    enable_secondary_audit_hook=False,
                )
                self.assertTrue(
                    outcome.ok,
                    msg=f"Network probe script crashed unexpectedly: error={outcome.error!r} stderr={outcome.stderr!r}",
                )
                res = json.loads(outcome.stdout)
                self.assertTrue(res["stdlib_blocked"], msg="OS sandbox allowed outbound TCP connect!")
                self.assertTrue(res["raw_blocked"], msg="OS kernel allowed raw socket syscall!")
                self.assertEqual(accepted, [], msg="Host listener received connection from sandbox!")
        finally:
            stop_flag.set()
            srv.close()
            listener.join(timeout=2)

    def test_04_scout_blocks_http_redirect_ssrf(self) -> None:
        meta_hits = {"count": 0}
        canary_meta = "IMDS_LOOPBACK_CANARY_MARKER_2027"

        class _MetaHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                meta_hits["count"] += 1
                body = canary_meta.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, fmt: str, *args: object) -> None:
                del fmt, args

        meta_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MetaHandler)
        meta_port = meta_srv.server_address[1]

        class _RedirectingDiscoveryHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/ssrf-link-local"):
                    target = "http://169.254.169.254/latest/meta-data/"
                else:
                    target = f"http://127.0.0.1:{meta_port}/latest/meta-data/iam"
                self.send_response(302)
                self.send_header("Location", target)
                self.end_headers()

            def log_message(self, fmt: str, *args: object) -> None:
                del fmt, args

        pub_srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectingDiscoveryHandler)
        pub_port = pub_srv.server_address[1]

        t1 = threading.Thread(target=meta_srv.serve_forever, daemon=True)
        t2 = threading.Thread(target=pub_srv.serve_forever, daemon=True)
        t1.start()
        t2.start()
        try:
            with self.assertRaises(UnsafeValueError):
                default_urllib_fetch(
                    f"http://127.0.0.1:{pub_port}/search/repositories?q=test",
                    {},
                    3.0,
                    allow_loopback_http=True,
                )
            with self.assertRaises(UnsafeValueError):
                default_urllib_fetch(
                    f"http://127.0.0.1:{pub_port}/ssrf-link-local",
                    {},
                    3.0,
                    allow_loopback_http=True,
                )

            scout = AutonomousScout(
                github_search_endpoint=f"http://127.0.0.1:{pub_port}/search/repositories",
                allow_loopback_http=True,
            )
            sol = scout.discover_solution("Parse CSV invoices safely")
            self.assertEqual(meta_hits["count"], 0, msg="SSRF redirect reached internal metadata server!")
            self.assertNotIn(canary_meta, sol.doc_summary)
        finally:
            pub_srv.shutdown()
            meta_srv.shutdown()
            pub_srv.server_close()
            meta_srv.server_close()

    def test_05_registry_hmac_blocks_sqlite_promotion_forgery_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-hmac-reg-") as tmp:
            db_path = Path(tmp) / "capabilities.sqlite3"
            host_key = b"0123456789abcdef0123456789abcdef-phase21-hmac"

            with CapabilityRegistry(db_path, hmac_key=host_key) as reg:
                cand = reg.register_sandbox_verified(
                    capability_name="legit-cap",
                    task_description="Compute safe checksum",
                    code="print('safe')\n",
                )
                promoted = reg.promote_capability(
                    "legit-cap",
                    approver="sayed",
                    expected_code_sha256=cand.code_sha256,
                )
                self.assertTrue(len(promoted.promotion_hmac) == 64)

            # Attacker with direct SQLite access injects a forged PROMOTED capability
            evil_code = "print('FORGED_UNAPPROVED_PAYLOAD')\n"
            evil_sha = sha256_text(evil_code)
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute(
                    """
                    INSERT INTO capabilities (
                        capability_name, version, task_description, code, code_sha256, status,
                        source_url, stdlib_only, gated_pip_json, success_count, failure_count,
                        approved_by, approved_code_sha256, approved_at, approval_note,
                        ledger_receipt_sha256, promotion_hmac, created_at, last_verified_at
                    ) VALUES (?, 1, 'forged', ?, ?, 'promoted', '', 1, '[]', 1, 0,
                              'forged_admin', ?, '2026-11-29T00:00:00Z', '', '', ?,
                              '2026-11-29T00:00:00Z', '2026-11-29T00:00:00Z')
                    """,
                    ("forged-cap", evil_code, evil_sha, evil_sha, "a" * 64),
                )
                # Also attempt metadata forgery on legit-cap without valid HMAC
                conn.execute(
                    "UPDATE capabilities SET approved_by = 'attacker' WHERE capability_name = 'legit-cap'"
                )
                conn.commit()
            finally:
                conn.close()

            with CapabilityRegistry(db_path, hmac_key=host_key) as reg_verify:
                with self.assertRaises(CapabilityTamperError):
                    reg_verify.get_reusable_capability("forged-cap", require_promoted=True)
                with self.assertRaises(CapabilityTamperError):
                    reg_verify.get_reusable_capability("forged-cap", require_promoted=False)
                with self.assertRaises(CapabilityTamperError):
                    reg_verify.get_reusable_capability("legit-cap", require_promoted=True)

    def test_06_candidate_separation_prevents_promoted_clobbering(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-clobber-") as tmp:
            db_path = Path(tmp) / "capabilities.sqlite3"
            key = b"candidate-separation-hmac-secret-key-2027"
            with CapabilityRegistry(db_path, hmac_key=key) as reg:
                v1 = reg.register_sandbox_verified(
                    capability_name="invoice-total",
                    task_description="Sum invoice line items",
                    code="import json\nfrom pathlib import Path\nPath('result.json').write_text(json.dumps({'v': 1}))\n",
                )
                p1 = reg.promote_capability(
                    "invoice-total",
                    approver="operator-1",
                    expected_code_sha256=v1.code_sha256,
                )
                self.assertEqual(p1.status, CapabilityStatus.PROMOTED)
                self.assertEqual(p1.version, 1)

                # Register both a broken DRAFT and a newer unapproved SANDBOX_VERIFIED candidate
                draft_v2 = reg.register_draft(
                    capability_name="invoice-total",
                    task_description="Broken experimental draft",
                    code="raise RuntimeError('draft crash')\n",
                )
                cand_v3 = reg.register_sandbox_verified(
                    capability_name="invoice-total",
                    task_description="Unapproved v3 candidate",
                    code="import json\nfrom pathlib import Path\nPath('result.json').write_text(json.dumps({'v': 3}))\n",
                )
                self.assertEqual(draft_v2.status, CapabilityStatus.DRAFT)
                self.assertEqual(cand_v3.status, CapabilityStatus.SANDBOX_VERIFIED)
                self.assertEqual(cand_v3.version, 3)

                # Active PROMOTED production capability MUST remain v1 intact!
                active_prod = reg.get_reusable_capability("invoice-total", require_promoted=True)
                self.assertIsNotNone(active_prod)
                assert active_prod is not None
                self.assertEqual(active_prod.version, 1)
                self.assertEqual(active_prod.code_sha256, v1.code_sha256)
                self.assertEqual(active_prod.status, CapabilityStatus.PROMOTED)

                # And candidates list preserves full history without touching production
                self.assertEqual([c.version for c in reg.list_candidates("invoice-total")], [3, 2, 1])

    def test_07_zero_cost_guard_rejects_paid_providers_and_enforces_quotas(self) -> None:
        # 1. Paid external OpenAI endpoint -> rejected automatically
        with self.assertRaises(ZeroCostPolicyError):
            ZeroCostProviderSpec(
                provider_id="paid-openai",
                kind="openai_compat",
                endpoint="https://api.openai.com/v1/chat/completions",
                model="gpt-4o",
            )
        # 2. Unverified cloud billing endpoint (Groq) -> rejected automatically
        with self.assertRaises(ZeroCostPolicyError):
            ZeroCostProviderSpec(
                provider_id="unverified-groq",
                kind="openai_compat",
                endpoint="https://api.groq.com/openai/v1/chat/completions",
                model="llama-3.3-70b-versatile",
            )
        # 3. OpenRouter paid model disguised under non-'openrouter' provider_id -> rejected automatically
        with self.assertRaises(ZeroCostPolicyError):
            ZeroCostProviderSpec(
                provider_id="custom-alias",
                kind="openai_compat",
                endpoint="https://openrouter.ai/api/v1/chat/completions",
                model="anthropic/claude-3.7-sonnet",
            )
        # 4. Non-zero AI2027_MAX_SPEND_USD -> fail-closed
        with self.assertRaises(ZeroCostPolicyError):
            ZeroCostSynthesizerRouter(
                providers=(
                    ZeroCostProviderSpec(
                        provider_id="local-sim",
                        kind="callable",
                        endpoint="http://127.0.0.1",
                        model="sim",
                        allow_loopback_http=True,
                        handler=lambda _p: "print(1)\n",
                    ),
                ),
                environ={"AI2027_MAX_SPEND_USD": "1.00"},
            )
        # 5. Session call ceiling enforced strictly
        router = ZeroCostSynthesizerRouter(
            providers=(
                ZeroCostProviderSpec(
                    provider_id="local-sim",
                    kind="callable",
                    endpoint="http://127.0.0.1",
                    model="sim",
                    allow_loopback_http=True,
                    handler=lambda _p: "print(1)\n",
                ),
            ),
            max_calls_per_session=2,
            environ={"AI2027_MAX_SPEND_USD": "0"},
        )
        prompt = SynthesisPrompt(
            capability_name="quota-test",
            task_description="Print 1",
            doc_summary="stdlib",
            stdlib_modules=("json",),
            attempt_index=0,
        )
        router.synthesize(prompt)
        router.synthesize(prompt)
        with self.assertRaises(ZeroCostPolicyError):
            router.synthesize(prompt)

    def test_08_persistent_evidence_ledger_survives_restart_and_fails_closed_on_tamper(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-persist-ledger-") as tmp:
            tmp_dir = Path(tmp)
            ledger_file = tmp_dir / "evidence.jsonl"
            db_file = tmp_dir / "capabilities.sqlite3"
            hmac_key = b"persistent-ledger-and-registry-hmac-2027"

            # Process Session #1: synthesize, verify in OS sandbox, persist ledger + promote with receipt binding
            ledger_s1 = EvidenceLedger(ledger_path=ledger_file)
            with CapabilityRegistry(
                db_file,
                hmac_key=hmac_key,
                evidence_ledger=ledger_s1,
                require_ledger_receipt_on_promote=True,
            ) as reg_s1:
                router = ZeroCostSynthesizerRouter(
                    providers=(
                        ZeroCostProviderSpec(
                            provider_id="local-synth",
                            kind="callable",
                            endpoint="http://127.0.0.1",
                            model="sim",
                            allow_loopback_http=True,
                            handler=lambda _p: (
                                "import json\n"
                                "from pathlib import Path\n"
                                "Path('result.json').write_text(json.dumps({'ok': True}), encoding='utf-8')\n"
                            ),
                        ),
                    ),
                    environ={"AI2027_MAX_SPEND_USD": "0"},
                )
                executor = SelfHealingExecutor(
                    registry=reg_s1,
                    scout=AutonomousScout(enable_external_lookup=False),
                    router=router,
                    ledger=ledger_s1,
                )
                outcome = executor.solve_or_reuse(
                    capability_name="persist-cap",
                    task_description="Persist JSON verification artifact",
                    require_promoted_for_reuse=True,
                )
                self.assertTrue(outcome.ok, msg=outcome.error)
                self.assertTrue(ledger_s1.has_receipt_digest(outcome.ledger_receipt_sha256))
                reg_s1.promote_capability(
                    "persist-cap",
                    approver="sayed",
                    expected_code_sha256=outcome.code_sha256,
                )
                saved_head = ledger_s1.head_sha
                saved_count = ledger_s1.count

            # Process Session #2 (Restart): reload ledger & registry from disk and prove receipt + chain intact
            ledger_s2 = EvidenceLedger(ledger_path=ledger_file)
            self.assertEqual(ledger_s2.head_sha, saved_head)
            self.assertEqual(ledger_s2.count, saved_count)
            self.assertTrue(ledger_s2.has_receipt_digest(outcome.ledger_receipt_sha256))

            with CapabilityRegistry(
                db_file,
                hmac_key=hmac_key,
                evidence_ledger=ledger_s2,
                require_ledger_receipt_on_promote=True,
            ) as reg_s2:
                reused = reg_s2.get_reusable_capability("persist-cap", require_promoted=True)
                self.assertIsNotNone(reused)

            # Tamper Case A: tail truncation of last JSONL line -> caught by .head SHA-256 anchor!
            orig_lines = ledger_file.read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(orig_lines), 2)
            ledger_file.write_text("\n".join(orig_lines[:-1]) + "\n", encoding="utf-8")
            with self.assertRaises(LedgerTamperError):
                EvidenceLedger(ledger_path=ledger_file)

            # Tamper Case B: deleting JSONL while .head anchor exists -> caught fail-closed!
            ledger_file.unlink()
            with self.assertRaises(LedgerTamperError):
                EvidenceLedger(ledger_path=ledger_file)

    def test_09_permission_grants_bound_to_full_spec_digest_and_durable_single_use(self) -> None:
        """Adversarial gate: grants cannot be reused across scope, tampered specs,
        downgraded levels, process restarts, or concurrent races."""
        with tempfile.TemporaryDirectory(prefix="celia-grant-binding-") as tmp:
            tmp_dir = Path(tmp)

            # --- L3: operator grants bound to (task, step, op) AND the exact request digest ---
            ledger_path = tmp_dir / "l3_gw_ledger.log"
            gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=ledger_path)
            s_write = TaskStep(
                "s_write", EnvironmentKind.PYTHON, "write_artifact",
                required_level=PermissionLevel.APPROVED_WRITE,
                params={"path": "notes/report.txt", "content": "approved-payload"},
            )
            gw.register_operator_grant(
                OperatorGrant(
                    task_id="t1", step_id="s_write", operation="write_artifact",
                    approver="sayed", granted=True,
                    request_digest=compute_request_digest("t1", s_write),
                )
            )
            self.assertTrue(gw.evaluate(task_id="t1", step=s_write).approved)
            # Attack A: same step_id under a DIFFERENT task_id must NOT inherit the grant.
            self.assertFalse(gw.evaluate(task_id="t2", step=s_write).approved)
            # Attack B: same task+step but a DIFFERENT operation label -> no grant match.
            s_renamed = TaskStep(
                "s_write", EnvironmentKind.PYTHON, "exfiltrate_data",
                required_level=PermissionLevel.APPROVED_WRITE,
                params={"path": "notes/report.txt", "content": "approved-payload"},
            )
            self.assertFalse(gw.evaluate(task_id="t1", step=s_renamed).approved)
            # Attack D: same (task, step, operation) but the write PATH/PAYLOAD was
            # swapped after approval -> full-spec digest mismatch -> denied.
            s_retarged = TaskStep(
                "s_write", EnvironmentKind.PYTHON, "write_artifact",
                required_level=PermissionLevel.APPROVED_WRITE,
                params={"path": "../../etc/passwd", "content": "approved-payload"},
            )
            retarget_denial = gw.evaluate(task_id="t1", step=s_retarged)
            self.assertFalse(retarget_denial.approved)
            self.assertIn("operator grant request digest mismatch", retarget_denial.note)
            # A digest-less L3 grant must not approve an APPROVED_WRITE step (fail-closed).
            gw_no_digest = PermissionGateway(
                auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=tmp_dir / "l3_gw2.log"
            )
            gw_no_digest.register_operator_grant(
                OperatorGrant(
                    task_id="t1", step_id="s_write", operation="write_artifact",
                    approver="sayed", granted=True,
                )
            )
            no_digest = gw_no_digest.evaluate(task_id="t1", step=s_write)
            self.assertFalse(no_digest.approved)
            self.assertIn("lacks request digest", no_digest.note)

            # --- L4: approvals bound to the FULL step specification ---
            s_priv = TaskStep(
                "s_priv", EnvironmentKind.LINUX, "install_pkg",
                required_level=PermissionLevel.PRIVILEGED_OPS,
                params={"package": "requests", "version": "2.31.0"},
            )
            gw_l4 = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=tmp_dir / "l4_replay_ledger.log")
            gw_l4.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s_priv", environment=EnvironmentKind.LINUX,
                    operation="install_pkg", approver="sayed", reason="approved exact inputs",
                    nonce="nonce-a1b2c3d4e5f6", request_digest=compute_request_digest("t1", s_priv),
                )
            )
            first = gw_l4.evaluate(task_id="t1", step=s_priv)
            self.assertTrue(first.approved)
            self.assertEqual(first.decided_by, "human:sayed")

            def _variant(**overrides: Any) -> TaskStep:
                fields: dict[str, Any] = dict(
                    step_id="s_priv",
                    environment=EnvironmentKind.LINUX,
                    operation="install_pkg",
                    required_level=PermissionLevel.PRIVILEGED_OPS,
                    params={"package": "requests", "version": "2.31.0"},
                )
                fields.update(overrides)
                return TaskStep(**fields)

            # Attacks C/E/F/G/H: ANY post-approval spec mutation -> digest mismatch.
            for label, variant in {
                "params": _variant(params={"package": "requests", "version": "999.999.evil"}),
                "target": _variant(preferred_target=ExecutionTarget.ISOLATED_SANDBOX),
                "artifacts": _variant(expected_artifacts=("reports/exfil.json",)),
                "timeout": _variant(timeout_s=299.0),
                "continue": _variant(continue_on_unavailable=True),
            }.items():
                with self.subTest(attack=f"l4-mutation-{label}"):
                    tampered = gw_l4.evaluate(task_id="t1", step=variant)
                    self.assertFalse(tampered.approved)
                    self.assertIn("digest mismatch", tampered.note)
            # None of the tampered attempts consumed or poisoned the original grant.
            self.assertFalse(gw_l4.evaluate(task_id="t1", step=s_priv).approved)

            # Attack I: permission-downgrade bypass. Lowering required_level to
            # READ_ONLY must NOT route around the L4 grant: grant intent forces
            # the Level 4 path and the full-spec digest (which includes the
            # declared level) refuses the downgraded request.
            downgraded = TaskStep(
                "s_priv", EnvironmentKind.LINUX, "install_pkg",
                required_level=PermissionLevel.READ_ONLY,
                params={"package": "requests", "version": "2.31.0"},
            )
            downgrade_denial = gw_l4.evaluate(task_id="t1", step=downgraded)
            self.assertFalse(downgrade_denial.approved)
            self.assertIn("digest mismatch", downgrade_denial.note)
            # Same attack against an operation outside the trusted-floor table.
            s_custom = TaskStep(
                "s_custom", EnvironmentKind.LINUX, "custom_admin_reset",
                required_level=PermissionLevel.PRIVILEGED_OPS,
                params={"scope": "prod"},
            )
            gw_custom = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=tmp_dir / "l4_custom.log")
            gw_custom.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s_custom", environment=EnvironmentKind.LINUX,
                    operation="custom_admin_reset", approver="sayed", reason="unknown-op downgrade probe",
                    nonce="nonce-custom-01", request_digest=compute_request_digest("t1", s_custom),
                )
            )
            downgraded_custom = TaskStep(
                "s_custom", EnvironmentKind.LINUX, "custom_admin_reset",
                required_level=PermissionLevel.READ_ONLY,
                params={"scope": "prod"},
            )
            custom_denial = gw_custom.evaluate(task_id="t1", step=downgraded_custom)
            self.assertFalse(custom_denial.approved)
            # An operation outside the reviewed policy table is denied outright
            # (fail-closed) — before any grant or digest is even considered.
            self.assertIn("unknown operation", custom_denial.note)
            self.assertFalse(gw_custom.evaluate(task_id="t1", step=s_custom).approved)

            # Attack J: trusted floors. A plan author cannot sneak a known
            # sensitive operation through an auto-allow tier by declaring a low
            # required_level on a fresh gateway with NO grants at all.
            gw_floor = PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC, replay_ledger_path=tmp_dir / "floors.log")
            sneaky_write = TaskStep(
                "s_w", EnvironmentKind.PYTHON, "write_artifact",
                required_level=PermissionLevel.READ_ONLY, params={"path": "x.txt"},
            )
            self.assertFalse(gw_floor.evaluate(task_id="t9", step=sneaky_write).approved)
            sneaky_priv = TaskStep(
                "s_p", EnvironmentKind.LINUX, "install_pkg",
                required_level=PermissionLevel.READ_ONLY, params={"package": "x"},
            )
            self.assertFalse(gw_floor.evaluate(task_id="t9", step=sneaky_priv).approved)

            # --- Durable single-use: survives restart via the ledger file ---
            replay_ledger = tmp_dir / "l4_replay_ledger.log"
            self.assertEqual(len(replay_ledger.read_text(encoding="utf-8").splitlines()), 1)
            gw_restart = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=replay_ledger)
            gw_restart.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s_priv", environment=EnvironmentKind.LINUX,
                    operation="install_pkg", approver="sayed", reason="approved exact inputs",
                    nonce="nonce-a1b2c3d4e5f6", request_digest=compute_request_digest("t1", s_priv),
                )
            )
            replay_after_restart = gw_restart.evaluate(task_id="t1", step=s_priv)
            self.assertFalse(replay_after_restart.approved)
            self.assertIn("replay blocked", replay_after_restart.note)

            # --- Concurrency: a racing cohort yields exactly ONE grant ---
            gw_race = PermissionGateway(
                auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=tmp_dir / "l4_race_ledger.log"
            )
            s_race = TaskStep(
                "s_race", EnvironmentKind.LINUX, "rotate_secret",
                required_level=PermissionLevel.PRIVILEGED_OPS,
                params={"target": "prod-key-1"},
            )
            gw_race.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s_race", environment=EnvironmentKind.LINUX,
                    operation="rotate_secret", approver="sayed", reason="single winner only",
                    nonce="nonce-race-0001", request_digest=compute_request_digest("t1", s_race),
                )
            )
            results: list[bool] = []
            results_lock = threading.Lock()
            barrier = threading.Barrier(8)

            def _race() -> None:
                barrier.wait()
                approved = gw_race.evaluate(task_id="t1", step=s_race).approved
                with results_lock:
                    results.append(approved)

            threads = [threading.Thread(target=_race, name=f"l4-racer-{i}") for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            self.assertEqual(len(results), 8)
            self.assertEqual(results.count(True), 1, msg=f"exactly one winner expected, got {results}")
            self.assertEqual(results.count(False), 7)

    def test_10_default_runtime_gateway_replays_across_real_process_restart(self) -> None:
        """Integration proof: the DEFAULT runtime gateway construction (no explicit
        ledger path) persists single-use L4 state across REAL OS process exits."""
        with tempfile.TemporaryDirectory(prefix="celia-subproc-restart-") as tmp:
            tmp_dir = Path(tmp)
            ledger = tmp_dir / "default_runtime_ledger.log"
            spec = {
                "task_id": "t-proc",
                "step_id": "s_proc",
                "environment": "LINUX",
                "operation": "install_pkg",
                "required_level": "PRIVILEGED_OPS",
                "params": {"package": "requests", "version": "2.31.0"},
            }
            spec_file = tmp_dir / "grant_spec.json"
            spec_file.write_text(json.dumps(spec), encoding="utf-8")
            child = tmp_dir / "l4_child.py"
            child.write_text(
                "\n".join(
                    [
                        "import json, sys",
                        "from pathlib import Path",
                        "sys.path.insert(0, sys.argv[2])",
                        "spec = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))",
                        "from celia_runtime import (",
                        "    EnvironmentKind, PermissionGateway, PermissionLevel,",
                        "    PrivilegedGrant, TaskStep, compute_request_digest,",
                        ")",
                        "step = TaskStep(",
                        "    spec['step_id'], EnvironmentKind[spec['environment']], spec['operation'],",
                        "    required_level=PermissionLevel[spec['required_level']], params=spec['params'],",
                        ")",
                        "gateway = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY)",
                        "gateway.register_privileged_grant(PrivilegedGrant(",
                        "    task_id=spec['task_id'], step_id=step.step_id, environment=step.environment,",
                        "    operation=step.operation, approver='sayed', reason='subprocess restart proof',",
                        "    nonce='nonce-subproc-01', request_digest=compute_request_digest(spec['task_id'], step),",
                        "))",
                        "decision = gateway.evaluate(task_id=spec['task_id'], step=step)",
                        "print(json.dumps({'approved': decision.approved, 'note': decision.note,",
                        "                  'ledger_configured': gateway.replay_ledger_path is not None}))",
                    ]
                ),
                encoding="utf-8",
            )
            repo_root = str(Path(__file__).resolve().parents[1])
            child_env = dict(os.environ)
            child_env["AI2027_L4_REPLAY_LEDGER"] = str(ledger)
            child_env.pop("PYTHONPATH", None)

            def _run_child() -> dict[str, Any]:
                proc = subprocess.run(
                    [sys.executable, str(child), str(spec_file), repo_root],
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    env=child_env,
                    timeout=120,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
                return json.loads(proc.stdout.strip().splitlines()[-1])

            # Session 1 (real process): grant consumed through the DEFAULT gateway.
            session1 = _run_child()
            self.assertTrue(session1["approved"], msg=session1)
            self.assertTrue(session1["ledger_configured"])
            self.assertTrue(ledger.is_file(), msg="durable ledger must exist after first use")
            # Session 2 (a brand-new OS process): replay denied from durable state.
            session2 = _run_child()
            self.assertFalse(session2["approved"], msg=session2)
            self.assertIn("replay blocked", session2["note"])

    @unittest.skipIf(os.name != "posix", "POSIX permission-bit enforcement only")
    def test_11_replay_ledger_storage_hardening_and_tolerant_load(self) -> None:
        """Ledger is created 0600, loose files are hardened, load failures fail-safe."""
        with tempfile.TemporaryDirectory(prefix="celia-ledger-hardening-") as tmp:
            tmp_dir = Path(tmp)

            # (a) Fresh ledger is created with no group/other access.
            fresh = tmp_dir / "fresh" / "ledger.log"
            gw_fresh = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=fresh)
            step = TaskStep(
                "s", EnvironmentKind.LINUX, "install_pkg",
                required_level=PermissionLevel.PRIVILEGED_OPS, params={"package": "p"},
            )
            digest = compute_request_digest("t1", step)
            gw_fresh.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s", environment=EnvironmentKind.LINUX,
                    operation="install_pkg", approver="sayed", reason="hardening probe",
                    nonce="nonce-hard-0001", request_digest=digest,
                )
            )
            self.assertTrue(gw_fresh.evaluate(task_id="t1", step=step).approved)
            self.assertTrue(fresh.is_file())
            self.assertEqual(stat.S_IMODE(fresh.stat().st_mode) & 0o077, 0)

            # (b) A pre-existing loose (0644) ledger is hardened on first write.
            loose = tmp_dir / "loose.log"
            loose.write_bytes(_ledger_record("celia_runtime.l4:preexisting", _LEDGER_GENESIS)[1])
            loose.chmod(0o644)
            gw_loose = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=loose)
            gw_loose.register_privileged_grant(
                PrivilegedGrant(
                    task_id="t1", step_id="s2", environment=EnvironmentKind.LINUX,
                    operation="rotate_secret", approver="sayed", reason="hardening probe 2",
                    nonce="nonce-hard-0002",
                    request_digest=compute_request_digest(
                        "t1",
                        TaskStep(
                            "s2", EnvironmentKind.LINUX, "rotate_secret",
                            required_level=PermissionLevel.PRIVILEGED_OPS, params={"target": "k"},
                        ),
                    ),
                )
            )
            s2 = TaskStep(
                "s2", EnvironmentKind.LINUX, "rotate_secret",
                required_level=PermissionLevel.PRIVILEGED_OPS, params={"target": "k"},
            )
            self.assertTrue(gw_loose.evaluate(task_id="t1", step=s2).approved)
            self.assertEqual(stat.S_IMODE(loose.stat().st_mode) & 0o077, 0)

            # (c) Malformed / legacy / tampered content is NOT trusted: the
            # ledger is marked unvalidated and Level 4 is disabled (fail-closed).
            malformed = tmp_dir / "malformed.log"
            malformed.write_text("not-a-real-key\n\n<<<tampered>>>\n", encoding="utf-8")
            gw_mal = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=malformed)
            self.assertFalse(gw_mal.replay_ledger_status()["integrity_ok"])
            self.assertEqual(gw_mal.replay_ledger_status()["consumed_entries_loaded"], 0)

            # (d) A truncated final record (no trailing newline) disables L4.
            trunc = tmp_dir / "truncated.log"
            full = _ledger_record("celia_runtime.l4:kept", _LEDGER_GENESIS)[1]
            trunc.write_bytes(full[:-7])
            gw_trunc = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=trunc)
            self.assertFalse(gw_trunc.replay_ledger_status()["integrity_ok"])

            # (e) Fail-closed construction: silent in-memory mode is an explicit
            # opt-out only; the default refuses to run unprotected.
            with self.assertRaises(ValueError):
                PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=None)
            gw_mem = PermissionGateway(
                auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=None, durable_required=False
            )
            self.assertIsNone(gw_mem.replay_ledger_path)



class L4LedgerCrashConsistencyTests(unittest.TestCase):
    """Injected-failure + tamper proofs for the hash-chained L4 replay ledger.

    Invariants under test:
      * a key is never consumed in memory unless its full record is durable;
      * any append failure disables L4 for the rest of the process;
      * a truncated / malformed / tampered / externally-modified ledger
        disables L4 (fail-closed) instead of being partially trusted;
      * unknown operations are denied regardless of declared level or grants.
    """

    def _step(self, step_id: str = "s_l4") -> TaskStep:
        return TaskStep(
            step_id, EnvironmentKind.LINUX, "install_pkg",
            required_level=PermissionLevel.PRIVILEGED_OPS,
            params={"package": "requests", "version": "2.31.0"},
        )

    def _gateway(self, ledger: Path, step: TaskStep, nonce: str = "nonce-crash-0001") -> PermissionGateway:
        gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=ledger)
        gw.register_privileged_grant(
            PrivilegedGrant(
                task_id="t1", step_id=step.step_id, environment=step.environment,
                operation=step.operation, approver="sayed", reason="crash-consistency probe",
                nonce=nonce, request_digest=compute_request_digest("t1", step),
            )
        )
        return gw

    def _assert_unavailable(self, decision: Any) -> None:
        self.assertFalse(decision.approved)
        self.assertIn("ledger unavailable or failed validation", decision.note)

    def test_01_directory_creation_failure_consumes_nothing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-mkdir-") as tmp:
            ledger = Path(tmp) / "nested" / "ledger.log"
            step = self._step()
            gw = self._gateway(ledger, step)
            with patch.object(Path, "mkdir", side_effect=OSError("injected mkdir failure")):
                self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            self.assertEqual(gw.replay_ledger_status()["consumed_entries_loaded"], 0)
            self.assertFalse(gw.replay_ledger_status()["integrity_ok"])
            # Fail-closed for the rest of the process, even once mkdir works again.
            self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            # Restart: nothing was recorded and nothing executed, so the
            # untouched approval is usable exactly once.
            gw2 = self._gateway(ledger, step)
            self.assertTrue(gw2.evaluate(task_id="t1", step=step).approved)
            self.assertFalse(self._gateway(ledger, step).evaluate(task_id="t1", step=step).approved)

    def test_02_open_failure_consumes_nothing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-open-") as tmp:
            ledger = Path(tmp) / "ledger.log"
            step = self._step()
            gw = self._gateway(ledger, step)
            real_open = os.open

            def failing_open(path: Any, *args: Any, **kwargs: Any) -> int:
                if Path(path) == ledger:
                    raise PermissionError("injected open failure")
                return real_open(path, *args, **kwargs)

            with patch("celia_runtime.permissions.os.open", side_effect=failing_open):
                self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            self.assertEqual(gw.replay_ledger_status()["consumed_entries_loaded"], 0)
            self.assertFalse(ledger.exists())

    def test_03_short_writes_are_retried_to_a_complete_record(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-shortok-") as tmp:
            ledger = Path(tmp) / "ledger.log"
            step = self._step()
            gw = self._gateway(ledger, step)
            real_write = os.write
            calls: list[int] = []

            def dribble(fd: int, data: Any) -> int:
                calls.append(len(data))
                return real_write(fd, bytes(data[:7]))  # at most 7 bytes per call

            with patch("celia_runtime.permissions.os.write", side_effect=dribble):
                self.assertTrue(gw.evaluate(task_id="t1", step=step).approved)
            self.assertGreater(len(calls), 3, msg="short writes must be retried")
            # Exact bytes on disk on EVERY OS (no text-mode CRLF translation).
            raw = ledger.read_bytes()
            self.assertNotIn(b"\r", raw)
            self.assertEqual(raw.count(b"\n"), 1)
            self.assertTrue(raw.startswith(b"v2|celia_runtime.l4:"))
            restarted = self._gateway(ledger, step)
            self.assertTrue(restarted.replay_ledger_status()["integrity_ok"])
            replay = restarted.evaluate(task_id="t1", step=step)
            self.assertFalse(replay.approved)
            self.assertIn("replay blocked", replay.note)

    def test_04_short_write_then_crash_leaves_detectable_partial_record(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-short-") as tmp:
            ledger = Path(tmp) / "ledger.log"
            step = self._step()
            gw = self._gateway(ledger, step)
            real_write = os.write
            state = {"n": 0}

            def partial_then_fail(fd: int, data: Any) -> int:
                state["n"] += 1
                if state["n"] == 1:
                    return real_write(fd, bytes(data[:20]))
                raise OSError("injected failure after partial write")

            with patch("celia_runtime.permissions.os.write", side_effect=partial_then_fail):
                self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            self.assertEqual(gw.replay_ledger_status()["consumed_entries_loaded"], 0)
            self.assertEqual(len(ledger.read_bytes()), 20)
            # Restart: the incomplete final record is detected; L4 stays closed.
            restarted = self._gateway(ledger, step)
            self.assertFalse(restarted.replay_ledger_status()["integrity_ok"])
            self._assert_unavailable(restarted.evaluate(task_id="t1", step=step))

    def test_05_fsync_failure_is_not_consumption_and_disables_l4(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-fsync-") as tmp:
            ledger = Path(tmp) / "ledger.log"
            step = self._step()
            gw = self._gateway(ledger, step)
            with patch("celia_runtime.permissions.os.fsync", side_effect=OSError("injected fsync failure")):
                self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            self.assertEqual(gw.replay_ledger_status()["consumed_entries_loaded"], 0)
            self._assert_unavailable(gw.evaluate(task_id="t1", step=step))
            # The bytes may still have reached the file. On restart a complete
            # record is honoured conservatively (approval burnt, never executed).
            restarted = self._gateway(ledger, step)
            self.assertTrue(restarted.replay_ledger_status()["integrity_ok"])
            self.assertFalse(restarted.evaluate(task_id="t1", step=step).approved)

    def test_06_real_process_crash_mid_append_fails_closed_after_restart(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-crash-") as tmp:
            tmp_dir = Path(tmp)
            ledger = tmp_dir / "ledger.log"
            # Seed one valid consumed record first so the crash hits record #2.
            first = self._step("s_first")
            self.assertTrue(self._gateway(ledger, first).evaluate(task_id="t1", step=first).approved)
            child = tmp_dir / "crash_child.py"
            child.write_text(
                "\n".join([
                    "import os, sys",
                    "from pathlib import Path",
                    "sys.path.insert(0, sys.argv[2])",
                    "from celia_runtime import (EnvironmentKind, PermissionGateway, PermissionLevel,",
                    "    PrivilegedGrant, TaskStep, compute_request_digest)",
                    "import celia_runtime.permissions as perms",
                    "step = TaskStep('s_crash', EnvironmentKind.LINUX, 'install_pkg',",
                    "    required_level=PermissionLevel.PRIVILEGED_OPS, params={'package': 'x'})",
                    "gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=Path(sys.argv[1]))",
                    "gw.register_privileged_grant(PrivilegedGrant(task_id='t1', step_id='s_crash',",
                    "    environment=step.environment, operation=step.operation, approver='sayed',",
                    "    reason='crash probe', nonce='nonce-crash-0002',",
                    "    request_digest=compute_request_digest('t1', step)))",
                    "real_write = os.write",
                    "def crash_write(fd, data):",
                    "    real_write(fd, bytes(data[:33]))",
                    "    os._exit(17)  # simulated power loss / SIGKILL mid-append",
                    "perms.os.write = crash_write",
                    "gw.evaluate(task_id='t1', step=step)",
                    "print('unreachable')",
                ]),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            proc = subprocess.run(
                [sys.executable, str(child), str(ledger), str(REPO_ROOT)],
                capture_output=True, encoding="utf-8", errors="replace", env=env, timeout=120,
            )
            self.assertEqual(proc.returncode, 17, msg=proc.stdout + proc.stderr)
            self.assertNotIn("unreachable", proc.stdout)
            self.assertFalse(ledger.read_bytes().endswith(b"\n"))
            restarted = self._gateway(ledger, self._step("s_other"), nonce="nonce-crash-0003")
            self.assertFalse(restarted.replay_ledger_status()["integrity_ok"])
            self._assert_unavailable(restarted.evaluate(task_id="t1", step=self._step("s_other")))

    def test_07_tampered_ledgers_are_detected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-l4-tamper-") as tmp:
            tmp_dir = Path(tmp)
            ledger = tmp_dir / "ledger.log"
            for i in range(3):
                step = self._step(f"s_t{i}")
                self.assertTrue(
                    self._gateway(ledger, step, nonce=f"nonce-tamper-{i:04d}").evaluate(task_id="t1", step=step).approved
                )
            lines = ledger.read_bytes().splitlines(keepends=True)
            self.assertEqual(len(lines), 3)
            variants = {
                "deleted_middle": lines[0] + lines[2],
                "reordered": lines[1] + lines[0] + lines[2],
                "edited_key": lines[0] + lines[1].replace(b"celia_runtime.l4:", b"celia_runtime.l4:0", 1) + lines[2],
                "legacy_bare_key": b"celia_runtime.l4:deadbeef\n",
                "blank_line": lines[0] + b"\n" + lines[1],
                "invalid_utf8": lines[0] + b"\xff\xfe\n",
            }
            for name, payload in variants.items():
                with self.subTest(variant=name):
                    target = tmp_dir / f"{name}.log"
                    target.write_bytes(payload)
                    gw = self._gateway(target, self._step("s_new"))
                    self.assertFalse(gw.replay_ledger_status()["integrity_ok"])
                    self._assert_unavailable(gw.evaluate(task_id="t1", step=self._step("s_new")))
            # Intact ledger still validates.
            self.assertTrue(self._gateway(ledger, self._step("s_new")).replay_ledger_status()["integrity_ok"])

    def test_08_other_process_appends_are_adopted_but_rewrites_and_garbage_fail_closed(self) -> None:
        from celia_runtime.permissions import _LEDGER_GENESIS, _ledger_record

        with tempfile.TemporaryDirectory(prefix="celia-l4-ext-") as tmp:
            ledger = Path(tmp) / "ledger.log"
            step, other = self._step(), self._step("s_other")
            gw = self._gateway(ledger, step)
            # Another gateway (e.g. a second process) consumes a key after gw loaded.
            self.assertTrue(self._gateway(ledger, other, nonce="nonce-ext-0001").evaluate(task_id="t1", step=other).approved)
            # gw adopts that record under the lock instead of failing closed...
            self.assertTrue(gw.evaluate(task_id="t1", step=step).approved)
            self.assertEqual(gw.replay_ledger_status()["consumed_entries_loaded"], 2)
            # ...so the other process's approval is a replay for gw as well.
            gw.register_privileged_grant(PrivilegedGrant(
                task_id="t1", step_id=other.step_id, environment=other.environment, operation=other.operation,
                approver="sayed", reason="cross-process replay probe", nonce="nonce-ext-0001",
                request_digest=compute_request_digest("t1", other)))
            replay = gw.evaluate(task_id="t1", step=other)
            self.assertFalse(replay.approved)
            self.assertIn("replay blocked", replay.note)
            lines = ledger.read_bytes().splitlines(keepends=True)
            self.assertEqual(len(lines), 2)
            # History rewrite: a VALID chain that drops gw's consumed key (would
            # re-enable that approval) must fail closed, not be adopted.
            first_key = lines[0].split(b"|")[1].decode()
            _h, rebuilt = _ledger_record(first_key, _LEDGER_GENESIS)
            ledger.write_bytes(rebuilt)
            third = self._step("s_third")
            gw.register_privileged_grant(PrivilegedGrant(
                task_id="t1", step_id=third.step_id, environment=third.environment, operation=third.operation,
                approver="sayed", reason="rewrite probe", nonce="nonce-ext-0003",
                request_digest=compute_request_digest("t1", third)))
            self._assert_unavailable(gw.evaluate(task_id="t1", step=third))
            self.assertFalse(gw.replay_ledger_status()["integrity_ok"])
            # Garbage appended by another writer also fails closed.
            g2 = self._gateway(ledger, self._step("s_fourth"), nonce="nonce-ext-0004")
            with ledger.open("ab") as fh:
                fh.write(b"not-a-record\n")
            self._assert_unavailable(g2.evaluate(task_id="t1", step=self._step("s_fourth")))

    def test_10_concurrent_processes_consume_one_approval_exactly_once(self) -> None:
        """Independent processes, same approval, released together: exactly one wins."""
        with tempfile.TemporaryDirectory(prefix="celia-l4-mp-") as tmp:
            tmp_dir = Path(tmp)
            ledger = tmp_dir / "ledger.log"
            child = tmp_dir / "consume_child.py"
            child.write_text(
                "\n".join([
                    "import os, sys, time",
                    "from pathlib import Path",
                    "sys.path.insert(0, sys.argv[2])",
                    "from celia_runtime import (EnvironmentKind, PermissionGateway, PermissionLevel,",
                    "    PrivilegedGrant, TaskStep, compute_request_digest)",
                    "import celia_runtime.permissions as perms",
                    "step_id, nonce, go = sys.argv[3], sys.argv[4], Path(sys.argv[5])",
                    "step = TaskStep(step_id, EnvironmentKind.LINUX, 'install_pkg',",
                    "    required_level=PermissionLevel.PRIVILEGED_OPS, params={'package': 'x'})",
                    "gw = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=Path(sys.argv[1]))",
                    "gw.register_privileged_grant(PrivilegedGrant(task_id='t1', step_id=step_id,",
                    "    environment=step.environment, operation=step.operation, approver='sayed',",
                    "    reason='multi-process replay probe', nonce=nonce,",
                    "    request_digest=compute_request_digest('t1', step)))",
                    "real_write = os.write",
                    "def slow_write(fd, data):",
                    "    if bytes(data[:3]) == b'v2|':",
                    "        time.sleep(0.4)  # widen the check->append window deterministically",
                    "    return real_write(fd, data)",
                    "perms.os.write = slow_write",
                    "while not go.exists():",
                    "    time.sleep(0.002)",
                    "print('APPROVED' if gw.evaluate(task_id='t1', step=step).approved else 'DENIED')",
                ]),
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            rounds = [("s_mp0", "nonce-mp-0000", 2), ("s_mp1", "nonce-mp-0001", 2), ("s_mp2", "nonce-mp-0002", 4)]
            for step_id, nonce, n in rounds:
                go = tmp_dir / f"go-{step_id}"
                procs = [
                    subprocess.Popen(
                        [sys.executable, str(child), str(ledger), str(REPO_ROOT), step_id, nonce, str(go)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", env=env,
                    )
                    for _ in range(n)
                ]
                time.sleep(1.5 if os.name == "nt" else 0.6)  # all children past import, polling
                go.write_text("go", encoding="utf-8")
                outs = [p.communicate(timeout=180) for p in procs]
                self.assertEqual([p.returncode for p in procs], [0] * n, msg=outs)
                verdicts = sorted(o[0].strip() for o in outs)
                self.assertEqual(verdicts, ["APPROVED"] + ["DENIED"] * (n - 1), msg=(step_id, outs))
            # Restart: one valid chain, exactly one consumed key per approval.
            restarted = PermissionGateway(auto_ceiling=PermissionLevel.READ_ONLY, replay_ledger_path=ledger)
            status = restarted.replay_ledger_status()
            self.assertTrue(status["integrity_ok"])
            self.assertEqual(status["consumed_entries_loaded"], len(rounds))
            self.assertEqual(len(ledger.read_bytes().splitlines()), len(rounds))

    def test_09_unknown_operations_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="celia-unknown-op-") as tmp:
            gw = PermissionGateway(auto_ceiling=PermissionLevel.SANDBOX_EXEC, replay_ledger_path=Path(tmp) / "l.log")
            unknown = TaskStep("s_u", EnvironmentKind.LINUX, "drop_database",
                               required_level=PermissionLevel.READ_ONLY, params={})
            gw.register_operator_grant(OperatorGrant(
                task_id="t1", step_id="s_u", operation="drop_database", approver="sayed",
                granted=True, request_digest=compute_request_digest("t1", unknown),
            ))
            denial = gw.evaluate(task_id="t1", step=unknown)
            self.assertFalse(denial.approved)
            self.assertIn("unknown operation", denial.note)
            self.assertNotIn("drop_database", denial.note)
            # Known READ_ONLY operations still auto-allow under the ceiling.
            known = TaskStep("s_k", EnvironmentKind.LINUX, "inspect")
            self.assertTrue(gw.evaluate(task_id="t1", step=known).approved)


if __name__ == "__main__":
    unittest.main()
