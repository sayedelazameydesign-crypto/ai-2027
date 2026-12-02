"""CLI: ``python3 -m security_intel scan [--root PATH] [--out PATH] [--dashboard PATH]``.

Read-only. Writes only the requested report/dashboard files.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .dashboard import render_dashboard
from .findings import FindingStatus, FindingsBundle
from .hermes_adapter import HermesSecurityAdapter

# Known self-test canaries inside the repository's own test suites. These are
# deliberate fake patterns; verification refs point at the declaring test
# files so the rejection is independently checkable.
KNOWN_TEST_CANARIES = {
    ("google_api_key_shape", "celia_runtime/test_runtime.py"),
    ("github_pat_classic", "celia_runtime/test_runtime.py"),
    ("github_pat_finegrained", "celia_runtime/test_runtime.py"),
    ("assigned_api_key_literal", "celia_runtime/test_runtime.py"),
    ("google_api_key_shape", "celia_runtime/test_phase21_security.py"),
    ("assigned_api_key_literal", "celia_runtime/test_phase21_security.py"),
}


def _verify_known_canaries(bundle: FindingsBundle) -> int:
    """Move known in-repo test canaries from CANDIDATE to REJECTED with refs."""
    applied = 0
    for finding in bundle.findings:
        key = (finding.rule_id, finding.path)
        if key in KNOWN_TEST_CANARIES and finding.status == FindingStatus.CANDIDATE:
            bundle.apply_verification(
                finding.finding_id,
                FindingStatus.REJECTED,
                verification_ref=(
                    f"self-test canary declared in {finding.path} "
                    "(deliberate fake fixture, see the declaring test suite)"
                ),
            )
            applied += 1
    return applied


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="AI-2027 Security Intelligence P0 scanner")
    sub = parser.add_subparsers(dest="command", required=True)
    p_scan = sub.add_parser("scan", help="Run the read-only P0 scan")
    p_scan.add_argument("--root", default=".", help="Repository root to scan")
    p_scan.add_argument("--out", default=None, help="Write the findings bundle JSON here")
    p_scan.add_argument(
        "--dashboard", default=None, help="Render an Arabic-first HTML dashboard here"
    )
    args = parser.parse_args(argv)

    adapter = HermesSecurityAdapter()
    bundle = adapter.execute_scan(Path(args.root).resolve())
    rejected = _verify_known_canaries(bundle)
    payload = bundle.to_dict()
    payload["bundle_sha256"] = bundle.digest()
    payload["scan_context"] = {
        "mode": "P0 read-only heuristic scan",
        "cost_usd": 0.0,
        "network": False,
        "honesty_note": "كل النتائج مرشّحة حتى يوجد مرجع تحقق مستقل",
        "canary_rejections_applied": rejected,
    }
    print(
        json.dumps(
            {
                "total": sum(payload["count_by_status"].values()),
                "count_by_status": payload["count_by_status"],
                "bundle_sha256": payload["bundle_sha256"],
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.dashboard:
        dash_path = Path(args.dashboard)
        dash_path.parent.mkdir(parents=True, exist_ok=True)
        dash_path.write_text(
            render_dashboard(
                bundle,
                generated_note=(
                    "أُنتجت من فحص P0 المقروء فقط؛ تُحدَّث عبر سير العمل المجاني الحالي بعد المراجعة."
                ),
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
