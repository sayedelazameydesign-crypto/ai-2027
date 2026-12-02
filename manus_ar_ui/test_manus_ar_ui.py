#!/usr/bin/env python3
"""Integration tests for the manus.im/app 1:1 replica wired to the AI-2027 backend."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
for extra in (REPO_ROOT, REPO_ROOT / "kernel-2027", REPO_ROOT / "python-2027" / "src"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from fastapi.testclient import TestClient  # noqa: E402

from manus_ar_ui.server import create_manus_ar_app  # noqa: E402


class ManusArabicWorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="test_manus_ar_")
        self.app = create_manus_ar_app(
            workspace_root=REPO_ROOT,
            studio_dir=Path(self._tmp.name),
            preview_iframe=True,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_manus_app_replica_routes_and_iframe_preview_headers(self) -> None:
        """Every manus.im/app SPA route serves the 1:1 replica shell (LTR default, AR built in)."""
        routes = (
            "/",
            "/app",
            "/new_chat",
            "/app/documents",
            "/app/plugins",
            "/app/automations",
            "/app/computers",
            "/app/creations?type=websites",
            "/app/project/print-400",
            "/app/sess_does_not_matter",
        )
        for route in routes:
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200, msg=route)
            self.assertNotIn("x-frame-options", {k.lower() for k in res.headers})
            self.assertEqual(res.headers.get("cache-control"), "no-store")
            html = res.text
            # manus.im/app default chrome: English, LTR, dark
            self.assertIn('<html lang="en" dir="ltr" class="dark" data-theme="dark">', html)
            self.assertIn("What can I do for you?", html)
            self.assertIn("Libre Baskerville", html)
            self.assertIn("Manus 2.0 Lite", html)
            self.assertIn("Free plan", html)
            self.assertIn("Plugins &amp; Skills", html)
            self.assertIn("Assign a task or type / for more", html)
            self.assertIn("Manus's Computer", html)
            # official Manus icon sprite (mark, wordmark, composer send)
            for icon in ("i-logo-manus-mark", "i-logo-manus-wordmark", "i-composer-send", "i-model-picker-chevron"):
                self.assertIn(f'id="{icon}"', html)
            # instant EN <-> AR (RTL) dictionary and theme toggle are built in
            self.assertIn("ماذا يمكنني أن أفعل لك؟", html)
            self.assertIn("كلّف بمهمة أو اكتب / للمزيد", html)
            self.assertIn("function toggleLang()", html)
            self.assertIn("function toggleTheme()", html)
            # tokens: sidebar #1f1f1f lighter than stage #1a1a1a, composer/cards #242424
            self.assertIn("--background-nav: #1f1f1f;", html)
            self.assertIn("--background-gray-main: #1a1a1a;", html)
            self.assertIn("--background-menu-white: #242424;", html)
            # real backend wiring stays in place
            for endpoint in ("/v1/print-kit/inspect", "/v1/print-kit/bundle-zip", "/v1/studio/sessions", "/stream"):
                self.assertIn(endpoint, html)

    def test_spa_catch_all_does_not_shadow_api_routes(self) -> None:
        status = self.client.get("/v1/studio/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.headers["content-type"].split(";")[0], "application/json")
        meta = self.client.get("/v1/print-kit/meta")
        self.assertEqual(meta.status_code, 200)
        self.assertEqual(meta.json()["frozen_engine_ref"], "f1cac38")

    def test_literal_print_samples_unchanged_in_ui(self) -> None:
        html = self.client.get("/app").text
        self.assertIn(
            "المقاسات: M:40, L:40, XL:20\\nإجمالي: 100\\nعدد الألوان: 3\\nنوع الحبر: رابر",
            html,
        )

    def test_classic_studio_and_core_status_preserved(self) -> None:
        classic = self.client.get("/classic-studio")
        self.assertEqual(classic.status_code, 200)
        self.assertIn("AI-2027 Agent Studio", classic.text)

        status = self.client.get("/v1/studio/status")
        self.assertEqual(status.status_code, 200)
        body = status.json()
        self.assertTrue(body["kernel_available"])
        self.assertEqual(body["cost_usd"], 0.0)

    def test_literal_unmodified_print_inspection_and_six_items(self) -> None:
        sample = "المقاسات: M:40, L:40, XL:20\nإجمالي: 100\nعدد الألوان: 3\nنوع الحبر: رابر"
        res = self.client.post(
            "/v1/print-kit/inspect",
            json={"task_type": "print_shop", "raw_input": sample},
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data["execution_proof"]["executed_in_runtime"])
        self.assertFalse(data["execution_proof"]["llm_used"])
        self.assertFalse(data["execution_proof"]["input_modified"])
        # Honest behavior: "عدد الألوان: 3" is NOT rewritten to help regexes
        self.assertIsNone(data["structured_order"]["screen_colors"])
        self.assertEqual(data["structured_order"]["sizes_total"], 100)
        self.assertEqual(len(data["inspection_6_items"]), 6)
        labels = [row["label"] for row in data["inspection_6_items"]]
        self.assertEqual(
            labels,
            [
                "استخراج المقاسات",
                "مجموع القطع",
                "الألوان",
                "نوع الحبر",
                "أبعاد الطباعة",
                "موافقة التشغيل",
            ],
        )

    def test_cross_origin_post_blocked(self) -> None:
        res = self.client.post(
            "/v1/print-kit/inspect",
            headers={"Host": "localhost:8080", "Origin": "https://evil.example"},
            json={"task_type": "print_shop", "raw_input": "M:10"},
        )
        self.assertEqual(res.status_code, 403)

    def test_delivery_bundle_zip_contains_working_standalone_verifier(self) -> None:
        res = self.client.post(
            "/v1/print-kit/bundle-zip",
            json={
                "client_name": "عميل منقح",
                "business_type": "مطبعة",
                "task_type": "print_shop",
                "sample_input": "تيشيرت أسود M:20 L:30 إجمالي: 50 2 لون بلاستيزول 25x30 سم",
                "total_price_egp": 400,
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["content-type"], "application/zip")

        with tempfile.TemporaryDirectory() as extract_dir:
            with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
                zf.extractall(extract_dir)
            proc = subprocess.run(
                [sys.executable, "verify_bundle.py"],
                cwd=extract_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("INTEGRITY_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
