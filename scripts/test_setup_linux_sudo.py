#!/usr/bin/env python3
"""Offline tests for scripts/setup_linux_sudo.sh.

Verifies the *logic* of the provisioner without touching the system or the
network: --help works, unknown options are rejected, --dry-run emits a valid
JSON plan plus a syntactically valid sudoers drop-in, --check reports a
structured state without requiring root, and the generated sudoers parses
under `visudo -c` when visudo is available (skipped otherwise).

Stdlib only. Run: python3 scripts/test_setup_linux_sudo.py -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "setup_linux_sudo.sh"

MARKER = "# === proposed sudoers (NOT written) ==="


def _run(args):
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        capture_output=True,
        text=True,
    )


class SetupSudoTests(unittest.TestCase):
    def test_help_exits_zero(self):
        r = _run(["--help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("setup_linux_sudo.sh", r.stdout)

    def test_unknown_option_is_rejected(self):
        r = _run(["--bogus"])
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_dry_run_emits_valid_json_and_sudoers(self):
        r = _run(["--dry-run", "--user", "agent", "--passwordless"])
        self.assertEqual(r.returncode, 0, r.stderr)
        plan_text = r.stdout.split(MARKER)[0].strip()
        plan = json.loads(plan_text)
        self.assertEqual(plan["mode"], "dry-run")
        self.assertEqual(plan["target_user"], "agent")
        self.assertEqual(plan["nopasswd"], "1")
        self.assertIn("dropin_path", plan)
        self.assertIn("ALL=(ALL:ALL) NOPASSWD: ALL", r.stdout)

    def test_dry_run_password_required_by_default(self):
        r = _run(["--dry-run", "--user", "agent"])
        self.assertEqual(r.returncode, 0, r.stderr)
        plan_text = r.stdout.split(MARKER)[0].strip()
        plan = json.loads(plan_text)
        self.assertEqual(plan["nopasswd"], "0")
        self.assertIn("ALL=(ALL:ALL) ALL", r.stdout.split(MARKER)[1])
        self.assertNotIn("NOPASSWD", r.stdout.split(MARKER)[1])

    def test_dry_run_resolves_package_manager(self):
        r = _run(["--dry-run", "--user", "agent"])
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(r.stdout.split(MARKER)[0].strip())
        self.assertIn(
            plan["package_manager"],
            {"apt", "dnf", "yum", "apk", "zypper", "unknown"},
        )

    def test_check_runs_without_root(self):
        r = _run(["--check", "--user", "agent"])
        # --check must not require root; it only reports state.
        self.assertIn("setup_linux_sudo check", r.stdout)

    def test_generated_sudoers_passes_visudo(self):
        visudo = shutil.which("visudo") or (
            "/usr/sbin/visudo" if os.path.isfile("/usr/sbin/visudo") else None
        )
        if visudo is None:
            self.skipTest("visudo not available")
        r = _run(["--dry-run", "--user", "agent", "--passwordless"])
        self.assertEqual(r.returncode, 0, r.stderr)
        sudoers = r.stdout.split(MARKER, 1)[1]
        with tempfile.NamedTemporaryFile("w", suffix=".sudoers", delete=False) as f:
            f.write(sudoers)
            path = f.name
        try:
            v = subprocess.run(
                [visudo, "-c", "-f", path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(v.returncode, 0, v.stderr + v.stdout)
        finally:
            os.unlink(path)

    def test_sudo_rs_omits_unsupported_file_logging_directives(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_visudo = Path(tmpdir) / "visudo"
            fake_visudo.write_text("#!/bin/sh\necho 'visudo-rs 0.2.8'\n", encoding="utf-8")
            fake_visudo.chmod(0o755)
            env = {**os.environ, "PATH": f"{tmpdir}:{os.environ.get('PATH', '')}"}
            r = subprocess.run(
                ["sh", str(SCRIPT), "--dry-run", "--user", "agent"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            sudoers = r.stdout.split(MARKER, 1)[1]
            self.assertIn("Defaults use_pty", sudoers)
            self.assertNotIn("logfile=", sudoers)
            self.assertNotIn("log_year", sudoers)
            self.assertNotIn("loglinelen", sudoers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
