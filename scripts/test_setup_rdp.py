#!/usr/bin/env python3
"""Offline tests for scripts/setup_rdp.sh.

Verifies the *logic* of the RDP provisioner without touching the system or the
network: --help works, unknown options are rejected, --dry-run emits a valid
JSON plan (including the localhost-only default allow-list), and --check reports
a structured state without requiring root.

Stdlib only. Run: python3 scripts/test_setup_rdp.py -v
"""
from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "setup_rdp.sh"


def _run(args):
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        capture_output=True,
        text=True,
    )


class SetupRdpTests(unittest.TestCase):
    def test_help_exits_zero(self):
        r = _run(["--help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("setup_rdp.sh", r.stdout)

    def test_unknown_option_is_rejected(self):
        r = _run(["--bogus"])
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_dry_run_emits_valid_json(self):
        r = _run(["--dry-run", "--user", "agent", "--allow", "10.0.0.0/24"])
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(r.stdout.split("# RDP will")[0].strip())
        self.assertEqual(plan["mode"], "dry-run")
        self.assertEqual(plan["operator_user"], "agent")
        self.assertEqual(plan["allow_cidr"], "10.0.0.0/24")
        self.assertEqual(plan["rdp_port"], "3389")
        self.assertIn("tls_cert", plan)

    def test_dry_run_defaults_to_localhost_allow(self):
        r = _run(["--dry-run", "--user", "agent"])
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(r.stdout.split("# RDP will")[0].strip())
        self.assertEqual(plan["allow_cidr"], "127.0.0.1/32")
        self.assertEqual(plan["self_signed"], "0")

    def test_check_runs_without_root(self):
        r = _run(["--check", "--user", "agent"])
        # --check must not require root; it only reports state.
        self.assertIn("setup_rdp check", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
