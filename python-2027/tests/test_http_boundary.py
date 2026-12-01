"""Hermetic regressions for accidental public Studio exposure and private reads."""

from __future__ import annotations

# These tests mock the listener and use only a dummy token, never a real credential.
# ruff: noqa: S104, S105
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from ai2027_protocol.cli import build_parser, main
from ai2027_protocol.http_boundary import is_loopback_bind, load_api_token
from ai2027_protocol.server import create_app

TOKEN = "dummy-owner-token-for-hermetic-tests-only"
REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def clean_boundary_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI2027_API_TOKEN", raising=False)
    monkeypatch.delenv("AI2027_REQUIRE_AUTH", raising=False)


@pytest.mark.parametrize("host", ["127.0.0.1", "127.10.0.1", "::1", "localhost"])
def test_literal_loopback_binds(host: str) -> None:
    assert is_loopback_bind(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.1", "studio.test", "localhost.evil"])
def test_network_and_unresolved_binds_require_auth(host: str) -> None:
    assert not is_loopback_bind(host)


@pytest.mark.parametrize("command", ["serve", "studio"])
def test_cli_defaults_to_loopback(command: str) -> None:
    assert build_parser().parse_args([command]).host == "127.0.0.1"


@pytest.mark.parametrize("command", ["serve", "studio"])
def test_public_cli_refuses_to_listen_without_a_token(command: str, tmp_path: Path) -> None:
    with patch("ai2027_protocol.cli.uvicorn.run") as run:
        with pytest.raises(SystemExit) as error:
            main(["--root", str(tmp_path), command, "--host", "0.0.0.0"])
    assert error.value.code == 2
    run.assert_not_called()
    assert not (tmp_path / ".ai2027_studio").exists()


def test_public_cli_passes_required_auth(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    with patch("ai2027_protocol.cli.uvicorn.run") as run:
        assert main(["--root", str(tmp_path), "studio", "--host", "0.0.0.0"]) == 0
    assert run.call_args.kwargs["host"] == "0.0.0.0"


@pytest.mark.parametrize("token", ["short", " " * 40, "x" * 513, "x" * 32 + "\n", "é" * 40])
def test_invalid_token_is_rejected_without_echoing_it(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI2027_API_TOKEN", token)
    with pytest.raises(ValueError, match="visible ASCII") as error:
        load_api_token()
    assert token not in str(error.value)


def test_auth_posture_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AI2027_REQUIRE_AUTH", "1")
    with pytest.raises(ValueError, match="required"):
        create_app(workspace_root=tmp_path)
    assert not (tmp_path / ".ai2027_studio").exists()
    monkeypatch.setenv("AI2027_REQUIRE_AUTH", "true")
    with pytest.raises(ValueError, match="must be 0 or 1"):
        load_api_token()


@pytest.mark.parametrize(
    "path",
    [
        "/studio",
        "/docs",
        "/openapi.json",
        "/v1/studio/status",
        "/v1/studio/sessions",
        "/v1/studio/sessions/dummy/evidence",
        "/v1/studio/sessions/dummy/artifacts/private.txt",
        "/v1/studio/sessions/dummy/stream",
        "/v1/traces",
        "/v1/memory/rag/stats",
        "/health/",
    ],
)
async def test_private_reads_are_authenticated_before_routing(
    path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    app = create_app(workspace_root=tmp_path, read_only=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://studio.test"
    ) as client:
        response = await client.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert TOKEN not in response.text


async def test_auth_cannot_be_bypassed_and_does_not_replace_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    app = create_app(workspace_root=tmp_path, read_only=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://studio.test"
    ) as client:
        for headers in (
            {},
            {"Authorization": "Bearer " + "x" * 40},
            {"Authorization": "Basic " + TOKEN},
            {"Authorization": "Bearer " + "x" * 600},
            {"X-Forwarded-For": "127.0.0.1", "X-Forwarded-Host": "localhost"},
            {"Cookie": "AI2027_API_TOKEN=" + TOKEN},
        ):
            response = await client.post("/v1/studio/sessions", json={}, headers=headers)
            assert response.status_code == 401
        response = await client.get("/v1/studio/status", params={"token": TOKEN})
        assert response.status_code == 401
        response = await client.get(
            "/v1/studio/status",
            headers=[("Authorization", "Bearer " + TOKEN), ("Authorization", "Bearer " + TOKEN)],
        )
        assert response.status_code == 401
        client.headers["Authorization"] = "bearer " + TOKEN
        response = await client.get("/v1/studio/status")
        assert response.status_code == 200
        assert TOKEN not in response.text
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        response = await client.post("/v1/studio/sessions", json={"title": "refused"})
        assert response.status_code == 403


async def test_liveness_is_public_but_not_an_auth_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    app = create_app(workspace_root=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://studio.test"
    ) as client:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert TOKEN not in response.text
        response = await client.post("/health")
        assert response.status_code == 401


async def test_local_development_still_works_without_credentials(tmp_path: Path) -> None:
    assert load_api_token() is None
    app = create_app(workspace_root=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.get("/v1/studio/status")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"


async def test_authenticated_offline_task_evidence_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real kernel artifacts, not a live model or a browser login flow."""
    import hashlib

    monkeypatch.setenv("AI2027_API_TOKEN", TOKEN)
    studio_dir = tmp_path / "studio"
    app = create_app(
        workspace_root=REPO_ROOT, studio_dir=studio_dir, read_only=False, require_auth=True
    )
    headers = {"Authorization": "Bearer " + TOKEN}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://studio.test", headers=headers
    ) as client:
        response = await client.post("/v1/studio/sessions", json={"title": "Protected offline MVP"})
        assert response.status_code == 200
        sid = response.json()["session_id"]
        response = await client.post(
            f"/v1/studio/sessions/{sid}/run",
            json={
                "task": "Produce a verified HTML artifact",
                "max_steps": 4,
                "preferred_provider": "deterministic",
                "allow_remote": False,
            },
        )
        assert response.status_code == 200
        assert response.json()["status"] == "completed"
        artifact = await client.get(f"/v1/studio/sessions/{sid}/artifacts/deliverable.html")
        assert artifact.status_code == 200
        digest = hashlib.sha256(artifact.content).hexdigest()
        evidence = await client.get(f"/v1/studio/sessions/{sid}/evidence")
        assert evidence.status_code == 200
        assert evidence.json()["verified_all_artifacts"] is True
        assert evidence.json()["ledger"]["chain_valid"] is True
        assert any(a["disk_sha256"] == digest for a in evidence.json()["artifacts"])

    # Reload from the same directory; this is not proof of durable cloud storage.
    reloaded = create_app(workspace_root=REPO_ROOT, studio_dir=studio_dir, require_auth=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=reloaded), base_url="https://studio.test"
    ) as client:
        assert (await client.get(f"/v1/studio/sessions/{sid}")).status_code == 401
        response = await client.get(f"/v1/studio/sessions/{sid}", headers=headers)
        assert response.status_code == 200
        assert response.json()["status"] == "completed"
