#!/usr/bin/env python3
"""CLI entrypoint for CELIA AI / AI-2027 First-Dollar Kit ($0 spend)."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

from .engine import build_delivery_bundle, verify_delivery_manifest
from .server import serve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m first_dollar_kit")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_serve = sub.add_parser("serve", help="Run the Arabic Offer + Live Prototype Hub")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8090)

    p_bundle = sub.add_parser("bundle-delivery", help="Create verifiable client delivery package")
    p_bundle.add_argument("--out-dir", required=True)
    p_bundle.add_argument("--client", required=True)
    p_bundle.add_argument("--business", required=True)
    p_bundle.add_argument(
        "--task-type",
        choices=("print_shop", "garment_factory", "import_trade", "dev_audit"),
        default="print_shop",
    )
    p_bundle.add_argument("--input-file", required=True)
    p_bundle.add_argument("--price-egp", type=int, default=400)

    p_verify = sub.add_parser("verify-receipt", help="Verify SHA256SUMS.json integrity receipt")
    p_verify.add_argument("--dir", required=True)

    args = parser.parse_args(argv)

    if args.subcommand == "serve":
        serve(host=args.host, port=args.port)
        return 0

    if args.subcommand == "bundle-delivery":
        sample_text = pathlib.Path(args.input_file).read_text(encoding="utf-8")
        summary = build_delivery_bundle(
            pathlib.Path(args.out_dir),
            client_name=args.client,
            business_type=args.business,
            task_type=args.task_type,
            sample_input=sample_text,
            total_price_egp=args.price_egp,
        )
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        return 0

    if args.subcommand == "verify-receipt":
        verdict = verify_delivery_manifest(pathlib.Path(args.dir))
        sys.stdout.write(json.dumps(verdict, ensure_ascii=False, indent=2) + "\n")
        return 0 if verdict["ok"] else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
