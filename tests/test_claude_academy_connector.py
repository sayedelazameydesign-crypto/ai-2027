#!/usr/bin/env python3
"""Hermetic stdlib tests for Claude Academy MCP config, skill, probe & connector."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONNECTOR_PATH = ROOT / "src" / "connectors" / "claude_academy.py"
PROBE_PATH = ROOT / "scripts" / "claude_academy_live_probe.py"
MCP_JSON_PATH = ROOT / ".mcp.json"
SKILL_MD_PATH = ROOT / ".claude" / "skills" / "claude-academy" / "SKILL.md"
SUBSTRATE_MANIFEST_PATH = (
    ROOT / "agent-substrate" / "manifests" / "celia-academy-researcher.yaml"
)


def _load_connector() -> Any:
    spec = importlib.util.spec_from_file_location("claude_academy_test", CONNECTOR_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["claude_academy_test"] = mod
    spec.loader.exec_module(mod)
    return mod


ca = _load_connector()


class FakeMcpTransport:
    """Swappable hermetic MCP JSON-RPC transport — zero network traffic."""

    def __init__(self, *, mode: str = "ok") -> None:
        self.calls: list[dict[str, Any]] = []
        self.mode = mode

    def __call__(
        self, url: str, rpc_body: dict[str, Any], session_id: str | None = None
    ) -> Any:
        self.calls.append({"url": url, "body": rpc_body, "session_id": session_id})
        if self.mode == "network_error":
            return ca.TransportResponse("network_error")
        if self.mode == "redirect":
            return ca.TransportResponse("redirect_blocked", 302)
        if self.mode == "mcp_error":
            return ca.TransportResponse(
                "ok", 200, {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601}}, session_id
            )

        digest = hashlib.sha256(json.dumps(rpc_body, sort_keys=True).encode()).hexdigest()
        method = rpc_body["method"]
        if method == "initialize":
            return ca.TransportResponse(
                "ok",
                200,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_body["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "claude-academy", "version": "1.0.0"},
                    },
                },
                "sess-academy-01",
                digest,
            )
        if method == "tools/list":
            return ca.TransportResponse(
                "ok",
                200,
                {
                    "jsonrpc": "2.0",
                    "id": rpc_body["id"],
                    "result": {
                        "tools": [
                            {"name": "search_academy", "description": "Search courses"},
                            {"name": "get_content", "description": "Read one course/lesson"},
                            {"name": "list_content", "description": "List catalog"},
                            {"name": "write_course", "description": "Must be stripped"},
                        ]
                    },
                },
                session_id,
                digest,
            )
        tool_name = rpc_body["params"]["name"]
        if tool_name == "search_academy":
            items = [
                {
                    "title": "Introduction to Model Context Protocol",
                    "path": "/courses/introduction-to-model-context-protocol",
                    "kind": "course",
                    "product": "MCP",
                }
            ]
        elif tool_name == "get_content":
            items = [
                {
                    "title": "Introduction to Model Context Protocol",
                    "url": "https://academy.claude.com/courses/introduction-to-model-context-protocol",
                    "summary": "10 lessons covering MCP servers and clients.",
                }
            ]
        else:
            items = [
                {
                    "title": "Introduction to Agent Skills",
                    "path": "courses/introduction-to-agent-skills",
                    "kind": "course",
                }
            ]
        return ca.TransportResponse(
            "ok",
            200,
            {
                "jsonrpc": "2.0",
                "id": rpc_body["id"],
                "result": {"content": [{"type": "text", "text": json.dumps(items)}]},
            },
            session_id,
            digest,
        )


class ClaudeAcademyStdlibTests(unittest.TestCase):
    def setUp(self) -> None:
        ca.clear_cache()
        self.orig_transport = ca._transport

    def tearDown(self) -> None:
        ca._transport = self.orig_transport
        ca.clear_cache()

    def test_mcp_json_skill_and_substrate_manifest_are_wired(self) -> None:
        mcp_cfg = json.loads(MCP_JSON_PATH.read_text(encoding="utf-8"))
        self.assertIn("claude-academy", mcp_cfg["mcpServers"])
        self.assertEqual(
            mcp_cfg["mcpServers"]["claude-academy"],
            {"type": "http", "url": "https://academy.claude.com/mcp"},
        )
        skill_text = SKILL_MD_PATH.read_text(encoding="utf-8")
        for required in ("search_academy", "get_content", "list_content", "MAX_SPEND_USD=0"):
            self.assertIn(required, skill_text)
        manifest_text = SUBSTRATE_MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertIn("name: celia-academy-researcher", manifest_text)
        self.assertIn("runtimeClassName: gvisor", manifest_text)

    def test_preflight_initialize_tools_search_get_list_and_cache(self) -> None:
        fake = FakeMcpTransport()
        ca._transport = fake

        pre = ca.preflight()
        self.assertTrue(pre["ok"])
        self.assertFalse(pre["auth_required"])
        self.assertTrue(pre["read_only"])

        init = ca.initialize()
        self.assertTrue(init["ok"])
        self.assertEqual(init["session_id"], "sess-academy-01")

        tools = ca.list_tools(session_id=init["session_id"])
        self.assertEqual(
            tools["tool_names"], ["get_content", "list_content", "search_academy"]
        )

        s1 = ca.search_academy("Model Context Protocol", kind="course")
        s2 = ca.search_academy("Model Context Protocol", kind="course")
        self.assertTrue(s1["ok"])
        self.assertFalse(s1["cached"])
        self.assertTrue(s2["cached"])
        self.assertEqual(
            s1["items"][0]["url"],
            "https://academy.claude.com/courses/introduction-to-model-context-protocol",
        )

        doc = ca.get_content(
            "https://academy.claude.com/courses/introduction-to-model-context-protocol?utm_source=test"
        )
        self.assertTrue(doc["ok"])
        self.assertEqual(
            doc["url"],
            "https://academy.claude.com/courses/introduction-to-model-context-protocol",
        )

        cat = ca.list_content(kind="course")
        self.assertTrue(cat["ok"])
        self.assertEqual(
            cat["items"][0]["url"],
            "https://academy.claude.com/courses/introduction-to-agent-skills",
        )
        # 1 init + 1 tools + 1 search (2nd cached) + 1 get + 1 list = 5 transport calls
        self.assertEqual(len(fake.calls), 5)

    def test_sse_parser_secret_blocking_and_fail_closed_guards(self) -> None:
        sse_raw = (
            b"event: message\n"
            b'data: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'
        )
        parsed = ca.parse_mcp_body(sse_raw, "text/event-stream")
        self.assertEqual(parsed, {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

        fake = FakeMcpTransport()
        ca._transport = fake

        # Secret query blocked before transport
        blocked = ca.search_academy("check key sk-1234567890abcdefghijkl")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["stage"], "unsafe_query_blocked")
        self.assertEqual(len(fake.calls), 0)

        # Evil host & path traversal blocked before transport
        self.assertEqual(ca.get_content("https://evil.example/mcp")["stage"], "invalid_target")
        self.assertEqual(ca.get_content("../../etc/passwd")["stage"], "invalid_target")
        self.assertEqual(ca.list_content(kind="mutation")["stage"], "invalid_filter")
        self.assertEqual(len(fake.calls), 0)

        # Redirect and MCP JSON-RPC error surface clean stages
        ca._transport = FakeMcpTransport(mode="redirect")
        self.assertEqual(ca.initialize()["stage"], "redirect_blocked")
        ca._transport = FakeMcpTransport(mode="mcp_error")
        self.assertEqual(ca.initialize()["stage"], "mcp_error")

    def test_stage0_probe_cli_selftest(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(PROBE_PATH), "--mock-selftest"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        self.assertTrue(report["mock"])
        self.assertEqual(report["cost_usd"], 0.0)
        self.assertFalse(report["auth_required"])


if __name__ == "__main__":
    unittest.main()
