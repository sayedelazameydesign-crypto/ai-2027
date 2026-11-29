"""Claude Academy MCP Streamable HTTP connector for AI-2027 & CELIA.SH ($0, read-only)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import Field

from .contracts import StrictModel
from .runtime_core import AsyncSkill, tool
from .security import SecurityValidationError, redact_secrets

ACADEMY_MCP_URL = "https://academy.claude.com/mcp"
ACADEMY_ORIGIN = "https://academy.claude.com"
ACADEMY_HOST = "academy.claude.com"
MCP_PROTOCOL_VERSION = "2025-03-26"

ALLOWED_ACADEMY_TOOLS: frozenset[str] = frozenset({"search_academy", "get_content", "list_content"})
ALLOWED_ACADEMY_KINDS: frozenset[str] = frozenset({"course", "lesson", "tutorial", "use_case"})

_MAX_RESPONSE_BYTES = 1024 * 1024
_RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})
_SECRET_QUERY_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|"
    r"Bearer\s+[A-Za-z0-9._-]{12,}|PRIVATE\s+KEY|api[_-]?key\s*[:=]|"
    r"password\s*[:=]|(?<![A-Za-z0-9])\.env(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_SAFE_PATH_RE = re.compile(r"^/?[A-Za-z0-9_./-]{1,240}$")
_SAFE_PRODUCT_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")


class AcademyConnectorError(RuntimeError):
    """Sanitized failure emitted by ClaudeAcademyConnector without leaking payloads."""

    def __init__(self, stage: str, message: str) -> None:
        """Create a stage-classified Academy connector error."""
        super().__init__(message)
        self.stage = stage


class AcademyToolDescriptor(StrictModel):
    """Verified read-only tool exposed by ``https://academy.claude.com/mcp``."""

    name: str
    description: str = ""


class AcademyItem(StrictModel):
    """Normalized course, lesson, tutorial, or use-case entry from Claude Academy."""

    item_id: str
    title: str
    url: str
    kind: str = "course"
    product: str = "Claude"
    summary: str = ""
    sha256: str = ""


class AcademyContent(StrictModel):
    """Bounded read-only lesson/course/tutorial payload with SHA-256 fingerprint."""

    title: str
    url: str
    path: str
    kind: str = "course"
    product: str = "Claude"
    text: str
    objectives: tuple[str, ...] = ()
    lessons: tuple[str, ...] = ()
    sha256: str = Field(min_length=64, max_length=64)


def normalize_academy_url(path_or_url: str) -> str:
    """Validate and canonicalize an Academy path or ``https://academy.claude.com`` URL."""
    raw = path_or_url.strip()
    if not raw or len(raw) > 500 or "\\" in raw or ".." in raw.split("/"):
        raise SecurityValidationError("Academy path or URL failed validation.")
    if "://" in raw:
        parsed = urlsplit(raw)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() != ACADEMY_HOST
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            raise SecurityValidationError("Academy URLs must target https://academy.claude.com.")
        clean_path = parsed.path or "/"
        if not _SAFE_PATH_RE.fullmatch(clean_path):
            raise SecurityValidationError("Academy URL path contains invalid characters.")
        return urlunsplit(("https", ACADEMY_HOST, clean_path, "", ""))
    if not _SAFE_PATH_RE.fullmatch(raw):
        raise SecurityValidationError("Academy path contains invalid characters.")
    rel = raw if raw.startswith("/") else f"/{raw}"
    return f"{ACADEMY_ORIGIN}{rel}"


def _parse_mcp_envelope(raw: bytes, content_type: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8", errors="strict").strip()
    except UnicodeDecodeError as exc:
        raise AcademyConnectorError("invalid_utf8", "MCP response was not valid UTF-8.") from exc
    if not text:
        raise AcademyConnectorError("empty_response", "MCP server returned an empty body.")
    if "text/event-stream" in content_type.lower() or text.startswith(("event:", "data:")):
        last_frame: dict[str, Any] | None = None
        data_lines: list[str] = []
        for line in text.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                joined = "\n".join(data_lines).strip()
                data_lines.clear()
                if joined and joined != "[DONE]":
                    decoded = json.loads(joined)
                    if isinstance(decoded, dict):
                        last_frame = decoded
        if last_frame is None:
            raise AcademyConnectorError("invalid_sse", "No JSON-RPC frame in SSE stream.")
        return last_frame
    decoded_json = json.loads(text)
    if not isinstance(decoded_json, dict):
        raise AcademyConnectorError("invalid_json", "MCP response must be a JSON object.")
    return decoded_json


def _validate_filters(kind: str | None, product: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if kind is not None:
        clean_k = kind.strip().lower()
        if clean_k not in ALLOWED_ACADEMY_KINDS:
            raise SecurityValidationError(f"Unsupported Academy kind {kind!r}.")
        out["kind"] = clean_k
    if product is not None:
        clean_p = product.strip()
        if not clean_p or not _SAFE_PRODUCT_RE.fullmatch(clean_p):
            raise SecurityValidationError("Unsupported Academy product filter.")
        out["product"] = clean_p
    return out


def _extract_raw_entries(result_obj: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    texts: list[str] = []
    entries: list[dict[str, Any]] = []
    structured = result_obj.get("structuredContent")
    if isinstance(structured, dict):
        for key in ("items", "results", "courses", "content"):
            seq = structured.get(key)
            if isinstance(seq, list):
                entries.extend(d for d in seq if isinstance(d, dict))
    blocks = result_obj.get("content")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            txt = block.get("text")
            if isinstance(txt, str) and txt.strip():
                texts.append(redact_secrets(txt.strip()))
                try:
                    parsed = json.loads(txt)
                except ValueError:
                    parsed = None
                if isinstance(parsed, list):
                    entries.extend(d for d in parsed if isinstance(d, dict))
                elif isinstance(parsed, dict):
                    nested = parsed.get("items") or parsed.get("results") or parsed.get("courses")
                    if isinstance(nested, list):
                        entries.extend(d for d in nested if isinstance(d, dict))
                    elif parsed.get("title") or parsed.get("url") or parsed.get("path"):
                        entries.append(parsed)
    return ("\n\n".join(texts), entries)


class ClaudeAcademyConnector:
    """Isolated, authless, read-only MCP adapter for ``https://academy.claude.com/mcp``."""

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
        """Initialize the read-only Academy MCP client with bounded cache and retries."""
        parsed = urlsplit(endpoint)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != ACADEMY_HOST:
            raise SecurityValidationError(
                "ClaudeAcademyConnector only permits https://academy.claude.com/mcp."
            )
        self._client = client
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._cache_ttl = cache_ttl_seconds
        self._cache_max = max(1, cache_max_entries)
        self._cache: dict[str, tuple[float, tuple[AcademyItem, ...] | AcademyContent]] = {}
        self._req_id = 0
        self._session_id: str | None = None

    def _cache_get(self, key: str) -> tuple[AcademyItem, ...] | AcademyContent | None:
        found = self._cache.get(key)
        if found is None:
            return None
        expires_at, val = found
        if time.monotonic() > expires_at:
            self._cache.pop(key, None)
            return None
        return val

    def _cache_put(self, key: str, val: tuple[AcademyItem, ...] | AcademyContent) -> None:
        if len(self._cache) >= self._cache_max:
            self._cache.pop(next(iter(self._cache)), None)
        self._cache[key] = (time.monotonic() + self._cache_ttl, val)

    async def _rpc(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], str]:
        self._req_id += 1
        body = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        own = self._client is None
        http = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout, connect=5.0), follow_redirects=False
        )
        try:
            for attempt in range(self._max_retries + 1):
                try:
                    async with http.stream(
                        "POST",
                        self._endpoint,
                        headers=headers,
                        json=body,
                        follow_redirects=False,
                    ) as resp:
                        if 300 <= resp.status_code < 400:
                            raise AcademyConnectorError("redirect_blocked", "Redirect refused.")
                        if resp.status_code in _RETRYABLE_STATUSES and attempt < self._max_retries:
                            await asyncio.sleep(0.05 * (2**attempt))
                            continue
                        if resp.status_code >= 400:
                            raise AcademyConnectorError(
                                "http_error", f"Academy MCP returned HTTP {resp.status_code}."
                            )
                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > _MAX_RESPONSE_BYTES:
                                raise AcademyConnectorError(
                                    "oversize_response", "Response exceeded 1 MiB ceiling."
                                )
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                        sid = resp.headers.get("mcp-session-id")
                        if sid:
                            self._session_id = sid
                        envelope = _parse_mcp_envelope(
                            raw, resp.headers.get("content-type", "application/json")
                        )
                        if "error" in envelope:
                            raise AcademyConnectorError("mcp_error", "MCP JSON-RPC error returned.")
                        result = envelope.get("result")
                        if not isinstance(result, dict) or result.get("isError") is True:
                            raise AcademyConnectorError("tool_error", "MCP tool call failed.")
                        return result, hashlib.sha256(raw).hexdigest()
                except (httpx.TimeoutException, httpx.RequestError) as exc:
                    if attempt < self._max_retries:
                        await asyncio.sleep(0.05 * (2**attempt))
                        continue
                    raise AcademyConnectorError(
                        "network_error", "Claude Academy MCP endpoint is unreachable."
                    ) from exc
                except json.JSONDecodeError as exc:
                    raise AcademyConnectorError("invalid_json", "Invalid MCP JSON body.") from exc
            raise AcademyConnectorError("network_error", "Claude Academy MCP retries exhausted.")
        finally:
            if own:
                await http.aclose()

    async def initialize(self) -> dict[str, Any]:
        """Execute authless MCP ``initialize`` handshake."""
        res, digest = await self._rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ai2027-celia-academy", "version": "0.2.0"},
            },
        )
        return {
            "protocol_version": str(res.get("protocolVersion", MCP_PROTOCOL_VERSION)),
            "server_info": res.get("serverInfo", {}),
            "session_id": self._session_id,
            "sha256": digest,
        }

    async def list_tools(self) -> tuple[AcademyToolDescriptor, ...]:
        """List discovered read-only tools filtered by ``ALLOWED_ACADEMY_TOOLS``."""
        res, _ = await self._rpc("tools/list", {})
        raw_tools = res.get("tools")
        if not isinstance(raw_tools, list):
            raise AcademyConnectorError("invalid_shape", "Malformed tools/list payload.")
        return tuple(
            AcademyToolDescriptor(
                name=str(t.get("name", "")),
                description=str(t.get("description", "")),
            )
            for t in raw_tools
            if isinstance(t, dict) and str(t.get("name", "")) in ALLOWED_ACADEMY_TOOLS
        )

    def _to_items(
        self, entries: list[dict[str, Any]], fallback_text: str, digest: str, default_kind: str
    ) -> tuple[AcademyItem, ...]:
        items: list[AcademyItem] = []
        for entry in entries:
            ref = str(entry.get("url") or entry.get("path") or entry.get("id") or "").strip()
            try:
                url = normalize_academy_url(ref) if ref else ACADEMY_ORIGIN
            except SecurityValidationError:
                url = ACADEMY_ORIGIN
            kind_val = str(entry.get("kind") or entry.get("type") or default_kind).lower()
            items.append(
                AcademyItem(
                    item_id=str(entry.get("id") or urlsplit(url).path.lstrip("/") or "academy"),
                    title=redact_secrets(str(entry.get("title") or "Claude Academy"))[:200],
                    url=url,
                    kind=kind_val if kind_val in ALLOWED_ACADEMY_KINDS else default_kind,
                    product=redact_secrets(str(entry.get("product") or "Claude"))[:80],
                    summary=redact_secrets(str(entry.get("summary") or entry.get("snippet") or ""))[
                        :600
                    ],
                    sha256=digest,
                )
            )
        if not items and fallback_text:
            items.append(
                AcademyItem(
                    item_id="academy-overview",
                    title="Claude Academy Overview",
                    url=ACADEMY_ORIGIN,
                    kind=default_kind,
                    summary=fallback_text[:600],
                    sha256=digest,
                )
            )
        return tuple(items)

    async def search(
        self,
        query: str,
        kind: str | None = None,
        product: str | None = None,
        *,
        limit: int = 10,
    ) -> tuple[AcademyItem, ...]:
        """Search Claude Academy in English while blocking secret/private query leaks."""
        clean_q = " ".join(query.split())
        if not clean_q or len(clean_q) > 240:
            raise SecurityValidationError("Academy search query must be 1..240 characters.")
        if _SECRET_QUERY_RE.search(clean_q):
            raise SecurityValidationError(
                "Refusing to send secret-like or private credential text to Claude Academy."
            )
        filters = _validate_filters(kind, product)
        args: dict[str, Any] = {"query": clean_q, **filters}
        cache_key = f"search:{json.dumps(args, sort_keys=True)}"
        cached = self._cache_get(cache_key)
        if isinstance(cached, tuple):
            return cached[: max(1, limit)]

        res, digest = await self._rpc("tools/call", {"name": "search_academy", "arguments": args})
        text, entries = _extract_raw_entries(res)
        built = self._to_items(entries, text, digest, filters.get("kind", "course"))
        self._cache_put(cache_key, built)
        return built[: max(1, limit)]

    async def get_content(self, path_or_url: str) -> AcademyContent:
        """Read one course, lesson, tutorial, or use case from Claude Academy."""
        canonical_url = normalize_academy_url(path_or_url)
        rel_path = urlsplit(canonical_url).path or "/"
        cache_key = f"get:{canonical_url}"
        cached = self._cache_get(cache_key)
        if isinstance(cached, AcademyContent):
            return cached

        res, digest = await self._rpc(
            "tools/call",
            {"name": "get_content", "arguments": {"path": rel_path, "url": canonical_url}},
        )
        text, entries = _extract_raw_entries(res)
        meta = entries[0] if entries else {}
        raw_obj = meta.get("objectives")
        objectives = (
            tuple(str(x) for x in raw_obj if str(x).strip()) if isinstance(raw_obj, list) else ()
        )
        raw_lessons = meta.get("lessons")
        lessons = (
            tuple(str(x.get("title") if isinstance(x, dict) else x) for x in raw_lessons if x)
            if isinstance(raw_lessons, list)
            else ()
        )
        kind_raw = str(meta.get("kind") or "course").lower()
        body_text = text or str(meta.get("summary") or meta.get("content") or "")
        content_sha = hashlib.sha256(body_text.encode("utf-8")).hexdigest() if body_text else digest
        doc = AcademyContent(
            title=redact_secrets(str(meta.get("title") or rel_path.strip("/") or "Claude Academy")),
            url=canonical_url,
            path=rel_path,
            kind=kind_raw if kind_raw in ALLOWED_ACADEMY_KINDS else "course",
            product=redact_secrets(str(meta.get("product") or "Claude"))[:80],
            text=redact_secrets(body_text)[:200_000],
            objectives=objectives[:30],
            lessons=lessons[:60],
            sha256=content_sha,
        )
        self._cache_put(cache_key, doc)
        return doc

    async def list_content(
        self,
        kind: str | None = None,
        product: str | None = None,
        *,
        limit: int = 25,
    ) -> tuple[AcademyItem, ...]:
        """Browse published Claude Academy courses, lessons, tutorials, and use cases."""
        filters = _validate_filters(kind, product)
        cache_key = f"list:{json.dumps(filters, sort_keys=True)}"
        cached = self._cache_get(cache_key)
        if isinstance(cached, tuple):
            return cached[: max(1, limit)]

        res, digest = await self._rpc("tools/call", {"name": "list_content", "arguments": filters})
        text, entries = _extract_raw_entries(res)
        built = self._to_items(entries, text, digest, filters.get("kind", "course"))
        self._cache_put(cache_key, built)
        return built[: max(1, limit)]


@tool
async def search_academy_tool(
    query: str, kind: str | None = None, product: str | None = None
) -> list[dict[str, Any]]:
    """Search Claude Academy courses, lessons, tutorials, and use cases ($0, read-only)."""
    items = await ClaudeAcademyConnector().search(query, kind=kind, product=product)
    return [item.model_dump() for item in items]


@tool
async def get_academy_content_tool(path_or_url: str) -> dict[str, Any]:
    """Read one Claude Academy course, tutorial, lesson, or use case by path or URL."""
    doc = await ClaudeAcademyConnector().get_content(path_or_url)
    return doc.model_dump()


@tool
async def list_academy_content_tool(
    kind: str | None = None, product: str | None = None
) -> list[dict[str, Any]]:
    """List published Claude Academy catalog items, optionally filtered by kind or product."""
    items = await ClaudeAcademyConnector().list_content(kind=kind, product=product)
    return [item.model_dump() for item in items]


class ClaudeAcademySearchSkill(AsyncSkill):
    """Auto-registered runtime_core AsyncSkill for read-only Claude Academy search."""

    name = "claude_academy_search"
    description = "Search Claude Academy MCP courses and tutorials without an API key."

    async def run(self, payload: object) -> list[dict[str, Any]]:
        """Execute a bounded English keyword search against Claude Academy MCP."""
        return [item.model_dump() for item in await ClaudeAcademyConnector().search(str(payload))]
