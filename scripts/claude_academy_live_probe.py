#!/usr/bin/env python3
"""Stage-0 live/self-test verifier for Claude Academy MCP (stdlib only, $0).

Executes the five Stage-0 verification steps from the Executive Plan:
1. Endpoint & zero-auth preflight check (``https://academy.claude.com/mcp``).
2. MCP ``initialize`` handshake.
3. ``tools/list`` discovery of ``search_academy``, ``get_content``, ``list_content``.
4. Live read-only probe of ``search_academy``, ``get_content``, and ``list_content``.
5. Structured evidence report with HTTP status codes, SHA-256 digests, and
   canonical ``https://academy.claude.com/...`` links.

Usage::

    python3 scripts/claude_academy_live_probe.py --out /tmp/academy_probe.json
    python3 scripts/claude_academy_live_probe.py --mock-selftest
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONNECTOR_PATH = ROOT / "src" / "connectors" / "claude_academy.py"


def _load_connector() -> Any:
    spec = importlib.util.spec_from_file_location("claude_academy_probe", CONNECTOR_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load src/connectors/claude_academy.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["claude_academy_probe"] = module
    spec.loader.exec_module(module)
    return module


def _install_mock_transport(mod: Any) -> None:
    """Install a deterministic MCP JSON-RPC fixture ONLY when --mock-selftest is passed."""

    def fake_transport(url: str, rpc_body: dict[str, Any], session_id: str | None = None) -> Any:
        method = rpc_body.get("method")
        raw_digest = hashlib.sha256(json.dumps(rpc_body, sort_keys=True).encode()).hexdigest()
        if method == "initialize":
            payload: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": rpc_body["id"],
                "result": {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "claude-academy-mcp", "version": "1.0.0"},
                },
            }
            return mod.TransportResponse("ok", 200, payload, "sess-selftest-01", raw_digest)
        if method == "tools/list":
            payload = {
                "jsonrpc": "2.0",
                "id": rpc_body["id"],
                "result": {
                    "tools": [
                        {"name": "search_academy", "description": "Search courses and tutorials"},
                        {"name": "get_content", "description": "Read one item by path or URL"},
                        {"name": "list_content", "description": "Browse published catalog"},
                    ]
                },
            }
            return mod.TransportResponse("ok", 200, payload, session_id, raw_digest)
        params = rpc_body.get("params") or {}
        tool_name = params.get("name")
        if tool_name == "search_academy":
            items = [
                {
                    "title": "Introduction to Model Context Protocol",
                    "kind": "course",
                    "product": "MCP",
                    "url": "https://academy.claude.com/courses/introduction-to-model-context-protocol",
                }
            ]
        elif tool_name == "get_content":
            items = [
                {
                    "title": "Introduction to Model Context Protocol",
                    "kind": "course",
                    "summary": "Build MCP clients and servers with tools and resources.",
                    "url": "https://academy.claude.com/courses/introduction-to-model-context-protocol",
                }
            ]
        else:
            items = [
                {
                    "title": "Introduction to Agent Skills",
                    "kind": "course",
                    "product": "Claude Code",
                    "url": "https://academy.claude.com/courses/introduction-to-agent-skills",
                }
            ]
        payload = {
            "jsonrpc": "2.0",
            "id": rpc_body["id"],
            "result": {"content": [{"type": "text", "text": json.dumps(items)}]},
        }
        return mod.TransportResponse("ok", 200, payload, session_id, raw_digest)

    mod._transport = fake_transport


def run_probe(*, mock_selftest: bool = False) -> dict[str, Any]:
    """Run all Stage-0 steps and return a structured, secret-free evidence dictionary."""
    mod = _load_connector()
    mod.clear_cache()
    if mock_selftest:
        _install_mock_transport(mod)

    pre = mod.preflight()
    init_res = mod.initialize()
    sid = init_res.get("session_id") if init_res.get("ok") else None
    tools_res = mod.list_tools(session_id=sid)
    search_res = mod.search_academy("Model Context Protocol", kind="course", session_id=sid)
    content_res = mod.get_content(
        "/courses/introduction-to-model-context-protocol", session_id=sid
    )
    catalog_res = mod.list_content(kind="course", session_id=sid)

    all_ok = all(
        step.get("ok") is True
        for step in (pre, init_res, tools_res, search_res, content_res, catalog_res)
    )
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "endpoint": mod.ENDPOINT_URL,
        "mock": mock_selftest,
        "auth_required": False,
        "cost_usd": 0.0,
        "ok": all_ok,
        "steps": {
            "preflight": pre,
            "initialize": init_res,
            "tools_list": tools_res,
            "search_academy": {
                "ok": search_res.get("ok"),
                "stage": search_res.get("stage"),
                "http": search_res.get("http"),
                "count": len(search_res.get("items", [])),
                "urls": [i.get("url") for i in search_res.get("items", [])[:5]],
                "sha256": search_res.get("sha256"),
            },
            "get_content": {
                "ok": content_res.get("ok"),
                "stage": content_res.get("stage"),
                "http": content_res.get("http"),
                "url": content_res.get("url"),
                "text_chars": len(content_res.get("text", "")),
                "sha256": content_res.get("sha256"),
            },
            "list_content": {
                "ok": catalog_res.get("ok"),
                "stage": catalog_res.get("stage"),
                "http": catalog_res.get("http"),
                "count": len(catalog_res.get("items", [])),
                "sha256": catalog_res.get("sha256"),
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON evidence output path")
    parser.add_argument(
        "--mock-selftest",
        action="store_true",
        help="Run deterministic offline protocol self-test (marked mock=true in output)",
    )
    args = parser.parse_args(argv)

    report = run_probe(mock_selftest=args.mock_selftest)
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
