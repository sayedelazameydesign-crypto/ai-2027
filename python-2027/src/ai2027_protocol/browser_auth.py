"""Integrate maintained Google OIDC, server-side sessions and CSRF without custom crypto.

Disabled by default. Hermetic tests replace only Google's HTTP transport; the
real Authlib state/nonce/JWT validation still runs. No live login is implied.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx
from authlib.integrations.base_client.errors import OAuthError
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc.errors import JoseError
from starlette_csrf.middleware import CSRFMiddleware
from starsessions import (
    SessionAutoloadMiddleware,
    SessionMiddleware,
    get_session_id,
    regenerate_session_id,
)

from .browser_sessions import BrowserSessions

SESSION_COOKIE = "__Host-ai2027-session"
CSRF_COOKIE = "__Host-ai2027-csrf"
PUBLIC_AUTH_PATHS = frozenset({"/auth/login", "/auth/callback", "/auth/session"})


@dataclass(frozen=True)
class BrowserConfig:
    """Require explicit identity and a fixed origin; never derive them from a request."""

    origin: str
    owner_email: str
    client_id: str
    client_secret: str = field(repr=False)
    csrf_secret: str = field(repr=False)
    owner_subject: str = ""

    def __post_init__(self) -> None:
        """Reject ambiguous origins and missing credentials without echoing values."""
        parsed = urlsplit(self.origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or self.origin != f"https://{parsed.netloc}"
        ):
            raise ValueError("Browser auth requires an exact HTTPS origin without a path.")
        if (
            "@" not in self.owner_email
            or len(self.owner_email) > 254
            or any(char.isspace() for char in self.owner_email)
            or not self.client_id
            or not self.client_secret
            or not 32 <= len(self.csrf_secret) <= 512
        ):
            raise ValueError("Browser auth requires owner, Google client and CSRF configuration.")

    @classmethod
    def from_environment(cls) -> BrowserConfig | None:
        """Stay disabled unless explicitly opted in with all required settings."""
        flag = os.environ.get("AI2027_BROWSER_AUTH", "0")
        if flag not in {"0", "1"}:
            raise ValueError("AI2027_BROWSER_AUTH must be 0 or 1.")
        if flag == "0":
            return None
        return cls(
            origin=os.environ.get("AI2027_PUBLIC_ORIGIN", ""),
            owner_email=os.environ.get("AI2027_OWNER_EMAIL", ""),
            client_id=os.environ.get("GOOGLE_CLIENT_ID", ""),
            client_secret=os.environ.get("GOOGLE_CLIENT_SECRET", ""),
            csrf_secret=os.environ.get("AI2027_CSRF_SECRET", ""),
            owner_subject=os.environ.get("AI2027_OWNER_GOOGLE_SUB", ""),
        )


class _GoogleClient(Protocol):
    async def authorize_redirect(self, request: Request, redirect_uri: str) -> Response: ...
    async def authorize_access_token(self, request: Request, *, leeway: int) -> dict[str, Any]: ...


class BrowserAuth:
    """Keep Google protocol handling in Authlib and browser state on the server."""

    def __init__(
        self,
        config: BrowserConfig,
        *,
        sessions: BrowserSessions | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Allow a mock HTTP transport in tests, never an environment-set alternate issuer."""
        from authlib.integrations.starlette_client import OAuth, StarletteOAuth2App

        self.config = config
        self.sessions = sessions or BrowserSessions()
        oauth = OAuth()
        kwargs: dict[str, Any] = {"scope": "openid email", "code_challenge_method": "S256"}
        if transport is not None:
            kwargs["transport"] = transport
        self.google = cast(
            _GoogleClient,
            oauth.register(
                client_cls=StarletteOAuth2App,
                name="google",
                client_id=config.client_id,
                client_secret=config.client_secret,
                server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
                client_kwargs=kwargs,
            ),
        )

    def owner(self, request: Request) -> bool:
        """Trust only middleware-loaded server state matching current owner configuration."""
        identity = request.session.get("owner")
        return (
            isinstance(identity, dict)
            and identity.get("email") == self.config.owner_email.lower()
            and bool(identity.get("sub"))
            and (not self.config.owner_subject or identity.get("sub") == self.config.owner_subject)
        )

    async def _rotate(self, request: Request) -> None:
        previous = get_session_id(request)
        if previous:
            await self.sessions.remove(previous)
        request.session.clear()
        regenerate_session_id(request)

    def install(self, app: FastAPI) -> None:
        """Register identity endpoints and maintained middleware in explicit nesting order."""

        @app.get("/auth/login", include_in_schema=False)
        async def login(request: Request) -> Response:
            if self.sessions.full:
                return JSONResponse(
                    {"detail": "Pre-prod session capacity reached."}, status_code=503
                )
            await self._rotate(request)
            request.session["login_started"] = self.sessions.clock()
            try:
                return await self.google.authorize_redirect(
                    request, self.config.origin + "/auth/callback"
                )
            except (OAuthError, httpx.HTTPError, ValueError):
                request.session.clear()
                return JSONResponse({"detail": "Google login is unavailable."}, status_code=503)

        @app.get("/auth/callback", include_in_schema=False)
        async def callback(request: Request) -> Response:
            started = request.session.get("login_started")
            if not isinstance(started, (int, float)) or self.sessions.clock() - started > 300:
                await self._rotate(request)
                return JSONResponse({"detail": "Login attempt expired."}, status_code=401)
            if not self.sessions.consume(get_session_id(request)):
                await self._rotate(request)
                return JSONResponse({"detail": "Login attempt already consumed."}, status_code=401)
            try:
                token = await self.google.authorize_access_token(request, leeway=0)
                info = token.get("userinfo")
                if (
                    not isinstance(info, dict)
                    or info.get("email_verified") is not True
                    or str(info.get("email", "")).lower() != self.config.owner_email.lower()
                    or not isinstance(info.get("sub"), str)
                    or not info["sub"]
                    or (self.config.owner_subject and info["sub"] != self.config.owner_subject)
                ):
                    await self._rotate(request)
                    return JSONResponse({"detail": "Owner access required."}, status_code=403)
                subject = str(info["sub"])
            except (OAuthError, JoseError, httpx.HTTPError, ValueError):
                await self._rotate(request)
                return JSONResponse(
                    {"detail": "Google login verification failed."}, status_code=401
                )
            # Never persist access/refresh/ID tokens or grant API scopes to the browser.
            await self._rotate(request)
            request.session["owner"] = {"email": self.config.owner_email.lower(), "sub": subject}
            return RedirectResponse("/", status_code=303)

        @app.get("/auth/session", include_in_schema=False)
        async def session_status(request: Request) -> dict[str, bool | str]:
            return {
                "enabled": True,
                "authenticated": self.owner(request),
                "login_url": "/auth/login",
            }

        @app.post("/auth/logout", status_code=204, include_in_schema=False)
        async def logout(request: Request) -> Response:
            previous = get_session_id(request)
            if previous:
                await self.sessions.remove(previous)
            request.session.clear()
            return Response(status_code=204)

        app.add_middleware(SessionAutoloadMiddleware)
        app.add_middleware(
            SessionMiddleware,
            store=self.sessions,
            cookie_name=SESSION_COOKIE,
            lifetime=self.sessions.absolute_seconds,
            cookie_https_only=True,
            cookie_same_site="lax",
            cookie_path="/",
        )
        app.add_middleware(
            CSRFMiddleware,
            secret=self.config.csrf_secret,
            cookie_name=CSRF_COOKIE,
            cookie_secure=True,
            cookie_samesite="strict",
            cookie_path="/",
            sensitive_cookies={SESSION_COOKIE},
            safe_methods={"GET", "HEAD", "OPTIONS"},
        )
