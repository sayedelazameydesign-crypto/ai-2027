#!/usr/bin/env python3
"""Tests for the log-scan/annotation upgrade to runtime_smoke (no servers).

Run: python3 scripts/test_runtime_smoke_upgrade.py -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import runtime_smoke as rs  # noqa: E402


class SanitizeTests(unittest.TestCase):
    def test_sanitize_escapes_percent_cr_lf(self):
        self.assertEqual(rs._sanitize_gh_message("100%"), "100%25")
        self.assertEqual(rs._sanitize_gh_message("a\r\nb"), "a%0D%0Ab")


class AnnotationTests(unittest.TestCase):
    def test_failed_checks_become_error_annotations(self):
        results = [("live-agent: ok", True, "x"), ("hud: FAILED — boom", False, "")]
        out = rs.to_github_annotations(results)
        self.assertIn("::error", out)
        self.assertIn("hud: FAILED", out)
        # Passing checks produce no annotations.
        self.assertNotIn("live-agent: ok", out)

    def test_all_passing_produces_no_annotations(self):
        out = rs.to_github_annotations([("a", True, "x"), ("b", True, "y")])
        self.assertEqual(out, "")

    def test_log_findings_become_annotations(self):
        log_analysis = {"silent_failures": [
            {"pattern": "Traceback", "line": 3, "excerpt": "Traceback (most recent call last):"}],
            "redaction_triggered": True}
        out = rs.to_github_annotations([], log_analysis)
        self.assertIn("Traceback", out)
        self.assertIn("secret leak", out)


class LogScanTests(unittest.TestCase):
    def test_analyze_logs_delegates_to_shared_helper(self):
        analysis = rs._analyze_logs("Traceback (most recent call last):\n")
        self.assertEqual(analysis["silent_failure_count"], 1)

    def test_analyze_logs_clean(self):
        analysis = rs._analyze_logs("INFO all good\n")
        self.assertEqual(analysis["silent_failure_count"], 0)
        self.assertFalse(analysis["redaction_triggered"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
