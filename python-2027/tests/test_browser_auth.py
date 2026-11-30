"""Mock Google HTTP only: real Authlib crypto/state/nonce, no live Google claim."""

from __future__ import annotations

# Dummy credentials belong exclusively to the hermetic mock transport.
# ruff: noqa: S106
import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import RSAKey
from starlette.types import Message, Scope

from ai2027_protocol.browser_auth import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    BrowserAuth,
    BrowserConfig,
)
from ai2027_protocol.browser_sessions import BrowserSessions
from ai2027_protocol.planner_engine import FreeFirstAgentPlanner, PlannerDecision
from ai2027_protocol.server import create_app

# Deliberately fake configuration; never read credentials or owner identity.
ORIGIN = "https://studio.example.test"
TOKEN = "dummy-owner-token-for-hermetic-tests-only"  # noqa: S105


@dataclass
class MockGoogle:
    key: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048))
    nonce: str = ""
    changes: dict[str, Any] = field(default_factory=dict)
    bad_signature: bool = False
    missing_token: bool = False
    unavailable: bool = False
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.unavailable:
            return httpx.Response(503)
        if request.url.path == "/.well-known/openid-configuration":
            assert request.url.host == "accounts.google.com"
            return httpx.Response(
                200,
                json={
                    "issuer": "https://accounts.google.com",
                    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_endpoint": "https://oauth2.googleapis.com/token",
                    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
                    "id_token_signing_alg_values_supported": ["RS256"],
                },
            )
        if request.url.path == "/oauth2/v3/certs":
            return httpx.Response(200, json={"keys": [self.key.as_dict(private=False)]})
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        form = parse_qs(request.content.decode())
        assert len(form["code_verifier"][0]) >= 43
        assert form["redirect_uri"] == [ORIGIN + "/auth/callback"]
        now = int(time.time())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "mock-client-id",
            "sub": "owner-sub",
            "email": "owner@example.test",
            "email_verified": True,
            "nonce": self.nonce,
            "iat": now,
            "exp": now + 300,
        } | self.changes
        key = RSAKey.generate_key(2048) if self.bad_signature else self.key
        token = {"access_token": "mock-google-access-token", "token_type": "Bearer"}
        if not self.missing_token:
            token["id_token"] = jwt.encode({"alg": "RS256"}, claims, key)
        return httpx.Response(200, json=token)


BrowserFixture = tuple[httpx.AsyncClient, MockGoogle, BrowserAuth, list[float], FastAPI]


@pytest.fixture
async def browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[BrowserFixture]:
    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    monkeypatch.delenv("AI2027_BROWSER_AUTH", raising=False)
    dist = tmp_path / "ui"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<h1>Built Workspace fixture</h1>")
    (dist / "assets" / "app.js").write_text("// static test fixture")
    monkeypatch.setenv("AI2027_WORKSPACE_DIST", str(dist))
    config = BrowserConfig(
        origin=ORIGIN,
        owner_email="owner@example.test",
        client_id="mock-client-id",
        client_secret="mock-client-secret",
        csrf_secret="mock-csrf-secret-with-at-least-32-characters",
        owner_subject="owner-sub",
    )
    google = MockGoogle()
    clock = [1000.0]
    sessions = BrowserSessions(clock=lambda: clock[0])
    auth = BrowserAuth(config, sessions=sessions, transport=httpx.MockTransport(google))
    app = create_app(workspace_root=tmp_path, browser_auth=auth)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=ORIGIN,
    ) as client:
        yield client, google, auth, clock, app


async def begin(client: httpx.AsyncClient, google: MockGoogle) -> str:
    response = await client.get("/auth/login")
    assert response.status_code == 302, response.text
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["redirect_uri"] == [ORIGIN + "/auth/callback"]
    assert query["scope"] == ["openid email"]
    assert query["code_challenge_method"] == ["S256"]
    assert "code_challenge" in query
    google.nonce = query["nonce"][0]
    return query["state"][0]


async def login(client: httpx.AsyncClient, google: MockGoogle) -> httpx.Response:
    state = await begin(client, google)
    response = await client.get("/auth/callback", params={"state": state, "code": "mock-code"})
    assert response.status_code == 303, response.text
    return response


def csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {"Origin": ORIGIN, "x-csrftoken": client.cookies[CSRF_COOKIE]}


async def test_mock_oidc_owner_rotation_logout_and_replay(browser: BrowserFixture) -> None:
    client, google, auth, _, _ = browser
    assert (await client.get("/auth/session")).json()["authenticated"] is False
    assert (await client.get("/studio-api/v1/studio/sessions")).status_code == 401
    assert "Built Workspace fixture" in (await client.get("/")).text
    assert (await client.get("/assets/app.js")).status_code == 200
    state = await begin(client, google)
    pending = client.cookies[SESSION_COOKIE]
    response = await client.get("/auth/callback", params={"state": state, "code": "mock-code"})
    assert response.status_code == 303, response.text
    owner = client.cookies[SESSION_COOKIE]
    assert owner != pending
    assert auth.sessions.entries[pending] is None
    cookie = response.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "domain=" not in cookie and "path=/" in cookie
    assert "mock-google" not in cookie and "owner@" not in cookie
    assert (await client.get("/auth/session")).json()["authenticated"] is True
    assert (await client.get("/studio-api/v1/studio/sessions")).status_code == 200
    assert (await client.post("/auth/logout", headers=csrf(client))).status_code == 204
    assert (await client.get("/auth/session")).json()["authenticated"] is False
    client.cookies.set(SESSION_COOKIE, owner)
    assert (await client.get("/v1/studio/sessions")).status_code == 401
    assert auth.sessions.entries[owner] is None
    assert (
        await client.get("/auth/callback", params={"state": state, "code": "mock-code"})
    ).status_code == 401


@pytest.mark.parametrize(
    "changes,status",
    [
        ({"email": "stranger@example.test"}, 403),
        ({"email_verified": False}, 403),
        ({"email_verified": "true"}, 403),
        ({"sub": "other-owner"}, 403),
        ({"nonce": "wrong-nonce"}, 401),
        ({"iss": "https://evil.test"}, 401),
        ({"aud": "other-client"}, 401),
        ({"exp": 1}, 401),
    ],
)
async def test_mock_oidc_claim_validation_denies(
    browser: BrowserFixture, changes: dict[str, Any], status: int
) -> None:
    client, google, *_ = browser
    google.changes = changes
    state = await begin(client, google)
    response = await client.get("/auth/callback", params={"state": state, "code": "mock-code"})
    assert response.status_code == status, response.text
    assert (await client.get("/auth/session")).json()["authenticated"] is False


@pytest.mark.parametrize(
    "fault", ["state", "signature", "missing-id-token", "expired-login", "no-login"]
)
async def test_mock_oidc_flow_failures_are_not_logins(browser: BrowserFixture, fault: str) -> None:
    client, google, _, clock, _ = browser
    state = "never-started" if fault == "no-login" else await begin(client, google)
    if fault == "state":
        state = "wrong-state"
    google.bad_signature = fault == "signature"
    google.missing_token = fault == "missing-id-token"
    if fault == "expired-login":
        clock[0] += 301
    response = await client.get("/auth/callback", params={"state": state, "code": "mock-code"})
    assert response.status_code in {401, 403}, response.text
    assert (await client.get("/auth/session")).json()["authenticated"] is False


async def test_mock_google_unavailable_is_closed(browser: BrowserFixture) -> None:
    client, google, *_ = browser
    google.unavailable = True
    assert (await client.get("/auth/login")).status_code == 503
    assert (await client.get("/auth/session")).json()["authenticated"] is False


@pytest.mark.parametrize("fault", ["absent", "forged", "cross-origin", "no-origin"])
async def test_csrf_and_origin_deny_browser_mutations(browser: BrowserFixture, fault: str) -> None:
    client, google, *_ = browser
    await login(client, google)
    headers = csrf(client)
    if fault == "absent":
        del headers["x-csrftoken"]
    if fault == "forged":
        headers["x-csrftoken"] = "forged"
    if fault == "cross-origin":
        headers["Origin"] = "https://evil.test"
    if fault == "no-origin":
        del headers["Origin"]
    response = await client.post(
        "/studio-api/v1/studio/sessions", json={"title": "Blocked"}, headers=headers
    )
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"
    assert (await client.get("/studio-api/v1/studio/sessions")).json() == []


async def test_same_origin_api_and_mock_deterministic_sse(browser: BrowserFixture) -> None:
    client, google, *_ = browser
    await login(client, google)
    created = await client.post(
        "/studio-api/v1/studio/sessions", json={"title": "Offline"}, headers=csrf(client)
    )
    assert created.status_code == 200, created.text
    sid = created.json()["session_id"]
    response = await client.post(
        f"/studio-api/v1/studio/sessions/{sid}/stream",
        json={
            "task": "Inspect local workspace",
            "max_steps": 1,
            "preferred_provider": "deterministic",
            "allow_remote": False,
        },
        headers=csrf(client),
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    assert "event: final\ndata: " in response.text
    stopped = await client.post(f"/studio-api/v1/studio/sessions/{sid}/stop", headers=csrf(client))
    assert stopped.json()["abort_requested"] is True
    assert (
        await client.post(
            f"/studio-api/v1/studio/sessions/{sid}/run",
            json={
                "task": "bad limit",
                "max_steps": 10_000,
            },
            headers=csrf(client),
        )
    ).status_code == 422


async def test_body_rate_host_and_legacy_limits(browser: BrowserFixture) -> None:
    client, *_ = browser
    headers = {"Authorization": "Bearer " + TOKEN}
    assert (
        await client.post("/v1/studio/sessions", content=b"x" * 1_048_577, headers=headers)
    ).status_code == 413
    assert (await client.get("/auth/session", headers={"host": "evil.test"})).status_code == 400
    for path in ("/api", "/ops/x", "/studio-api/v1/memory/rag/stats"):
        assert (await client.get(path, headers=headers)).status_code == 404
    for _ in range(120):
        response = await client.get("/auth/session")
    assert response.status_code == 429
    assert (await client.get("/health")).status_code == 200


async def test_browser_idle_expiry_and_restart_reauthenticate(browser: BrowserFixture) -> None:
    client, google, auth, clock, _ = browser
    await login(client, google)
    clock[0] += 1800
    assert (await client.get("/v1/studio/sessions")).status_code == 401
    await login(client, google)
    auth.sessions.entries.clear()  # Process restart loses memory, not Studio disk.
    assert (await client.get("/v1/studio/sessions")).status_code == 401


async def test_bounded_store_expiry_revocation_and_stale_writer() -> None:
    clock = [100.0]
    store = BrowserSessions(idle_seconds=5, absolute_seconds=10, capacity=2, clock=lambda: clock[0])
    assert await store.read("unknown", 10) == b""
    await store.write("a", b"payload", 10, 100)
    clock[0] += 4
    assert await store.read("a", 10) == b"payload"
    await store.write("a", b"refreshed", 10, 100)
    clock[0] += 4
    assert await store.read("a", 10) == b"refreshed"
    clock[0] += 2
    assert await store.read("a", 10) == b""  # Absolute deadline was not extended.
    await store.write("a", b"stale", 10, 100)
    assert await store.read("a", 10) == b""
    await store.write("b", b"payload", 10, 10)
    assert store.consume("b") is True
    assert store.consume("b") is False
    assert store.consume(None) is False
    await store.remove("unknown")
    assert store.full
    await store.write("c", b"new", 10, 10)
    assert "c" not in store.entries
    await store.remove("b")
    await store.write("b", b"concurrent-response", 10, 10)
    assert await store.read("b", 10) == b""


@pytest.mark.parametrize(
    "origin",
    [
        "http://studio.test",
        "https://studio.test/",
        "https://a@studio.test",
        "https://studio.test/path",
        "https://studio.test?x=1",
    ],
)
def test_browser_config_fixed_https_origin(origin: str) -> None:
    with pytest.raises(ValueError, match="exact HTTPS origin"):
        BrowserConfig(
            origin=origin,
            owner_email="x@y.test",
            client_id="mock",
            client_secret="mock",
            csrf_secret="x" * 32,
        )


def test_browser_environment_is_opt_in_and_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI2027_BROWSER_AUTH", raising=False)
    assert BrowserConfig.from_environment() is None
    monkeypatch.setenv("AI2027_BROWSER_AUTH", "yes")
    with pytest.raises(ValueError, match="0 or 1"):
        BrowserConfig.from_environment()
    monkeypatch.setenv("AI2027_BROWSER_AUTH", "1")
    monkeypatch.setenv("AI2027_PUBLIC_ORIGIN", ORIGIN)
    monkeypatch.setenv("AI2027_OWNER_EMAIL", "")
    with pytest.raises(ValueError, match="requires owner"):
        BrowserConfig.from_environment()


@pytest.mark.parametrize("disconnect", [False, True])
async def test_asgi_incremental_sse_stop_disconnect_and_concurrency_release(
    browser: BrowserFixture, monkeypatch: pytest.MonkeyPatch, disconnect: bool
) -> None:
    """Real ASGI body frames, mock paused planner; no proxy/live-network SSE claim."""
    client, google, _, _, app = browser
    await login(client, google)
    response = await client.post(
        "/studio-api/v1/studio/sessions", json={"title": "Cancellation"}, headers=csrf(client)
    )
    sid = response.json()["session_id"]
    path = f"/studio-api/v1/studio/sessions/{sid}/stream"
    entered, release, first_body = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = FreeFirstAgentPlanner.decide

    async def paused(
        self: FreeFirstAgentPlanner,
        **kwargs: Any,  # noqa: ANN401 - forwards typed planner API.
    ) -> tuple[PlannerDecision, str, str, bool]:
        entered.set()
        await release.wait()
        return await original(self, **kwargs)

    monkeypatch.setattr(FreeFirstAgentPlanner, "decide", paused)
    payload = {
        "task": "Inspect workspace",
        "max_steps": 3,
        "preferred_provider": "deterministic",
        "allow_remote": False,
    }
    request = client.build_request("POST", path, json=payload, headers=csrf(client))
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": request.content, "more_body": False})
    messages: list[Message] = []

    async def send(message: Message) -> None:
        messages.append(message)
        if message["type"] == "http.response.body" and b"session_started" in message.get(
            "body", b""
        ):
            first_body.set()

    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(key.lower(), value) for key, value in request.headers.raw],
        "server": ("studio.example.test", 443),
        "client": ("127.0.0.1", 1234),
    }
    task = asyncio.create_task(app(scope, incoming.get, send))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await asyncio.wait_for(first_body.wait(), timeout=5)
        assert not task.done()  # First frame precedes planner completion.
        competing = await client.post(path, json=payload, headers=csrf(client))
        assert competing.status_code == 409
        if disconnect:
            incoming.put_nowait({"type": "http.disconnect"})
        else:
            stopped = await client.post(
                f"/studio-api/v1/studio/sessions/{sid}/stop", headers=csrf(client)
            )
            assert stopped.json()["abort_requested"] is True
            release.set()
        await asyncio.wait_for(task, timeout=5)
        if not disconnect:
            body = b"".join(message.get("body", b"") for message in messages)
            assert b"event: aborted" in body
            records = [
                json.loads(line[6:])
                for line in body.decode().splitlines()
                if line.startswith("data: ")
            ]
            assert records[-1]["event"] == "aborted"
            stored = (await client.get(f"/v1/studio/sessions/{sid}")).json()
            assert stored["status"] == "aborted"
            assert stored["steps"] == []  # No tool batch launched after the paused planner.
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    # A disconnected or stopped stream must not strand the global run slot.
    after = await client.post(path, json=payload | {"max_steps": 1}, headers=csrf(client))
    assert after.status_code == 200, after.text


async def test_mock_oidc_callback_is_one_shot_even_during_token_exchange(
    browser: BrowserFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, google, auth, _, _ = browser
    state = await begin(client, google)
    entered, release = asyncio.Event(), asyncio.Event()
    original = auth.google.authorize_access_token

    async def paused(request: Any, *, leeway: int) -> dict[str, Any]:  # noqa: ANN401
        entered.set()
        await release.wait()
        return await original(request, leeway=leeway)

    monkeypatch.setattr(auth.google, "authorize_access_token", paused)
    params = {"state": state, "code": "mock-code"}
    first = asyncio.create_task(client.get("/auth/callback", params=params))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert (await client.get("/auth/callback", params=params)).status_code == 401
        release.set()
        assert (await asyncio.wait_for(first, timeout=5)).status_code == 303
    finally:
        release.set()
        if not first.done():
            first.cancel()
        await asyncio.gather(first, return_exceptions=True)
    assert sum(req.url.path == "/token" for req in google.requests) == 1


async def test_browser_absolute_expiry_despite_activity(browser: BrowserFixture) -> None:
    client, google, _, clock, _ = browser
    await login(client, google)
    for _ in range(16):
        clock[0] += 1700
        assert (await client.get("/auth/session")).json()["authenticated"] is True
    clock[0] += 1600
    assert (await client.get("/auth/session")).json()["authenticated"] is False


async def test_control_budget_survives_polling_limit(browser: BrowserFixture) -> None:
    client, google, *_ = browser
    await login(client, google)
    for _ in range(120):
        response = await client.get("/auth/session")
    assert response.status_code == 429
    assert (await client.post("/auth/logout", headers=csrf(client))).status_code == 204


async def test_session_capacity_fails_closed(browser: BrowserFixture) -> None:
    client, _, auth, *_ = browser
    auth.sessions.capacity = 1
    await auth.sessions.write("reserved", b"data", 10, 10)
    assert (await client.get("/auth/login")).status_code == 503
    assert (await client.get("/auth/session")).json()["authenticated"] is False
