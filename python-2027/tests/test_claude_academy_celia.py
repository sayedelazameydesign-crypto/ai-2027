"""Acceptance & protocol tests for Claude Academy × AI-2027 × CELIA.SH 2027.

Covers all 12 acceptance criteria in Section 7 of the Executive Plan:
1. Streamable HTTP MCP connection to ``https://academy.claude.com/mcp`` (JSON & SSE).
2. Discovery of the three read-only tools and their descriptions.
3. Searching for an MCP course (including Arabic -> English query translation).
4. Reading a course/tutorial with canonical ``academy.claude.com`` link & SHA-256.
5. Browsing and filtering the published catalog.
6. Operating with zero ``ANTHROPIC_API_KEY`` ($0 authless).
7. Summarizing/teaching in Arabic via an approved Free-First provider.
8. Persisting knowledge in ``celia_memory`` SQLite and restoring across restarts.
9. Continuing gracefully when all LLM providers fail or MCP is offline.
10. Refusing external writes and blocking any modification to ``main``.
11. Enforcing ``DISCOVERED -> ... -> VERIFIED -> ADOPTED`` only with SHA-256 test evidence.
12. Enforcing ``BudgetGuard`` (``AI2027_MAX_SPEND_USD=0``) against paid/unknown providers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from ai2027_protocol import (
    ACADEMY_CURRICULUM,
    ACADEMY_MCP_URL,
    AcademyConnectorError,
    CeliaAcademyKnowledgeStore,
    CeliaAcademyResearcher,
    CeliaMemoryStore,
    Channel,
    ChannelAssistant,
    ChannelInboundMessage,
    ClaudeAcademyConnector,
    ConnectorsBridge,
    DeterministicFallbackProvider,
    FreeFirstRouter,
    LearningStatus,
    SenderResult,
    get_academy_content_tool,
    list_academy_content_tool,
    normalize_academy_url,
    search_academy_tool,
    translate_query_for_academy,
)
from ai2027_protocol.budget import BudgetGuard, BudgetPolicy
from ai2027_protocol.connector_hub_bridge import LiveConnectorClient
from ai2027_protocol.contracts import (
    PromptRequest,
    ProviderKind,
)
from ai2027_protocol.router import AllProvidersFailedError
from ai2027_protocol.security import SecurityValidationError
from ai2027_protocol.server import create_app

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_mcp_mock_transport(*, offline: bool = False) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == ACADEMY_MCP_URL
        assert "authorization" not in {k.lower() for k in request.headers}
        if offline:
            raise httpx.ConnectError("simulated network outage", request=request)

        body = json.loads(request.content.decode("utf-8"))
        method = body["method"]
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Mcp-Session-Id": "mcp-celia-session"},
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "claude-academy", "version": "2026.08"},
                    },
                },
            )
        if method == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "search_academy",
                                "description": "Keyword search across courses and tutorials",
                            },
                            {
                                "name": "get_content",
                                "description": "Read one item by path or URL",
                            },
                            {
                                "name": "list_content",
                                "description": "Browse published catalog",
                            },
                            {
                                "name": "delete_course",
                                "description": "Forbidden write tool that must be stripped",
                            },
                        ]
                    },
                },
            )

        params = body["params"]
        tool_name = params["name"]
        args = params.get("arguments") or {}
        if tool_name == "search_academy":
            sse_payload = {
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                [
                                    {
                                        "id": "intro-mcp",
                                        "title": "Introduction to Model Context Protocol",
                                        "path": "/courses/introduction-to-model-context-protocol",
                                        "kind": args.get("kind") or "course",
                                        "product": args.get("product") or "MCP",
                                        "summary": "Build MCP servers and clients cleanly.",
                                    }
                                ]
                            ),
                        }
                    ]
                },
            }
            sse_bytes = f"event: message\ndata: {json.dumps(sse_payload)}\n\n".encode()
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_bytes,
            )
        if tool_name == "get_content":
            course_obj = {
                "title": "Introduction to Model Context Protocol",
                "url": "https://academy.claude.com/courses/introduction-to-model-context-protocol",
                "kind": "course",
                "product": "MCP",
                "summary": "Master MCP tools, resources, prompts, and transports.",
                "objectives": ["Build an MCP server", "Validate tool schemas"],
                "lessons": ["Lesson 1: Architecture", "Lesson 2: Tools & Resources"],
            }
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": json.dumps(course_obj)}]},
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "result": {
                    "structuredContent": {
                        "items": [
                            {
                                "id": "agent-skills",
                                "title": "Introduction to Agent Skills",
                                "url": "https://academy.claude.com/courses/introduction-to-agent-skills",
                                "kind": args.get("kind") or "course",
                                "product": args.get("product") or "Claude Code",
                            },
                            {
                                "id": "claude-code-101",
                                "title": "Claude Code 101",
                                "path": "/en/courses/claude-code-101",
                                "kind": "course",
                                "product": "Claude Code",
                            },
                        ]
                    },
                    "content": [],
                },
            },
        )

    return httpx.MockTransport(handler)


class _FailingFreeProvider:
    """Simulated unavailable free provider to verify graceful $0 degradation."""

    @property
    def kind(self) -> ProviderKind:
        return ProviderKind.GEMINI

    @property
    def model(self) -> str:
        return "gemini-2.5-flash"

    @property
    def is_remote(self) -> bool:
        return True

    def is_configured(self) -> bool:
        return True

    async def complete(self, request: PromptRequest, *, timeout_s: float) -> str:
        _ = timeout_s
        raise RuntimeError(f"quota exhausted for {len(request.prompt)} chars")


class _PaidRogueProvider:
    """Simulated paid model that BudgetGuard MUST refuse under MAX_SPEND_USD=0."""

    @property
    def kind(self) -> ProviderKind:
        return ProviderKind.OPENROUTER

    @property
    def model(self) -> str:
        return "anthropic/claude-opus-4-paid"

    @property
    def is_remote(self) -> bool:
        return True

    def is_configured(self) -> bool:
        return True

    async def complete(
        self, request: PromptRequest, *, timeout_s: float
    ) -> str:  # pragma: no cover
        _ = (request, timeout_s)
        raise AssertionError("BudgetGuard must block paid models before complete() runs!")


class _CollectSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, chat_id: str, text: str) -> SenderResult:
        self.sent.append((chat_id, text))
        return SenderResult(ok=True, stage="sent", chunks_sent=1)


@pytest.mark.asyncio
async def test_acceptance_01_to_06_mcp_connection_tools_search_read_list_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    async with httpx.AsyncClient(transport=_make_mcp_mock_transport()) as http:
        connector = ClaudeAcademyConnector(client=http)

        # 1 & 2: Initialize + discover strictly the 3 read-only tools
        init = await connector.initialize()
        assert init["session_id"] == "mcp-celia-session"
        tools = await connector.list_tools()
        assert [t.name for t in tools] == ["search_academy", "get_content", "list_content"]

        # 3: Search for MCP course (SSE framing + cache hit on repeat)
        hits = await connector.search("Model Context Protocol", kind="course", product="MCP")
        hits_cached = await connector.search("Model Context Protocol", kind="course", product="MCP")
        assert len(hits) == 1
        assert hits == hits_cached
        assert (
            hits[0].url
            == "https://academy.claude.com/courses/introduction-to-model-context-protocol"
        )

        # 4: Read course content with objectives, ordered lessons, URL & SHA-256
        doc = await connector.get_content(
            "https://academy.claude.com/courses/introduction-to-model-context-protocol?utm_source=chatgpt.com"
        )
        assert (
            doc.url == "https://academy.claude.com/courses/introduction-to-model-context-protocol"
        )
        assert len(doc.objectives) == 2
        assert len(doc.lessons) == 2
        assert len(doc.sha256) == 64

        # 5: Browse catalog & filter
        catalog = await connector.list_content(kind="course", product="Claude Code")
        assert len(catalog) == 2
        assert all(item.url.startswith("https://academy.claude.com/") for item in catalog)

        # L5 LiveConnectorClient integration works with ZERO env vars configured
        live_client = LiveConnectorClient(client=http)
        search_out = await live_client.search("claude_academy", "MCP", limit=3)
        assert search_out.ok is True
        assert search_out.configured is True
        assert search_out.items[0].url is not None
        assert search_out.items[0].url.startswith("https://academy.claude.com/")

        read_doc = await live_client.read(
            "claude_academy", "/courses/introduction-to-model-context-protocol"
        )
        assert read_doc.ok is True
        assert "Introduction to Model Context Protocol" in read_doc.title

        read_cat = await live_client.read("claude_academy", "catalog:course")
        assert read_cat.ok is True
        assert "Agent Skills" in read_cat.content


@pytest.mark.asyncio
async def test_acceptance_07_08_11_memory_persistence_restart_and_verification_gate(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "celia_memory.sqlite3"
    rag = CeliaMemoryStore(db_path, allow_lexical_fallback=True)
    store = CeliaAcademyKnowledgeStore(db_path, rag_store=rag)

    router = FreeFirstRouter(providers=[DeterministicFallbackProvider()])
    async with httpx.AsyncClient(transport=_make_mcp_mock_transport()) as http:
        researcher = CeliaAcademyResearcher(
            connector=ClaudeAcademyConnector(client=http),
            knowledge_store=store,
            router=router,
        )

        # Arabic query translated to English, summarized via Free-First $0 provider
        en_q = translate_query_for_academy("ابحثي عن دروس بناء خوادم MCP والمهارات")
        assert "MCP" in en_q
        report = await researcher.study_item("/courses/introduction-to-model-context-protocol")
        assert report.cost_usd == 0.0
        assert report.can_modify_main is False
        assert report.can_write_external is False
        assert "https://academy.claude.com/courses/introduction-to-model-context-protocol" in (
            report.explanation_ar
        )

    # Reading NEVER marks a lesson verified!
    records = await store.list_records()
    assert len(records) == 1
    assert records[0].learning_status == LearningStatus.UNDERSTOOD
    assert records[0].verified is False

    # Direct jump to VERIFIED or ADOPTED without experiment evidence is refused fail-closed
    with pytest.raises(SecurityValidationError):
        await store.upsert_knowledge(
            title="Illegal Jump",
            source_url="/courses/introduction-to-model-context-protocol",
            content_sha256="a" * 64,
            target_status=LearningStatus.VERIFIED,
        )
    with pytest.raises(SecurityValidationError):
        await store.mark_adopted(
            "/courses/introduction-to-model-context-protocol", proposal_ref="PR-999"
        )

    # Failed sandbox test advances only to PRACTICED (verified stays False)
    practiced = await store.record_experiment(
        "/courses/introduction-to-model-context-protocol",
        experiment_id="exp_fail_01",
        sandbox_summary="Initial prototype failed timeout assertion",
        test_passed=False,
        evidence_sha256=hashlib.sha256(b"fail-log").hexdigest(),
    )
    assert practiced.learning_status == LearningStatus.PRACTICED
    assert practiced.verified is False

    # Passing sandbox test with SHA-256 evidence promotes to VERIFIED, then ADOPTED
    proof_sha = hashlib.sha256(b"pytest-sandbox-green").hexdigest()
    verified_rec = await store.record_experiment(
        "/courses/introduction-to-model-context-protocol",
        experiment_id="exp_pass_02",
        sandbox_summary="Verified MCP SSE parser in hermetic sandbox suite",
        test_passed=True,
        evidence_sha256=proof_sha,
        improvement_proposal="Add SSE Streamable HTTP frame support to MCP client",
    )
    assert verified_rec.learning_status == LearningStatus.VERIFIED
    assert verified_rec.verified is True

    adopted_rec = await store.mark_adopted(
        "/courses/introduction-to-model-context-protocol", proposal_ref="PR-isolated-academy"
    )
    assert adopted_rec.learning_status == LearningStatus.ADOPTED

    # Simulate full service restart: reopen SQLite from disk and verify survival + RAG recall
    reopened = CeliaAcademyKnowledgeStore(db_path)
    restored = await reopened.list_records(status=LearningStatus.ADOPTED)
    assert len(restored) == 1
    assert restored[0].experiment is not None
    assert restored[0].experiment.evidence_sha256 == proof_sha
    rag_hits = await rag.search("Model Context Protocol", k=3)
    assert len(rag_hits) >= 1


@pytest.mark.asyncio
async def test_acceptance_09_10_12_offline_fallback_provider_failure_write_ban_and_budget(
    tmp_path: Path,
) -> None:
    # 10: Write proposals to claude_academy in ConnectorsBridge fail closed
    bridge = ConnectorsBridge(store_path=tmp_path / "approvals.json")
    listed = await bridge.list_connectors()
    acad_desc = next(c for c in listed if c.connector_id == "claude_academy")
    assert acad_desc.configured is True
    assert acad_desc.credential_state == "not_required"

    with pytest.raises(SecurityValidationError):
        await bridge.propose_action(
            session_id="sess_test",
            connector="claude_academy",
            summary="Attempt external write",
            method="POST",
            path="/courses",
            payload={"mutate": True},
        )

    # 12: BudgetGuard blocks paid/unknown providers (MAX_SPEND_USD=0) & researcher survives failure
    strict_guard = BudgetGuard(BudgetPolicy(max_spend_usd=0.0))
    failing_router = FreeFirstRouter(
        providers=[_PaidRogueProvider(), _FailingFreeProvider()],
        budget_guard=strict_guard,
    )
    with pytest.raises(AllProvidersFailedError):
        await failing_router.route(PromptRequest(prompt="test", allow_remote=True))
    snap = failing_router.budget_snapshot()
    assert snap.spent_usd == 0.0
    assert (snap.paid_blocked + snap.unknown_cost_blocked) >= 1

    store = CeliaAcademyKnowledgeStore(tmp_path / "offline.sqlite3")
    await store.upsert_knowledge(
        title="Introduction to Model Context Protocol",
        source_url="https://academy.claude.com/courses/introduction-to-model-context-protocol",
        product="MCP",
        content_sha256="b" * 64,
        summary_ar="ملخص محفوظ محلياً لخوادم MCP.",
        target_status=LearningStatus.READ,
    )

    # 9: Both MCP outage AND LLM provider failure still return saved Arabic knowledge ($0)
    async with httpx.AsyncClient(transport=_make_mcp_mock_transport(offline=True)) as offline_http:
        researcher = CeliaAcademyResearcher(
            connector=ClaudeAcademyConnector(client=offline_http, max_retries=0),
            knowledge_store=store,
            router=failing_router,
        )
        offline_report = await researcher.research_topic("اشرحي خوادم MCP")
        assert offline_report.offline_fallback is True
        assert offline_report.provider_fallback is True
        assert offline_report.cost_usd == 0.0
        assert len(offline_report.records) == 1
        assert "https://academy.claude.com/courses/introduction-to-model-context-protocol" in (
            offline_report.explanation_ar
        )


@pytest.mark.asyncio
async def test_stage4_learning_center_api_channel_assistant_and_security_guards(
    tmp_path: Path,
) -> None:
    assert len(ACADEMY_CURRICULUM) == 5
    assert search_academy_tool.schema["name"] == "search_academy_tool"
    assert get_academy_content_tool.schema["name"] == "get_academy_content_tool"
    assert list_academy_content_tool.schema["name"] == "list_academy_content_tool"

    # Security validations: secret queries, cross-origin URLs, invalid endpoints
    with pytest.raises(SecurityValidationError):
        normalize_academy_url("https://attacker.example/mcp")
    with pytest.raises(SecurityValidationError):
        ClaudeAcademyConnector(endpoint="https://attacker.example/mcp")

    async with httpx.AsyncClient(transport=_make_mcp_mock_transport()) as mock_http:
        acad_conn = ClaudeAcademyConnector(client=mock_http)
        with pytest.raises(SecurityValidationError):
            await acad_conn.search("my secret token sk-1234567890abcdefghijkl")

        router = FreeFirstRouter(providers=[DeterministicFallbackProvider()])
        app = create_app(
            workspace_root=_REPO_ROOT,
            studio_dir=tmp_path / "studio",
            router=router,
            academy_connector=acad_conn,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://studio.local"
        ) as api_client:
            page = await api_client.get("/academy")
            assert page.status_code == 200
            assert "Celia Learning &amp; Research Center" in page.text

            health = await api_client.get("/v1/academy/health")
            assert health.status_code == 200
            assert health.json()["auth_required"] is False
            assert health.json()["spent_usd"] == 0.0

            cat = await api_client.get("/v1/academy/catalog?kind=course")
            assert cat.status_code == 200
            assert len(cat.json()) == 2

            searched = await api_client.post("/v1/academy/search", json={"query": "بناء خوادم MCP"})
            assert searched.status_code == 200

            studied = await api_client.post(
                "/v1/academy/study",
                json={"path_or_url": "/courses/introduction-to-model-context-protocol"},
            )
            assert studied.status_code == 200

            verified = await api_client.post(
                "/v1/academy/verify",
                json={
                    "source_url": "/courses/introduction-to-model-context-protocol",
                    "experiment_id": "exp_api_01",
                    "sandbox_summary": "Sandbox integration test passed",
                    "test_passed": True,
                    "evidence_sha256": "c" * 64,
                    "improvement_proposal": "Expose Celia Learning Center in Studio topbar",
                },
            )
            assert verified.status_code == 200
            assert verified.json()["verified"] is True

            adopted = await api_client.post(
                "/v1/academy/adopt",
                json={
                    "source_url": "/courses/introduction-to-model-context-protocol",
                    "proposal_ref": "PR-celia-academy",
                },
            )
            assert adopted.status_code == 200
            assert adopted.json()["learning_status"] == "adopted"

            overview = await api_client.get("/v1/academy/center")
            assert overview.status_code == 200
            assert overview.json()["mastery_counts"]["adopted"] == 1
            assert len(overview.json()["verified_improvements"]) == 1

        # Telegram & WhatsApp ChannelAssistant integration
        sender = _CollectSender()
        store = CeliaAcademyKnowledgeStore(tmp_path / "chan.sqlite3")
        researcher = CeliaAcademyResearcher(
            connector=acad_conn, knowledge_store=store, router=router
        )
        assistant = ChannelAssistant(router=router, sender=sender, academy_researcher=researcher)
        reply = await assistant.handle_inbound(
            ChannelInboundMessage(
                channel=Channel.TELEGRAM,
                chat_id="chat_42",
                sender_id="user_42",
                text="درس: /courses/introduction-to-model-context-protocol",
                message_id="msg_101",
            )
        )
        assert reply.stage == "replied"
        assert reply.cost_usd == 0.0
        assert "https://academy.claude.com/courses/introduction-to-model-context-protocol" in (
            reply.reply_text
        )
        assert len(sender.sent) == 1


@pytest.mark.asyncio
async def test_connector_error_branches_redirect_http_error_and_oversize(
    tmp_path: Path,
) -> None:
    def bad_redirect(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example"}, request=req)

    def bad_500(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="error", request=req)

    def bad_oversize(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (1024 * 1024 + 32), request=req)

    def bad_rpc_err(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": 1, "error": {"code": -32000}}, request=req
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_redirect)) as c1:
        with pytest.raises(AcademyConnectorError) as exc1:
            await ClaudeAcademyConnector(client=c1, max_retries=0).initialize()
        assert exc1.value.stage == "redirect_blocked"

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_500)) as c2:
        with pytest.raises(AcademyConnectorError) as exc2:
            await ClaudeAcademyConnector(client=c2, max_retries=0).list_tools()
        assert exc2.value.stage == "http_error"

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_oversize)) as c3:
        with pytest.raises(AcademyConnectorError) as exc3:
            await ClaudeAcademyConnector(client=c3, max_retries=0).initialize()
        assert exc3.value.stage == "oversize_response"

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_rpc_err)) as c4:
        with pytest.raises(AcademyConnectorError) as exc4:
            await ClaudeAcademyConnector(client=c4, max_retries=0).initialize()
        assert exc4.value.stage == "mcp_error"

    # Read-only FastAPI mode blocks POST mutations with HTTP 403 while allowing GET
    ro_app = create_app(
        workspace_root=_REPO_ROOT,
        studio_dir=tmp_path / "ro_studio",
        router=FreeFirstRouter(providers=[DeterministicFallbackProvider()]),
        read_only=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ro_app), base_url="http://studio.local"
    ) as ro_client:
        assert (await ro_client.get("/v1/academy/center")).status_code == 200
        assert (
            await ro_client.post("/v1/academy/search", json={"query": "MCP"})
        ).status_code == 403
        assert (
            await ro_client.post("/v1/academy/study", json={"path_or_url": "/courses/mcp"})
        ).status_code == 403
        assert (
            await ro_client.post(
                "/v1/academy/verify",
                json={
                    "source_url": "/courses/mcp",
                    "experiment_id": "exp_ro",
                    "sandbox_summary": "blocked in read-only mode",
                    "test_passed": True,
                    "evidence_sha256": "d" * 64,
                },
            )
        ).status_code == 403
        assert (
            await ro_client.post(
                "/v1/academy/adopt",
                json={"source_url": "/courses/mcp", "proposal_ref": "PR-1"},
            )
        ).status_code == 403
