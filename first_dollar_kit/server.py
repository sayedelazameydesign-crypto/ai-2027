#!/usr/bin/env python3
"""Zero-dependency HTTP server for the First-Dollar Offer & Live Client Prototype Hub.

Designed for Arena Live Preview compatibility:
- Binds to 0.0.0.0 by default so preview proxy reaches it.
- Permits preview Host/Origin headers and iframe embedding (no X-Frame-Options block).
- Browser UI uses relative fetch('api/...') paths exclusively.
"""
from __future__ import annotations

import json
import pathlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from .engine import (
    OFFER_SPEC,
    OUTREACH_TEMPLATES,
    PROSPECT_SLOTS_20,
    generate_scope_agreement,
    run_prototype_task,
)

UI_HTML_PATH = pathlib.Path(__file__).resolve().parent / "ui.html"
MAX_BODY_BYTES = 64 * 1024


class FirstDollarRequestHandler(BaseHTTPRequestHandler):
    server_version = "AI2027FirstDollarKit/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        return

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _is_same_origin_post(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        host = (self.headers.get("Host") or "").strip()
        parsed_origin = urlparse(origin)
        return bool(host) and parsed_origin.netloc == host

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_bytes(HTTPStatus.NO_CONTENT, "text/plain; charset=utf-8", b"")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path in {"/", "/index.html"}:
            html_bytes = UI_HTML_PATH.read_bytes()
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_bytes)
            return
        if parsed.path == "/healthz":
            self._send_json(HTTPStatus.OK, {"ok": True, "service": "first_dollar_kit", "spend_usd": 0.0})
            return
        if parsed.path == "/api/meta":
            self._send_json(
                HTTPStatus.OK,
                {
                    "offer": OFFER_SPEC,
                    "templates": OUTREACH_TEMPLATES,
                    "slots_20": PROSPECT_SLOTS_20,
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "المسار غير موجود"})

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > MAX_BODY_BYTES:
            raise ValueError("حجم الطلب غير صالح أو يتجاوز 64KB.")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("يجب أن يكون جسم الطلب كائن JSON.")
        return data

    def do_POST(self) -> None:  # noqa: N802
        if not self._is_same_origin_post():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "رفض طلب خارجي العبور (Cross-Origin POST ممنوع لحماية المعاينة)."},
            )
            return
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
            if parsed.path == "/api/run-prototype":
                res = run_prototype_task(
                    str(body.get("task_type", "print_shop")),
                    str(body.get("raw_input", "")),
                )
                self._send_json(HTTPStatus.OK, res)
                return
            if parsed.path == "/api/generate-agreement":
                raw_scenarios = body.get("agreed_scenarios", [])
                scenarios = (
                    [str(x) for x in raw_scenarios]
                    if isinstance(raw_scenarios, list)
                    else [str(raw_scenarios)]
                )
                res = generate_scope_agreement(
                    client_name=str(body.get("client_name", "")),
                    business_type=str(body.get("business_type", "")),
                    task_summary=str(body.get("task_summary", "")),
                    agreed_scenarios=scenarios,
                    total_price_egp=int(body.get("total_price_egp", 400)),
                )
                self._send_json(HTTPStatus.OK, res)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "المسار غير موجود"})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})


def serve(host: str = "127.0.0.1", port: int = 8090) -> None:
    httpd = ThreadingHTTPServer((host, port), FirstDollarRequestHandler)
    print(f"FIRST_DOLLAR_KIT_LISTENING http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
