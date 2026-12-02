#!/usr/bin/env python3
"""Hermetic unit & loopback HTTP tests for first_dollar_kit."""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from first_dollar_kit.engine import (
    PROSPECT_SLOTS_20,
    build_delivery_bundle,
    generate_scope_agreement,
    run_prototype_task,
    verify_delivery_manifest,
)
from first_dollar_kit.server import FirstDollarRequestHandler


class FirstDollarKitTests(unittest.TestCase):
    def test_20_outreach_slots_split_75_smb_25_dev(self) -> None:
        self.assertEqual(len(PROSPECT_SLOTS_20), 20)
        smb = [s for s in PROSPECT_SLOTS_20 if "أعمال" in s["track"]]
        devs = [s for s in PROSPECT_SLOTS_20 if "مطورون" in s["track"]]
        self.assertEqual(len(smb), 15)
        self.assertEqual(len(devs), 5)

    def test_print_shop_task_never_invents_price_and_flags_qty_mismatch(self) -> None:
        sample = "تيشيرت أسود إجمالي 100 قطعة\nM: 40\nL: 40\nطباعة 3 ألوان بلاستيزول 25x30 سم"
        res = run_prototype_task("print_shop", sample)
        self.assertIsNone(res["structured_order"]["unit_price_egp"])
        self.assertIsNone(res["structured_order"]["computed_total_egp"])
        self.assertFalse(res["ready_for_screen_exposure"])
        self.assertTrue(any("تضارب كميات" in w for w in res["quality_warnings"]))
        self.assertEqual(res["human_approval_gate"]["outcome"], "PENDING")
        self.assertIn("ليست شهادة ضمان وظيفي", res["integrity_receipt"]["integrity_disclaimer"])

    def test_dev_audit_redacts_secrets_and_flags_shell_true(self) -> None:
        fake_secret = "sk-" + "proj-" + ("A1b2C3d4" * 4)
        sample = f"OPENAI_API_KEY={fake_secret}\nsubprocess.run(cmd, shell=True)"
        res = run_prototype_task("dev_audit", sample)
        self.assertTrue(res["structured_order"]["secret_detected_and_redacted"])
        self.assertNotIn(fake_secret, res["structured_order"]["redacted_preview"])
        self.assertTrue(res["quality_warnings"])

    def test_scope_agreement_enforces_300_egp_floor_and_50_50_split(self) -> None:
        with self.assertRaises(ValueError):
            generate_scope_agreement(
                client_name="عميل",
                business_type="مطبعة",
                task_summary="مهمة",
                agreed_scenarios=["اختبار"],
                total_price_egp=200,
            )
        ag = generate_scope_agreement(
            client_name="مطبعة النور",
            business_type="سيلك سكرين",
            task_summary="تنظيم أوامر التشغيل",
            agreed_scenarios=["اختبار 3 رسائل"],
            total_price_egp=400,
        )
        self.assertEqual(ag["upfront_egp"], 200)
        self.assertEqual(ag["completion_egp"], 200)
        self.assertIn("SHA-256", ag["agreement_markdown"])

    def test_delivery_bundle_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = pathlib.Path(tmp) / "bundle"
            build_delivery_bundle(
                out_dir,
                client_name="مصنع الهدى",
                business_type="ملابس جاهزة",
                task_type="garment_factory",
                sample_input="موديل K-10 أسود 1 دستة M:6 L:6",
                total_price_egp=400,
            )
            ok_verdict = verify_delivery_manifest(out_dir)
            self.assertTrue(ok_verdict["ok"], msg=ok_verdict["errors"])
            self.assertEqual(ok_verdict["verified_files_count"], 6)

            # Verify standalone verify_bundle.py works outside the repo with PYTHONPATH=""
            isolated_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            proc_ok = subprocess.run(
                [sys.executable, "verify_bundle.py"],
                cwd=out_dir,
                env=isolated_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ok.returncode, 0, msg=proc_ok.stderr + proc_ok.stdout)
            self.assertIn("INTEGRITY_OK", proc_ok.stdout)

            # Tamper with exported CSV -> both verifiers MUST fail closed
            csv_file = out_dir / "03_PROTOTYPE_EXPORT.csv"
            csv_file.write_text(csv_file.read_text(encoding="utf-8") + "\nTAMPERED\n", encoding="utf-8")
            bad_verdict = verify_delivery_manifest(out_dir)
            self.assertFalse(bad_verdict["ok"])
            self.assertTrue(any("03_PROTOTYPE_EXPORT.csv" in e for e in bad_verdict["errors"]))

            proc_bad = subprocess.run(
                [sys.executable, "verify_bundle.py"],
                cwd=out_dir,
                env=isolated_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_bad.returncode, 0)
            self.assertIn("INTEGRITY_FAILED", proc_bad.stdout)

    def test_http_endpoints_and_preview_headers(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), FirstDollarRequestHandler)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/",
            headers={"Host": "8090-sandbox.e2b.app"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIsNone(resp.headers.get("X-Frame-Options"))
            self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))
            self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
            html = resp.read().decode("utf-8")
            self.assertIn("400 جنيه مصري", html)
            self.assertIn("<svg", html)

        # Cross-origin POST must be rejected (403)
        cross_origin_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run-prototype",
            data=json.dumps({"task_type": "print_shop", "raw_input": "تيشيرت أسود 10"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Host": f"127.0.0.1:{port}",
                "Origin": "https://untrusted.example",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(cross_origin_req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        post_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/run-prototype",
            data=json.dumps(
                {
                    "task_type": "import_trade",
                    "raw_input": "INK-1 حبر 4 كرتونة 10 قطعة/كرتونة تكلفة الشحنة: 8000",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(post_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            payload = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(payload["structured_order"]["items"][0]["unit_cost_exact"], 200.0)


if __name__ == "__main__":
    unittest.main()
