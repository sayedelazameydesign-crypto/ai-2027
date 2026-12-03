"""CLI for the read-only P0 heuristic scan.

    python3 -m security_intel scan [--root PATH] [--out PATH] [--dashboard PATH]
    python3 -m security_intel guard-artifacts FILE [FILE ...]

``scan`` is read-only and writes only the requested report/dashboard files.
``guard-artifacts`` exits 1 if any file contains credential-shaped content
(reported by file:line and rule only, never the value).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .artifact_guard import find_secret_shapes
from .dashboard import render_dashboard
from .local_coordinator import LocalSecurityCoordinator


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
    p_scan.add_argument(
        "--snapshot-label",
        default=None,
        help=(
            "Label a committed historical snapshot (e.g. source commit, date, CI run) so it "
            "is not mistaken for the current CI result; recorded in the bundle and dashboard"
        ),
    )
    p_guard = sub.add_parser(
        "guard-artifacts", help="Fail if generated artifacts contain secret-shaped content"
    )
    p_guard.add_argument("files", nargs="+")
    args = parser.parse_args(argv)

    if args.command == "guard-artifacts":
        hits = find_secret_shapes(args.files)
        print(json.dumps({"files_checked": len(args.files), "secret_shaped_hits": hits}, indent=2))
        return 1 if hits else 0

    coordinator = LocalSecurityCoordinator()
    bundle = coordinator.execute_scan(Path(args.root).resolve())
    payload = bundle.to_dict()
    payload["bundle_sha256"] = bundle.digest()
    payload["scan_context"] = {
        "mode": "P0 read-only heuristic scan",
        "cost_usd": 0.0,
        "network": False,
        "honesty_note": (
            "كل النتائج مرشّحة استدلالية حتى يوجد سجل تحقق منظَّم (اختبار/تشغيل CI/مراجعة PR/التزام)؛ "
            "تجهيزات الاختبار المعروفة تُوسَم ببصمة سطر دقيقة ولا تُرفض تلقائيًا"
        ),
        "known_fixture_candidates": bundle.known_fixture_count(),
        "auto_rejections_applied": 0,
    }
    if args.snapshot_label:
        payload["scan_context"]["snapshot_label"] = args.snapshot_label
    print(
        json.dumps(
            {
                "total": sum(payload["count_by_status"].values()),
                "count_by_status": payload["count_by_status"],
                "known_fixture_candidates": payload["known_fixture_candidates"],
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
                    + (f" لقطة تاريخية: {args.snapshot_label}" if args.snapshot_label else "")
                ),
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
