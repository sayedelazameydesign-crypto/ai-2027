#!/usr/bin/env python3
"""CLI entrypoint for launching the Arabic Manus.im + Kimi.ai AI-2027 Workspace."""
from __future__ import annotations

import argparse
import pathlib

import uvicorn

from .server import create_manus_ar_app


def main() -> int:
    parser = argparse.ArgumentParser(
        description="تشغيل الواجهة العربية المخصصة لنظام AI-2027 (بتصميم Manus.im و Kimi.ai)"
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="عنوان الاستماع (الافتراضي 127.0.0.1 للأمان المحلي، أو 0.0.0.0 للمعاينة الحية)",
    )
    parser.add_argument("--port", type=int, default=8080, help="رقم المنفذ (الافتراضي 8080)")
    parser.add_argument(
        "--studio-dir",
        default="/tmp/ai2027_studio_runtime",
        help="مجلد حفظ الجلسات والأدلة المؤقتة",
    )
    parser.add_argument(
        "--no-preview-iframe",
        action="store_true",
        help="الإبقاء على ترويسة X-Frame-Options: DENY خارج بيئة المعاينة",
    )
    args = parser.parse_args()

    app = create_manus_ar_app(
        studio_dir=pathlib.Path(args.studio_dir),
        preview_iframe=not args.no_preview_iframe,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
