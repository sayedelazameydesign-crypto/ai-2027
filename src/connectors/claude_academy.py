"""Claude Academy MCP connector — read-only, authless, stdlib-only ($0).

Connects to Anthropic's public learning MCP server at
``https://academy.claude.com/mcp`` over MCP Streamable HTTP (JSON-RPC 2.0)
without an API key or sign-in.

Design rules (aligned with ADR-0002 & Executive Plan):
* Stdlib only (``urllib.request``, ``json``, ``hashlib``, ``time``) + kernel-2027
  endpoint validation when importable — zero third-party packages, zero Kernel edits.
* Read-only allowlist: ONLY ``search_academy``, ``get_content``, and ``list_content``
  may be called via ``tools/call``. No write or mutation method exists.
* Privacy guard: ``search_academy`` refuses queries containing secret markers,
  repository paths, or credential patterns before any network packet is sent.
* Redirect refusal (``_NoRedirect``), 1 MiB response cap, bounded TTL cache,
  and support for both ``application/json`` and ``text/event-stream`` MCP responses.
* Every normalized item preserves or constructs a canonical
  ``https://academy.claude.com/...`` link.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

_KERNEL_ROOT = Path(__file__).resolve().parents[2] / "kernel-2027"
if str(_KERNEL_ROOT) not in sys.path and _KERNEL_ROOT.is_dir():
    sys.path.insert(0, str(_KERNEL_ROOT))

try:
    from kernel2027 import KernelError as _KernelEndpointError
    from kernel2027 import validate_endpoint as _kernel_validate_endpoint
except ImportError:  # pragma: no cover - fallback when kernel-2027 is absent
    _KernelEndpointError = ValueError  # type: ignore[misc,assignment]
    _kernel_validate_endpoint = None  # type: ignore[assignment]

ENDPOINT_URL = "https://academy.claude.com/mcp"
ACADEMY_ORIGIN = "https://academy.claude.com"
ALLOWED_HOST = "academy.claude.com"
MCP_PROTOCOL_VERSION = "2025-03-26"

ALLOWED_TOOLS: frozenset[str] = frozenset(
    {"search_academy", "get_content", "list_content"}
)
ALLOWED_KINDS: frozenset[str] = frozenset(
    {"course", "lesson", "tutorial", "use_case"}
)

TIMEOUT_SECONDS = 12
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB hard ceiling
MAX_QUERY_CHARS = 240
CACHE_TTL_SECONDS = 900.0
CACHE_MAX_ENTRIES = 128

_SECRET_QUERY_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|"
    r"Bearer\s+[A-Za-z0-9._-]{12,}|PRIVATE\s+KEY|api[_-]?key\s*[:=]|"
    r"password\s*[:=]|(?<![A-Za-z0-9])\.env(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
_SAFE_PATH_RE = re.compile(r"^/?[A-Za-z0-9_./-]{1,240}$")
_SAFE_FILTER_RE = re.compile(r"^[A-Za-z0-9_. -]{1,64}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every HTTP redirect fail-closed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


class TransportResponse:
    """Internal bounded result from the swappable HTTP transport."""

    __slots__ = ("stage", "http_status", "payload", "session_id", "raw_sha256")

    def __init__(
        self,
        stage: str,
        http_status: int | None = None,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
        raw_sha256: str | None = None,
    ) -> None:
        self.stage = stage
        self.http_status = http_status
        self.payload = payload
        self.session_id = session_id
        self.raw_sha256 = raw_sha256


def _validate_mcp_endpoint(url: str) -> bool:
    """Verify ``url`` is HTTPS on ``academy.claude.com`` with no userinfo/query."""
    if _kernel_validate_endpoint is not None:
        try:
            _kernel_validate_endpoint(url)
        except _KernelEndpointError:
            return False
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == ALLOWED_HOST
        and parsed.path == "/mcp"
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and parsed.port in (None, 443)
    )


def parse_mcp_body(raw: bytes, content_type: str) -> dict[str, Any] | None:
    """Decode either ``application/json`` or SSE ``text/event-stream`` JSON-RPC."""
    text = raw.decode("utf-8", errors="strict").strip()
    if not text:
        return None
    lowered_ct = content_type.lower()
    if "text/event-stream" in lowered_ct or text.startswith(("event:", "data:")):
        last_obj: dict[str, Any] | None = None
        data_lines: list[str] = []
        for line in text.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                joined = "\n".join(data_lines).strip()
                data_lines.clear()
                if joined and joined != "[DONE]":
                    parsed = json.loads(joined)
                    if isinstance(parsed, dict):
                        last_obj = parsed
        return last_obj
    parsed_json = json.loads(text)
    return parsed_json if isinstance(parsed_json, dict) else None


def _http_transport(
    url: str, rpc_body: dict[str, Any], session_id: str | None = None
) -> TransportResponse:
    """Default stdlib MCP Streamable HTTP transport (never logs payloads)."""
    if not _validate_mcp_endpoint(url):
        return TransportResponse("invalid_endpoint")
    encoded = json.dumps(rpc_body, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "ai-2027-claude-academy/0.1",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    req = urllib.request.Request(url, data=encoded, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            status = resp.getcode()
            raw = resp.read(MAX_BODY_BYTES + 1)
            resp_ct = resp.headers.get("Content-Type", "application/json")
            resp_sid = resp.headers.get("Mcp-Session-Id") or session_id
    except urllib.error.HTTPError as exc:
        stage = "redirect_blocked" if exc.code in (301, 302, 303, 307, 308) else "http_error"
        return TransportResponse(stage, exc.code)
    except (urllib.error.URLError, TimeoutError, OSError):
        return TransportResponse("network_error")

    if len(raw) > MAX_BODY_BYTES:
        return TransportResponse("oversize_response", status)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        payload = parse_mcp_body(raw, resp_ct)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return TransportResponse("invalid_json", status, raw_sha256=digest)
    if payload is None:
        return TransportResponse("empty_response", status, raw_sha256=digest)
    return TransportResponse("ok", status, payload, resp_sid, digest)


#: Swappable in hermetic unit tests so CI never touches the network.
_transport: Callable[[str, dict[str, Any], str | None], TransportResponse] = _http_transport
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_REQ_COUNTER = 0


def clear_cache() -> None:
    """Clear the bounded in-memory MCP response cache."""
    _CACHE.clear()


def _cache_get(key: str) -> dict[str, Any] | None:
    entry = _CACHE.get(key)
    if entry is None:
        return None
    expires_at, value = entry
    if time.monotonic() > expires_at:
        _CACHE.pop(key, None)
        return None
    return dict(value)


def _cache_put(key: str, value: dict[str, Any]) -> None:
    if len(_CACHE) >= CACHE_MAX_ENTRIES:
        oldest_key = next(iter(_CACHE))
        _CACHE.pop(oldest_key, None)
    _CACHE[key] = (time.monotonic() + CACHE_TTL_SECONDS, dict(value))


def normalize_academy_url(path_or_url: str) -> str | None:
    """Validate and canonicalize an Academy path or ``academy.claude.com`` URL."""
    raw = path_or_url.strip()
    if not raw or len(raw) > 512 or "\\" in raw or ".." in raw.split("/"):
        return None
    if "://" in raw:
        parsed = urlsplit(raw)
        if (
            parsed.scheme != "https"
            or (parsed.hostname or "").lower() != ALLOWED_HOST
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 443)
        ):
            return None
        clean_path = parsed.path or "/"
        if not _SAFE_PATH_RE.fullmatch(clean_path):
            return None
        # Strip tracking query params such as ?utm_source=...
        return urlunsplit(("https", ALLOWED_HOST, clean_path, "", ""))
    if not _SAFE_PATH_RE.fullmatch(raw):
        return None
    rel = raw if raw.startswith("/") else f"/{raw}"
    return f"{ACADEMY_ORIGIN}{rel}"


def _extract_mcp_items(result_obj: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Extract readable text and normalized item list with ``academy.claude.com`` URLs."""
    texts: list[str] = []
    items: list[dict[str, Any]] = []

    structured = result_obj.get("structuredContent")
    if isinstance(structured, dict):
        candidates = (
            structured.get("items")
            or structured.get("results")
            or structured.get("content")
            or []
        )
        if isinstance(candidates, list):
            for entry in candidates:
                if isinstance(entry, dict):
                    items.append(dict(entry))

    raw_content = result_obj.get("content")
    if isinstance(raw_content, list):
        for block in raw_content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
                try:
                    decoded = json.loads(text)
                except json.JSONDecodeError:
                    decoded = None
                if isinstance(decoded, list):
                    items.extend(d for d in decoded if isinstance(d, dict))
                elif isinstance(decoded, dict):
                    nested = (
                        decoded.get("items")
                        or decoded.get("results")
                        or decoded.get("courses")
                    )
                    if isinstance(nested, list):
                        items.extend(d for d in nested if isinstance(d, dict))
                    elif decoded.get("title") or decoded.get("url") or decoded.get("path"):
                        items.append(decoded)

    normalized: list[dict[str, Any]] = []
    for raw_item in items:
        raw_ref = str(raw_item.get("url") or raw_item.get("path") or "").strip()
        canonical_url = normalize_academy_url(raw_ref) if raw_ref else ACADEMY_ORIGIN
        item_copy = dict(raw_item)
        item_copy["url"] = canonical_url or ACADEMY_ORIGIN
        normalized.append(item_copy)

    return ("\n\n".join(texts), normalized)


def _rpc_call(
    method: str,
    params: dict[str, Any] | None = None,
    *,
    session_id: str | None = None,
) -> tuple[TransportResponse, dict[str, Any] | None]:
    global _REQ_COUNTER
    _REQ_COUNTER += 1
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": _REQ_COUNTER, "method": method}
    if params is not None:
        body["params"] = params
    res = _transport(ENDPOINT_URL, body, session_id)
    if res.stage != "ok" or res.payload is None:
        return res, None
    if "error" in res.payload:
        return TransportResponse("mcp_error", res.http_status, res.payload, res.session_id, res.raw_sha256), None
    result = res.payload.get("result")
    if not isinstance(result, dict):
        return TransportResponse("invalid_shape", res.http_status, None, res.session_id, res.raw_sha256), None
    if result.get("isError") is True:
        return TransportResponse("tool_error", res.http_status, result, res.session_id, res.raw_sha256), None
    return res, result


def preflight() -> dict[str, Any]:
    """Zero-network readiness report confirming $0 authless read-only configuration."""
    return {
        "ok": _validate_mcp_endpoint(ENDPOINT_URL),
        "stage": "ready",
        "endpoint": ENDPOINT_URL,
        "auth_required": False,
        "read_only": True,
        "max_spend_usd": 0.0,
        "allowed_tools": sorted(ALLOWED_TOOLS),
    }


def initialize() -> dict[str, Any]:
    """Run MCP ``initialize`` handshake against ``https://academy.claude.com/mcp``."""
    res, result = _rpc_call(
        "initialize",
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "ai-2027-celia", "version": "0.1.0"},
        },
    )
    if result is None:
        return {"ok": False, "stage": res.stage, "http": res.http_status}
    return {
        "ok": True,
        "stage": "initialized",
        "http": res.http_status,
        "session_id": res.session_id,
        "protocol_version": result.get("protocolVersion", MCP_PROTOCOL_VERSION),
        "server_info": result.get("serverInfo", {}),
        "sha256": res.raw_sha256,
    }


def list_tools(*, session_id: str | None = None) -> dict[str, Any]:
    """Discover tools via MCP ``tools/list`` and verify the read-only allowlist."""
    res, result = _rpc_call("tools/list", {}, session_id=session_id)
    if result is None:
        return {"ok": False, "stage": res.stage, "http": res.http_status}
    raw_tools = result.get("tools")
    if not isinstance(raw_tools, list):
        return {"ok": False, "stage": "invalid_shape", "http": res.http_status}
    tools = [
        {
            "name": str(t.get("name", "")),
            "description": str(t.get("description", "")),
        }
        for t in raw_tools
        if isinstance(t, dict) and str(t.get("name", "")) in ALLOWED_TOOLS
    ]
    return {
        "ok": True,
        "stage": "tools_listed",
        "http": res.http_status,
        "tools": tools,
        "tool_names": sorted(t["name"] for t in tools),
        "sha256": res.raw_sha256,
    }


def _validate_filters(kind: str | None, product: str | None) -> dict[str, str] | None:
    filters: dict[str, str] = {}
    if kind is not None:
        clean_kind = kind.strip().lower()
        if clean_kind not in ALLOWED_KINDS:
            return None
        filters["kind"] = clean_kind
    if product is not None:
        clean_prod = product.strip()
        if not clean_prod or not _SAFE_FILTER_RE.fullmatch(clean_prod):
            return None
        filters["product"] = clean_prod
    return filters


def search_academy(
    query: str,
    *,
    kind: str | None = None,
    product: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Search Claude Academy courses, lessons, tutorials, and use cases (English)."""
    clean_q = " ".join(query.split())
    if not clean_q or len(clean_q) > MAX_QUERY_CHARS:
        return {"ok": False, "stage": "invalid_query"}
    if _SECRET_QUERY_RE.search(clean_q):
        return {"ok": False, "stage": "unsafe_query_blocked"}
    filters = _validate_filters(kind, product)
    if filters is None:
        return {"ok": False, "stage": "invalid_filter"}

    args: dict[str, Any] = {"query": clean_q, **filters}
    cache_key = f"search:{json.dumps(args, sort_keys=True)}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    res, result = _rpc_call(
        "tools/call",
        {"name": "search_academy", "arguments": args},
        session_id=session_id,
    )
    if result is None:
        return {"ok": False, "stage": res.stage, "http": res.http_status}
    text, items = _extract_mcp_items(result)
    out = {
        "ok": True,
        "stage": "searched",
        "http": res.http_status,
        "query": clean_q,
        "items": items,
        "text": text,
        "source_domain": ACADEMY_ORIGIN,
        "sha256": res.raw_sha256,
        "cached": False,
    }
    _cache_put(cache_key, out)
    return out


def get_content(
    path_or_url: str, *, session_id: str | None = None
) -> dict[str, Any]:
    """Read one Claude Academy course, lesson, tutorial, or use case by path/URL."""
    canonical_url = normalize_academy_url(path_or_url)
    if canonical_url is None:
        return {"ok": False, "stage": "invalid_target"}
    rel_path = urlsplit(canonical_url).path or "/"
    cache_key = f"get:{canonical_url}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    res, result = _rpc_call(
        "tools/call",
        {"name": "get_content", "arguments": {"path": rel_path, "url": canonical_url}},
        session_id=session_id,
    )
    if result is None:
        return {"ok": False, "stage": res.stage, "http": res.http_status}
    text, items = _extract_mcp_items(result)
    out = {
        "ok": True,
        "stage": "content_read",
        "http": res.http_status,
        "url": canonical_url,
        "path": rel_path,
        "text": text,
        "items": items,
        "sha256": res.raw_sha256,
        "cached": False,
    }
    _cache_put(cache_key, out)
    return out


def list_content(
    *,
    kind: str | None = None,
    product: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Browse published Claude Academy catalog items, optionally filtered."""
    filters = _validate_filters(kind, product)
    if filters is None:
        return {"ok": False, "stage": "invalid_filter"}
    cache_key = f"list:{json.dumps(filters, sort_keys=True)}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return {**cached, "cached": True}

    res, result = _rpc_call(
        "tools/call",
        {"name": "list_content", "arguments": filters},
        session_id=session_id,
    )
    if result is None:
        return {"ok": False, "stage": res.stage, "http": res.http_status}
    text, items = _extract_mcp_items(result)
    out = {
        "ok": True,
        "stage": "catalog_listed",
        "http": res.http_status,
        "items": items,
        "text": text,
        "source_domain": ACADEMY_ORIGIN,
        "sha256": res.raw_sha256,
        "cached": False,
    }
    _cache_put(cache_key, out)
    return out
