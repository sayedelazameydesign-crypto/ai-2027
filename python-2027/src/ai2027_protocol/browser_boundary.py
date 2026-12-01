"""Bound browser requests before buffering bodies or invoking the Studio runtime.

Single-owner pre-prod limits are process-wide, not a distributed rate limiter.
A fixed origin is checked without trusting Forwarded headers. No Vite proxy or
legacy gateway is exposed; only the existing Studio API gets a same-origin alias.
"""

from __future__ import annotations

import time
from collections import deque

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .browser_auth import SESSION_COOKIE


class BrowserBoundary:
    """Enforce origin, bounded request bodies and a finite global request budget."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        origin: str,
        max_body: int = 1_048_576,
        requests_per_minute: int = 120,
    ) -> None:
        """Set conservative limits without IP-derived identities or paid services."""
        self.app = app
        self.origin = origin
        self.max_body = max_body
        self.requests_per_minute = requests_per_minute
        self.requests: deque[float] = deque()
        self.controls: deque[float] = deque()
        self.active_runs = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject before the runtime; preserve streaming response backpressure."""
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)

        async def secure_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                outgoing = MutableHeaders(scope=message)
                outgoing["Cache-Control"] = "no-store"
                outgoing["X-Content-Type-Options"] = "nosniff"
                outgoing["Referrer-Policy"] = "no-referrer"
                outgoing["X-Frame-Options"] = "DENY"
                outgoing.setdefault(
                    "Content-Security-Policy",
                    (
                        "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
                        "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
                    ),
                )
            await send(message)

        async def deny(status: int, detail: str) -> None:
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, secure_send)

        if headers.get("host") != self.origin.removeprefix("https://"):
            await deny(400, "Unexpected host.")
            return
        # Browser cookies always require same-origin mutations, even with a bearer header.
        if scope["method"] not in {"GET", "HEAD", "OPTIONS"} and SESSION_COOKIE in headers.get(
            "cookie", ""
        ):
            if headers.get("origin") != self.origin:
                await deny(403, "Same-origin mutation required.")
                return
        path = scope["path"]
        if path.startswith(("/api/", "/ops/")) or path in {"/api", "/ops"}:
            await deny(404, "Legacy browser gateways are disabled.")
            return
        if path != "/health":
            now = time.monotonic()
            # Reserve an independent bounded budget for stop/logout after UI polling exhausts
            # the normal budget. Both paths still require authentication and CSRF.
            control = path == "/auth/logout" or (
                path.startswith(("/v1/studio/sessions/", "/studio-api/v1/studio/sessions/"))
                and path.endswith("/stop")
            )
            bucket = self.controls if control else self.requests
            limit = 30 if control else self.requests_per_minute
            while bucket and bucket[0] <= now - 60:
                bucket.popleft()
            if len(bucket) >= limit:
                await deny(429, "Pre-prod request limit reached.")
                return
            bucket.append(now)
        if path.startswith("/studio-api/"):
            target = path.removeprefix("/studio-api")
            if not target.startswith("/v1/studio/"):
                await deny(404, "Only Studio routes are exposed by this alias.")
                return
            scope = dict(scope, path=target, raw_path=target.encode("utf-8"))
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_body:
                await deny(413, "Request body too large.")
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        is_run = (
            scope["method"] == "POST"
            and path.startswith(("/v1/studio/sessions/", "/studio-api/v1/studio/sessions/"))
            and path.endswith(("/run", "/stream"))
        )
        if is_run and self.active_runs >= 1:
            await deny(409, "One pre-prod run may execute at a time.")
            return
        if is_run:
            self.active_runs += 1
        try:
            await self.app(scope, bounded_receive, secure_send)
        finally:
            if is_run:
                self.active_runs -= 1
