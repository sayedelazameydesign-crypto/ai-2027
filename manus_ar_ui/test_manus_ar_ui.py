#!/usr/bin/env python3
"""Integration tests for the Arabic Manus.im + Kimi.ai AI-2027 Workspace."""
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

    def test_arabic_rtl_routes_and_iframe_preview_headers(self) -> None:
        for route in ("/", "/app", "/new_chat"):
            res = self.client.get(route)
            self.assertEqual(res.status_code, 200)
            self.assertNotIn("x-frame-options", {k.lower() for k in res.headers})
            self.assertIn('lang="ar"', res.text)
            self.assertIn('dir="rtl"', res.text)
            self.assertIn('data-theme="dark"', res.text)
            self.assertIn("كيف يمكنني مساعدتك؟", res.text)
            self.assertIn("الإضافات والمهارات", res.text)
            self.assertIn("الحواسيب", res.text)
            self.assertIn("اختر مشروعاً", res.text)
            self.assertIn("حاسوب AI-2027", res.text)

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
