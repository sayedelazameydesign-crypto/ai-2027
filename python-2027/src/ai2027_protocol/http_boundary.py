"""Prevent accidental public exposure of single-owner Studio sessions and artifacts.

This is a server-side bearer boundary, not multi-user identity or authorization.
Local development can omit it; network binds through the CLI cannot. Direct ASGI
launchers must set AI2027_REQUIRE_AUTH=1. Never trust forwarded headers to decide
whether authentication is required.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .browser_auth import PUBLIC_AUTH_PATHS, BrowserAuth


def is_loopback_bind(host: str) -> bool:
    """Recognize literal loopback addresses without resolving arbitrary hostnames."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def load_api_token(*, required: bool = False) -> str | None:
    """Validate the server-only token before creating stores or starting a listener."""
    posture = os.environ.get("AI2027_REQUIRE_AUTH", "0")
    if posture not in {"0", "1"}:
        raise ValueError("AI2027_REQUIRE_AUTH must be 0 or 1.")
    token = os.environ.get("AI2027_API_TOKEN", "")
    if not token:
        if required or posture == "1":
            raise ValueError("AI2027_API_TOKEN is required for a non-loopback or protected server.")
        return None
    if not 32 <= len(token) <= 512 or any(not 0x21 <= ord(char) <= 0x7E for char in token):
        raise ValueError("AI2027_API_TOKEN must contain 32-512 visible ASCII characters.")
    return token


def install_http_boundary(
    app: FastAPI, *, token: str | None, browser: BrowserAuth | None = None
) -> None:
    """Protect every route except minimal liveness, including docs and SSE streams."""

    @app.middleware("http")
    async def owner_boundary(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Authenticate before route execution and prevent caching private responses."""
        public_health = request.url.path == "/health" and request.method in {"GET", "HEAD"}
        public_browser = browser is not None and (
            (request.url.path in PUBLIC_AUTH_PATHS and request.method == "GET")
            or (request.url.path == "/" and request.method in {"GET", "HEAD"})
            or (request.url.path.startswith("/assets/") and request.method in {"GET", "HEAD"})
        )
        authorized = public_health or public_browser or (token is None and browser is None)
        if browser is not None and browser.owner(request):
            authorized = True
        if not authorized:
            headers = request.headers.getlist("authorization")
            if len(headers) == 1:
                scheme, _, candidate = headers[0].partition(" ")
                authorized = (
                    scheme.lower() == "bearer"
                    and 32 <= len(candidate) <= 512
                    and hmac.compare_digest(
                        candidate.encode("utf-8"), (token or "").encode("ascii")
                    )
                )
        if authorized:
            response = await call_next(request)
        else:
            response = JSONResponse(
                status_code=401,
                content={"detail": "Bearer authentication required."},
                headers={"WWW-Authenticate": "Bearer"},
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response
