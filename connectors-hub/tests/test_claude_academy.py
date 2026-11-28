"""Hermetic tests for ClaudeAcademyConnector inside connectors-hub."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from connectors_hub.approvals import ActionError, ApprovalStore
from connectors_hub.catalog import get_connector_info
from connectors_hub.claude_academy_connector import ClaudeAcademyConnector
from connectors_hub.config import Settings
from connectors_hub.credentials import CredentialVault
from connectors_hub.http_api import ProviderError
from connectors_hub.models import ActionProposalRequest, ConnectorId, ConnectorState


class _MemoryKeyring:
    priority = 1.0

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.values.pop((service, username), None)


class ClaudeAcademyHubTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_marks_claude_academy_configured_without_api_key(self) -> None:
        vault = CredentialVault(_MemoryKeyring())
        settings = Settings(data_dir=Path(tempfile.gettempdir()))
        info = next(
            item
            for item in get_connector_info(vault, settings)
            if item.id == ConnectorId.CLAUDE_ACADEMY
        )
        self.assertEqual(info.state, ConnectorState.CONFIGURED)
        self.assertEqual(info.auth_group, "anthropic_mcp")
        self.assertTrue(info.search_supported)
        self.assertTrue(info.read_supported)

    async def test_initialize_tools_search_get_list_sse_retry_and_cache(self) -> None:
        calls: list[dict[str, object]] = []
        fail_once = {"search": True}

        async def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(str(request.url), "https://academy.claude.com/mcp")
            self.assertNotIn("authorization", {k.lower() for k in request.headers})
            body = json.loads(request.content.decode("utf-8"))
            calls.append(body)
            method = body["method"]
            if method == "initialize":
                return httpx.Response(
                    200,
                    headers={"Mcp-Session-Id": "mcp-sess-99"},
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {"protocolVersion": "2025-03-26", "serverInfo": {"name": "academy"}},
                    },
                )
            if method == "tools/list":
                self.assertEqual(request.headers.get("Mcp-Session-Id"), "mcp-sess-99")
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "tools": [
                                {"name": "search_academy", "description": "Search"},
                                {"name": "get_content", "description": "Read"},
                                {"name": "list_content", "description": "Browse"},
                                {"name": "mutating_tool", "description": "Must be filtered out"},
                            ]
                        },
                    },
                )
            tool_name = body["params"]["name"]
            if tool_name == "search_academy" and fail_once["search"]:
                fail_once["search"] = False
                return httpx.Response(503, text="temporary upstream busy")
            if tool_name == "search_academy":
                sse_frame = (
                    "event: message\n"
                    "data: "
                    + json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": body["id"],
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            [
                                                {
                                                    "title": "MCP Foundations",
                                                    "path": "/courses/introduction-to-model-context-protocol",
                                                    "kind": "course",
                                                }
                                            ]
                                        ),
                                    }
                                ]
                            },
                        }
                    )
                    + "\n\n"
                )
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_frame.encode("utf-8"),
                )
            if tool_name == "get_content":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "result": {
                            "content": [
                                {"type": "text", "text": "Course summary and 10 ordered lessons."}
                            ]
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    [{"title": "Claude Code 101", "path": "/en/courses/claude-code-101"}]
                                ),
                            }
                        ]
                    },
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = ClaudeAcademyConnector(client=client)
            init_info = await connector.initialize()
            self.assertEqual(init_info["session_id"], "mcp-sess-99")

            tools = await connector.list_tools()
            self.assertEqual(
                sorted(t["name"] for t in tools),
                ["get_content", "list_content", "search_academy"],
            )

            hits_first = await connector.search("Model Context Protocol", kind="course")
            hits_cached = await connector.search("Model Context Protocol", kind="course")
            self.assertEqual(len(hits_first), 1)
            self.assertEqual(
                hits_first[0]["url"],
                "https://academy.claude.com/courses/introduction-to-model-context-protocol",
            )
            self.assertEqual(hits_first, hits_cached)

            doc = await connector.get_content(
                "https://academy.claude.com/courses/introduction-to-model-context-protocol?utm_source=chatgpt.com"
            )
            self.assertEqual(
                doc["url"],
                "https://academy.claude.com/courses/introduction-to-model-context-protocol",
            )
            self.assertIn("10 ordered lessons", doc["text"])

            catalog = await connector.list_content(kind="course")
            self.assertEqual(catalog[0]["url"], "https://academy.claude.com/en/courses/claude-code-101")

            # Secret queries and cross-origin URLs fail closed without network traffic.
            with self.assertRaises(ProviderError):
                await connector.search("leak sk-1234567890abcdefghijklmnop")
            with self.assertRaises(ProviderError):
                await connector.get_content("https://evil.example/courses/mcp")

        # 1 init + 1 tools/list + 2 search (1 retry + 1 ok, second search cached!) + 1 get + 1 list = 6
        self.assertEqual(len(calls), 6)

    def test_write_proposals_to_claude_academy_are_refused_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = CredentialVault(_MemoryKeyring())
            store = ApprovalStore(Path(tmp) / "hub.sqlite3", vault)
            with self.assertRaises(ActionError):
                store.propose(
                    ActionProposalRequest(
                        connector=ConnectorId.CLAUDE_ACADEMY,
                        summary="Attempt forbidden mutation",
                        method="POST",
                        path="/courses",
                        payload={"title": "mutated"},
                    )
                )
