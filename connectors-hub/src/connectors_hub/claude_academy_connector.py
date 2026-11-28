"""Read-only MCP Streamable HTTP adapter for Claude Academy (https://academy.claude.com/mcp).

Implements Stage 1 of the CELIA.SH × AI-2027 Executive Plan:
- Strictly allows ONLY the three read-only MCP tools: ``search_academy``,
  ``get_content``, and ``list_content``.
- Requires NO API key, NO sign-in, NO LLM provider, and NO Kernel changes.
- Enforces HTTPS host pinning (``academy.claude.com``), redirect refusal,
  bounded response bytes, timeouts, transient retry, secret-query blocking,
  and bounded TTL caching.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .http_api import ProviderError

ACADEMY_MCP_URL = "https://academy.claude.com/mcp"
ACADEMY_ORIGIN = "https://academy.claude.com"
ACADEMY_HOST = "academy.claude.com"
MCP_PROTOCOL_VERSION = "2025-03-26"

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {"search_academy", "get_content", "list_content"}
)
ALLOWED_KINDS: frozenset[str] = frozenset(
    {"course", "lesson", "tutorial", "use_case"}
)

_MAX_RESPONSE_BYTES = 1024 * 1024
_SECRET_QUERY_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|"
    r"Bearer\s+[A-Za-z0-9._-]{12,}|PRIVATE\s+KEY|api[_-]?key\s*[:=]|"
    r"password\s*[:=]|(?<![A-Za-z0-9])\.env(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_SAFE_PATH_RE = re.compile(r"^/?[A-Za-z0-9_./-]{1,240}$")
_SAFE_PRODUCT_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")
_RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})


def normalize_academy_url(path_or_url: str) -> str:
    """Validate and canonicalize an Academy path or ``https://academy.claude.com`` URL."""
    raw = path_or_url.strip()
    if not raw or len(raw) > 500 or "\\" in raw or ".." in raw.split("/"):
        raise ProviderError("invalid_resource_id", "Academy path or URL is invalid")
    if "://" in raw:
        parsed = urlsplit(raw)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() != ACADEMY_HOST
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise ProviderError(
                "unsafe_endpoint",
                "Academy content reads are restricted to https://academy.claude.com",
            )
        clean_path = parsed.path or "/"
        if not _SAFE_PATH_RE.fullmatch(clean_path):
            raise ProviderError("invalid_resource_id", "Academy URL path is invalid")
        return urlunsplit(("https", ACADEMY_HOST, clean_path, "", ""))
    if not _SAFE_PATH_RE.fullmatch(raw):
        raise ProviderError("invalid_resource_id", "Academy path contains unsupported characters")
    rel = raw if raw.startswith("/") else f"/{raw}"
    return f"{ACADEMY_ORIGIN}{rel}"


def _parse_mcp_stream_or_json(raw: bytes, content_type: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError as exc:
        raise ProviderError(
            "invalid_provider_response", "Academy MCP response was not valid UTF-8"
        ) from exc
    if not text:
        raise ProviderError("invalid_provider_response", "Academy MCP returned an empty body")

    if "text/event-stream" in content_type.lower() or text.startswith(("event:", "data:")):
        last_obj: dict[str, Any] | None = None
        data_lines: list[str] = []
        for line in text.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                joined = "\n".join(data_lines).strip()
                data_lines.clear()
                if joined and joined != "[DONE]":
                    try:
                        parsed = json.loads(joined)
                    except ValueError as exc:
                        raise ProviderError(
                            "invalid_provider_response", "Malformed SSE JSON-RPC frame"
                        ) from exc
                    if isinstance(parsed, dict):
                        last_obj = parsed
        if last_obj is None:
            raise ProviderError("invalid_provider_response", "SSE stream contained no JSON-RPC frame")
        return last_obj

    try:
        parsed_json = json.loads(text)
    except ValueError as exc:
        raise ProviderError(
            "invalid_provider_response", "Academy MCP response was not valid JSON"
        ) from exc
    if not isinstance(parsed_json, dict):
        raise ProviderError("invalid_provider_response", "Academy MCP response must be a JSON object")
    return parsed_json


def _validate_filters(kind: str | None, product: str | None) -> dict[str, str]:
    filters: dict[str, str] = {}
    if kind is not None:
        clean_kind = kind.strip().lower()
        if clean_kind not in ALLOWED_KINDS:
            raise ProviderError("invalid_filter", "Unsupported Academy content kind")
        filters["kind"] = clean_kind
    if product is not None:
        clean_prod = product.strip()
        if not clean_prod or not _SAFE_PRODUCT_RE.fullmatch(clean_prod):
            raise ProviderError("invalid_filter", "Unsupported Academy product filter")
        filters["product"] = clean_prod
    return filters


def _extract_items(result_obj: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    texts: list[str] = []
    raw_items: list[dict[str, Any]] = []

    structured = result_obj.get("structuredContent")
    if isinstance(structured, dict):
        for key in ("items", "results", "courses", "content"):
            seq = structured.get(key)
            if isinstance(seq, list):
                raw_items.extend(x for x in seq if isinstance(x, dict))

    blocks = result_obj.get("content")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            txt = block.get("text")
            if isinstance(txt, str) and txt.strip():
                texts.append(txt.strip())
                try:
                    decoded = json.loads(txt)
                except ValueError:
                    decoded = None
                if isinstance(decoded, list):
                    raw_items.extend(x for x in decoded if isinstance(x, dict))
                elif isinstance(decoded, dict):
                    nested = (
                        decoded.get("items")
                        or decoded.get("results")
                        or decoded.get("courses")
                    )
                    if isinstance(nested, list):
                        raw_items.extend(x for x in nested if isinstance(x, dict))
                    elif decoded.get("title") or decoded.get("url") or decoded.get("path"):
                        raw_items.append(decoded)

    normalized: list[dict[str, Any]] = []
    for entry in raw_items:
        ref = str(entry.get("url") or entry.get("path") or entry.get("id") or "").strip()
        try:
            url = normalize_academy_url(ref) if ref else ACADEMY_ORIGIN
        except ProviderError:
            url = ACADEMY_ORIGIN
        item = dict(entry)
        item["url"] = url
        item.setdefault("id", urlsplit(url).path.lstrip("/") or "academy")
        normalized.append(item)
    return ("\n\n".join(texts), normalized)


class ClaudeAcademyConnector:
    """Isolated, authless, read-only MCP client for ``https://academy.claude.com/mcp``."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = ACADEMY_MCP_URL,
        timeout_seconds: float = 10.0,
        max_retries: int = 2,
        cache_ttl_seconds: float = 900.0,
        cache_max_entries: int = 128,
    ) -> None:
        parsed = urlsplit(endpoint)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != ACADEMY_HOST:
            raise ProviderError(
                "unsafe_endpoint", "ClaudeAcademyConnector only permits https://academy.claude.com"
            )
        self._external_client = client
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._cache_ttl = cache_ttl_seconds
        self._cache_max = max(1, cache_max_entries)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._req_id = 0
        self._session_id: str | None = None

    def _cache_get(self, key: str) -> Any | None:
        hit = self._cache.get(key)
        if hit is None:
            return None
        expires_at, payload = hit
        if time.monotonic() > expires_at:
            self._cache.pop(key, None)
            return None
        return payload

    def _cache_put(self, key: str, payload: Any) -> None:
        if len(self._cache) >= self._cache_max:
            self._cache.pop(next(iter(self._cache)), None)
        self._cache[key] = (time.monotonic() + self._cache_ttl, payload)

    async def _post_rpc(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], str]:
        self._req_id += 1
        rpc_body = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        own_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout, connect=5.0),
            follow_redirects=False,
        )
        try:
            last_error: ProviderError | None = None
            for attempt in range(self._max_retries + 1):
                try:
                    async with client.stream(
                        "POST",
                        self._endpoint,
                        headers=headers,
                        json=rpc_body,
                        follow_redirects=False,
                    ) as response:
                        if 300 <= response.status_code < 400:
                            raise ProviderError(
                                "redirect_blocked",
                                "Academy MCP redirect was refused",
                                status_code=response.status_code,
                            )
                        if (
                            response.status_code in _RETRYABLE_STATUSES
                            and attempt < self._max_retries
                        ):
                            await asyncio.sleep(0.05 * (2**attempt))
                            continue
                        if response.status_code >= 400:
                            raise ProviderError(
                                "provider_error",
                                f"Academy MCP returned HTTP {response.status_code}",
                                status_code=response.status_code,
                            )
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            if total > _MAX_RESPONSE_BYTES:
                                raise ProviderError(
                                    "response_too_large",
                                    "Academy MCP response exceeded 1 MiB limit",
                                )
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                        sid = response.headers.get("mcp-session-id")
                        if sid:
                            self._session_id = sid
                        ct = response.headers.get("content-type", "application/json")
                        envelope = _parse_mcp_stream_or_json(raw, ct)
                        if "error" in envelope:
                            raise ProviderError("provider_error", "Academy MCP returned a JSON-RPC error")
                        result = envelope.get("result")
                        if not isinstance(result, dict):
                            raise ProviderError(
                                "invalid_provider_response", "Academy MCP result object missing"
                            )
                        if result.get("isError") is True:
                            raise ProviderError("provider_error", "Academy MCP tool reported an error")
                        return result, hashlib.sha256(raw).hexdigest()
                except httpx.TimeoutException as exc:
                    last_error = ProviderError("provider_timeout", "Academy MCP request timed out")
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.05 * (2**attempt))
                        continue
                    raise last_error from exc
                except httpx.RequestError as exc:
                    last_error = ProviderError(
                        "provider_unavailable", "Academy MCP endpoint is unreachable"
                    )
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.05 * (2**attempt))
                        continue
                    raise last_error from exc
            raise last_error or ProviderError("provider_unavailable", "Academy MCP failed")
        finally:
            if own_client:
                await client.aclose()

    async def initialize(self) -> dict[str, Any]:
        """Run MCP ``initialize`` handshake without credentials."""
        result, digest = await self._post_rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "connectors-hub-celia", "version": "0.1.0"},
            },
        )
        return {
            "protocol_version": result.get("protocolVersion", MCP_PROTOCOL_VERSION),
            "server_info": result.get("serverInfo", {}),
            "session_id": self._session_id,
            "sha256": digest,
        }

    async def list_tools(self) -> list[dict[str, str]]:
        """Discover published MCP tools, filtered strictly to the read-only allowlist."""
        result, _ = await self._post_rpc("tools/list", {})
        tools = result.get("tools")
        if not isinstance(tools, list):
            raise ProviderError("invalid_provider_response", "Academy tools/list malformed")
        return [
            {"name": str(t.get("name", "")), "description": str(t.get("description", ""))}
            for t in tools
            if isinstance(t, dict) and str(t.get("name", "")) in ALLOWED_TOOLS
        ]

    async def _call_allowed_tool(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], str]:
        if tool_name not in ALLOWED_TOOLS:
            raise ProviderError("forbidden_tool", "Only read-only Academy MCP tools are permitted")
        return await self._post_rpc(
            "tools/call", {"name": tool_name, "arguments": arguments}
        )

    async def search(
        self,
        query: str,
        kind: str | None = None,
        product: str | None = None,
        *,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Search courses, lessons, tutorials, and use cases via ``search_academy``."""
        clean_q = " ".join(query.split())
        if not clean_q or len(clean_q) > 240:
            raise ProviderError("invalid_query", "Search query must be 1..240 characters")
        if _SECRET_QUERY_RE.search(clean_q):
            raise ProviderError(
                "unsafe_query",
                "Refusing to send secret-like or private credential text to Claude Academy search",
            )
        filters = _validate_filters(kind, product)
        args: dict[str, Any] = {"query": clean_q, **filters}
        cache_key = f"search:{json.dumps(args, sort_keys=True)}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return list(cached[: max(1, limit)])

        result, digest = await self._call_allowed_tool("search_academy", args)
        text, items = _extract_items(result)
        if not items and text:
            items = [
                {
                    "id": "academy-search-summary",
                    "title": f"Claude Academy: {clean_q[:80]}",
                    "snippet": text[:480],
                    "url": ACADEMY_ORIGIN,
                    "sha256": digest,
                }
            ]
        self._cache_put(cache_key, items)
        return items[: max(1, limit)]

    async def get_content(self, path_or_url: str) -> dict[str, Any]:
        """Read one Academy item by path or ``https://academy.claude.com/...`` URL."""
        canonical_url = normalize_academy_url(path_or_url)
        rel_path = urlsplit(canonical_url).path or "/"
        cache_key = f"get:{canonical_url}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return dict(cached)

        result, digest = await self._call_allowed_tool(
            "get_content", {"path": rel_path, "url": canonical_url}
        )
        text, items = _extract_items(result)
        payload = {
            "source": "Claude Academy",
            "url": canonical_url,
            "path": rel_path,
            "text": text,
            "items": items,
            "sha256": digest,
        }
        self._cache_put(cache_key, payload)
        return payload

    async def list_content(
        self,
        kind: str | None = None,
        product: str | None = None,
        *,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Browse the published Claude Academy catalog via ``list_content``."""
        filters = _validate_filters(kind, product)
        cache_key = f"list:{json.dumps(filters, sort_keys=True)}"
        cached = self._cache_get(cache_key)
        if cached is not None:
            return list(cached[: max(1, limit)])

        result, digest = await self._call_allowed_tool("list_content", filters)
        text, items = _extract_items(result)
        if not items and text:
            items = [
                {
                    "id": "academy-catalog",
                    "title": "Claude Academy Catalog",
                    "snippet": text[:480],
                    "url": f"{ACADEMY_ORIGIN}/courses",
                    "sha256": digest,
                }
            ]
        self._cache_put(cache_key, items)
        return items[: max(1, limit)]
