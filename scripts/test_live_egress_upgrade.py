#!/usr/bin/env python3
"""Tests for the parallel/retry/log-scan upgrade to live_egress_audit.

No network: probes are injected fakes. Run: python3 scripts/test_live_egress_upgrade.py -v
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_egress_audit as lea  # noqa: E402
import network_preflight as npf  # noqa: E402
from kernel2027 import RetryPolicy  # noqa: E402

REGISTER = {"urls": [
    {"url": "https://a.example/", "what": "a", "expected": "live"},
    {"url": "https://b.example/", "what": "b", "expected": "live"},
    {"url": "https://c.example/", "what": "c", "expected": "live"},
]}

FAST_POLICY = RetryPolicy(max_attempts=3, base_delay_s=0.0, max_delay_s=0.0, jitter=0.0)


class SanitizeTests(unittest.TestCase):
    def test_sanitize_escapes_percent_first_then_cr_lf(self):
        self.assertEqual(lea._sanitize_gh_message("100% done"), "100%25 done")
        self.assertEqual(lea._sanitize_gh_message("a\r\nb"), "a%0D%0Ab")
        # % first: an existing %0A must become %250A, not stay %0A.
        self.assertEqual(lea._sanitize_gh_message("%0A"), "%250A")

    def test_annotations_escape_newlines_and_redact(self):
        result = {"results": [
            {"url": "https://x.example/\n::error hacked", "verdict": "regression",
             "expected": "live", "code": 500, "error": "boom\ninjected"},
        ]}
        out = lea.to_github_annotations(result)
        self.assertIn("::error", out)
        self.assertNotIn("\n::error hacked", out)
        self.assertIn("%0A", out)

    def test_annotations_redact_secrets(self):
        # Split literals so the secret gate (scripts/secret_scan.py) does
        # not mistake this fixture for a real credential — same pattern as
        # python-2027/tests/test_contracts_security.py.
        fake_bearer = "Bearer " + "abcdefghij" + "klmnopqrstuvwxyz012345"
        result = {"results": [
            {"url": "https://x.example/", "verdict": "regression",
             "expected": "live", "code": 500,
             "error": fake_bearer},
        ]}
        out = lea.to_github_annotations(result)
        self.assertNotIn("abcdefghij" + "klmnopqrstuvwxyz012345", out)
        self.assertIn("[REDACTED]", out)


class LogScanTests(unittest.TestCase):
    def test_analyze_logs_finds_traceback_and_critical(self):
        log = "INFO starting\nTraceback (most recent call last):\n  File x\nCRITICAL boom\nINFO ok\n"
        analysis = lea._analyze_logs(log)
        self.assertEqual(analysis["silent_failure_count"], 2)
        self.assertEqual(analysis["total_lines"], 5)
        patterns = {h["pattern"] for h in analysis["silent_failures"]}
        self.assertEqual(patterns, {"Traceback", "CRITICAL"})

    def test_analyze_logs_clean_log_has_no_hits(self):
        analysis = lea._analyze_logs("INFO ok\nINFO done\n")
        self.assertEqual(analysis["silent_failure_count"], 0)
        self.assertFalse(analysis["redaction_triggered"])

    def test_analyze_logs_detects_secret_leak_without_releaking(self):
        # Split literal: keeps the secret gate from flagging this fixture.
        fake_key = "sk-" + "abcdefghij" + "klmnopqrstuvwxyz0123456789"
        log = f"INFO token={fake_key} done\n"
        analysis = lea._analyze_logs(log)
        self.assertTrue(analysis["redaction_triggered"])
        # The report itself must never contain the secret.
        self.assertNotIn("abcdefghij" + "klmnopqrstuvwxyz0123456789", str(analysis))

    def test_analyze_logs_redacts_known_values_in_excerpts(self):
        known = "internal-" + "deploy-value-42"
        log = f"CRITICAL failed with {known}\n"
        analysis = lea._analyze_logs(log, known_values=[known])
        self.assertTrue(analysis["redaction_triggered"])
        self.assertEqual(analysis["silent_failure_count"], 1)
        self.assertNotIn(known, str(analysis))

    def test_analyze_logs_public_alias(self):
        self.assertIs(lea.analyze_logs, lea._analyze_logs)


class RetryTests(unittest.TestCase):
    def test_transient_503_is_retried_until_success(self):
        calls = []

        def flaky(url, timeout=15.0, opener=None):
            calls.append(url)
            if len(calls) < 3:
                return True, 503, 1.0, "HTTP 503"
            return True, 200, 1.0, None

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=flaky,
                           retry_policy=FAST_POLICY)
        self.assertEqual(result["counts"]["ok"], 3)
        # 2 failures + 1 success for the first URL, then 1 each for b/c
        # (flaky only fails while len(calls)<3, so b/c succeed immediately).
        self.assertEqual(len(calls), 5)

    def test_404_is_never_retried(self):
        calls = []

        def not_found(url, timeout=15.0, opener=None):
            calls.append(url)
            return True, 404, 1.0, "HTTP 404"

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=not_found,
                           retry_policy=FAST_POLICY)
        self.assertEqual(result["counts"]["regression"], 3)
        self.assertEqual(len(calls), 3)  # one probe per URL, no retries

    def test_no_retry_flag_disables_retries(self):
        calls = []

        def flaky(url, timeout=15.0, opener=None):
            calls.append(url)
            return True, 503, 1.0, "HTTP 503"

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=flaky,
                           retry_policy=FAST_POLICY, use_retry=False)
        self.assertEqual(result["counts"]["regression"], 3)
        self.assertEqual(len(calls), 3)


class ParallelTests(unittest.TestCase):
    def test_parallel_preserves_register_order(self):
        def slow_first(url, timeout=15.0, opener=None):
            if url == "https://a.example/":
                time.sleep(0.15)
            return True, 200, 1.0, None

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=slow_first,
                           retry_policy=FAST_POLICY, max_workers=3)
        urls = [r["url"] for r in result["results"]]
        self.assertEqual(urls, ["https://a.example/", "https://b.example/",
                                "https://c.example/"])

    def test_per_target_timeout_reports_blocked_not_regression(self):
        def hangs(url, timeout=15.0, opener=None):
            time.sleep(2.0)
            return True, 200, 1.0, None

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=hangs,
                           retry_policy=FAST_POLICY, max_workers=3,
                           per_target_timeout_sec=0.2)
        self.assertEqual(result["counts"]["blocked"], 3)
        self.assertEqual(result["counts"]["regression"], 0)
        self.assertIn("per-target timeout", result["results"][0]["error"])

    def test_sequential_mode_still_works(self):
        def ok(url, timeout=15.0, opener=None):
            return True, 200, 1.0, None

        result = lea.audit(REGISTER, npf.Report(npf.OPEN, ()), probe_fn=ok,
                           retry_policy=FAST_POLICY, parallel=False)
        self.assertEqual(result["counts"]["ok"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
