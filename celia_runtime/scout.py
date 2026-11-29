"""Autonomous Open-Source & Stdlib Capability Scout (`AutonomousScout`).

Discovers free, open-source, and Python-stdlib solutions for missing capabilities
under strict ``kernel2027`` governance:
  - Stdlib-first blueprint matching ($0 cost, zero external dependencies).
  - Endpoint validation via ``kernel2027.validate_endpoint`` + explicit host allowlist.
  - Bounded retries (``max_retries=3``) via ``kernel2027.RetryPolicy`` + ``with_retry``.
  - Per-host ``kernel2027.CircuitBreaker`` to prevent hammering rate-limited APIs.
  - All external documentation is tagged ``untrusted_external_docs=True`` and any
    ``pip install`` strings are surfaced strictly as inert Level-4 gated suggestions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import (
    CircuitBreaker,
    CircuitOpenError,
    RetryPolicy,
    UnsafeValueError,
    redact,
    sha256_text,
    utc_now,
    validate_endpoint,
    with_retry,
)

from .ast_guard import GatedPipSuggestion, extract_gated_pip_suggestions

MAX_SCOUT_BYTES = 256 * 1024  # 256 KiB ceiling safe for 4 GB RAM hosts
DEFAULT_DOC_CHAR_CAP = 4000

PUBLIC_DISCOVERY_HOSTS: frozenset[str] = frozenset(
    {
        "api.github.com",
        "raw.githubusercontent.com",
        "r.jina.ai",
    }
)
LOOPBACK_DISCOVERY_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_DISCOVERY_HOSTS: frozenset[str] = PUBLIC_DISCOVERY_HOSTS | LOOPBACK_DISCOVERY_HOSTS


@dataclass(frozen=True)
class StdlibBlueprint:
    """Built-in zero-dependency stdlib recipe for common capability gaps."""

    blueprint_id: str
    keywords: tuple[str, ...]
    modules: tuple[str, ...]
    guidance: str


STDLIB_BLUEPRINTS: tuple[StdlibBlueprint, ...] = (
    StdlibBlueprint(
        blueprint_id="html-clean-extract",
        keywords=("html", "scrape", "webpage", "dom", "table", "markdown"),
        modules=("html.parser", "re", "json"),
        guidance=(
            "Use html.parser.HTMLParser to strip <script>/<style> and extract structured text, "
            "headings, links, or tables without third-party scraping dependencies."
        ),
    ),
    StdlibBlueprint(
        blueprint_id="tabular-csv-json",
        keywords=("csv", "tsv", "spreadsheet", "json", "aggregate", "report", "column"),
        modules=("csv", "json", "statistics", "collections"),
        guidance=(
            "Use csv.DictReader / csv.DictWriter with statistics and collections.Counter "
            "for zero-dependency tabular parsing and aggregation."
        ),
    ),
    StdlibBlueprint(
        blueprint_id="archive-inspect",
        keywords=("zip", "tar", "gzip", "archive", "compress", "bundle"),
        modules=("zipfile", "tarfile", "gzip", "hashlib"),
        guidance=(
            "Use zipfile.ZipFile or tarfile.open with strict relative-path member checks "
            "and hashlib.sha256 digests."
        ),
    ),
    StdlibBlueprint(
        blueprint_id="sqlite-fts-index",
        keywords=("sqlite", "search", "index", "cache", "database", "query"),
        modules=("sqlite3", "json"),
        guidance="Use sqlite3 with WAL mode and FTS5/indexed tables for zero-cost local persistence.",
    ),
    StdlibBlueprint(
        blueprint_id="xml-rss-atom",
        keywords=("xml", "rss", "atom", "feed", "sitemap"),
        modules=("xml.etree.ElementTree", "datetime"),
        guidance="Use xml.etree.ElementTree.fromstring on bounded UTF-8 text to parse RSS/Atom/XML safely.",
    ),
    StdlibBlueprint(
        blueprint_id="log-anomaly-audit",
        keywords=("log", "audit", "sha256", "hmac", "anomaly", "parse", "regex"),
        modules=("re", "hashlib", "hmac", "json"),
        guidance="Use compiled regular expressions, json, and hashlib/hmac for deterministic log auditing.",
    ),
)


class _CleanTextExtractor(HTMLParser):
    """Strips scripts/styles and extracts readable text from HTML documentation."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            cleaned = data.strip()
            if cleaned:
                self._chunks.append(cleaned)

    def text(self) -> str:
        return "\n".join(self._chunks)


def clean_documentation_text(raw: str, *, max_chars: int = DEFAULT_DOC_CHAR_CAP) -> str:
    """Normalize raw Markdown or HTML into bounded, redacted plain text."""
    sample = raw.strip()
    if not sample:
        return ""
    if "<html" in sample.lower() or "<body" in sample.lower() or "</p>" in sample.lower():
        parser = _CleanTextExtractor()
        parser.feed(sample)
        sample = parser.text()
    collapsed = re.sub(r"\n{3,}", "\n\n", sample)
    redacted_text = redact(collapsed)
    return redacted_text[:max_chars]


@dataclass(frozen=True)
class HttpResponseData:
    """Bounded HTTP response returned by an injectable discovery transport."""

    status_code: int
    body: str
    headers: Mapping[str, str] = field(default_factory=dict)


HttpFetchCallable = Callable[[str, Mapping[str, str], float], HttpResponseData]


def _assert_safe_scout_url(full_url: str, *, allow_loopback_http: bool) -> str:
    """Validate scheme, allowlisted host, and non-private DNS resolution on every hop."""
    parsed = urlparse(full_url.strip())
    base_no_query = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    if parsed.username or parsed.password or parsed.fragment:
        raise UnsafeValueError("Scout URL must not contain credentials or fragments")
    clean_base = validate_endpoint(base_no_query, allow_loopback_http=allow_loopback_http)
    host = (urlparse(clean_base).hostname or "").lower()
    allowed = (
        PUBLIC_DISCOVERY_HOSTS | LOOPBACK_DISCOVERY_HOSTS
        if allow_loopback_http
        else PUBLIC_DISCOVERY_HOSTS
    )
    if host not in allowed:
        raise UnsafeValueError(f"Discovery host {host!r} is outside allowlist")
    if host not in LOOPBACK_DISCOVERY_HOSTS:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            infos = []
        for info in infos:
            addr_str = str(info[4][0]).split("%", 1)[0]
            ip = ipaddress.ip_address(addr_str)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise UnsafeValueError(f"Discovery host {host!r} resolved to non-public IP {ip}")
    return full_url.strip()


class _ValidatedRedirectHandler(HTTPRedirectHandler):
    """Refuses cross-authority loopback redirects and re-validates every redirect hop."""

    def __init__(self, *, allow_loopback_http: bool, max_redirects: int = 3) -> None:
        super().__init__()
        self._allow_loopback = allow_loopback_http
        self._hops = 0
        self._max_redirects = max_redirects

    def redirect_request(  # type: ignore[override]
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        self._hops += 1
        if self._hops > self._max_redirects:
            raise UnsafeValueError("Exceeded maximum allowed HTTP redirects")
        resolved = urljoin(req.full_url, newurl)
        src_parsed = urlparse(req.full_url)
        dst_parsed = urlparse(resolved)
        dst_host = (dst_parsed.hostname or "").lower()
        if dst_host in LOOPBACK_DISCOVERY_HOSTS and (
            src_parsed.scheme != dst_parsed.scheme or src_parsed.netloc != dst_parsed.netloc
        ):
            raise UnsafeValueError(
                f"Redirect SSRF blocked: cross-authority redirect to loopback {dst_parsed.netloc!r}"
            )
        _assert_safe_scout_url(resolved, allow_loopback_http=self._allow_loopback)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def default_urllib_fetch(
    url: str,
    headers: Mapping[str, str],
    timeout_s: float,
    *,
    allow_loopback_http: bool | None = None,
) -> HttpResponseData:
    """Stdlib-only HTTPS/loopback GET with redirect SSRF protection & byte ceiling."""
    parsed_init = urlparse(url.strip())
    inferred_loopback = (
        allow_loopback_http
        if allow_loopback_http is not None
        else (
            parsed_init.scheme == "http"
            and (parsed_init.hostname or "").lower() in LOOPBACK_DISCOVERY_HOSTS
        )
    )
    safe_url = _assert_safe_scout_url(url, allow_loopback_http=inferred_loopback)
    req = Request(safe_url, headers=dict(headers), method="GET")
    opener = build_opener(_ValidatedRedirectHandler(allow_loopback_http=inferred_loopback))
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw_bytes = resp.read(MAX_SCOUT_BYTES + 1)
            if len(raw_bytes) > MAX_SCOUT_BYTES:
                raw_bytes = raw_bytes[:MAX_SCOUT_BYTES]
            charset = resp.headers.get_content_charset() or "utf-8"
            body = raw_bytes.decode(charset, errors="replace")
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return HttpResponseData(status_code=int(resp.status), body=body, headers=resp_headers)
    except HTTPError as exc:
        err_bytes = exc.read(4096) if exc.fp is not None else b""
        return HttpResponseData(
            status_code=int(exc.code),
            body=err_bytes.decode("utf-8", errors="replace"),
            headers={},
        )


@dataclass(frozen=True)
class ScoutSolution:
    """Structured result of autonomous capability discovery."""

    gap_key: str
    task_description: str
    tool_name: str
    source_url: str
    stars: int
    license_spdx: str
    stdlib_recommended: bool
    stdlib_modules: tuple[str, ...]
    doc_summary: str
    untrusted_external_docs: bool
    gated_pip_suggestions: tuple[GatedPipSuggestion, ...]
    discovered_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "gap_key": self.gap_key,
            "task_description": self.task_description,
            "tool_name": self.tool_name,
            "source_url": self.source_url,
            "stars": self.stars,
            "license_spdx": self.license_spdx,
            "stdlib_recommended": self.stdlib_recommended,
            "stdlib_modules": list(self.stdlib_modules),
            "doc_summary": self.doc_summary,
            "untrusted_external_docs": self.untrusted_external_docs,
            "gated_pip_suggestions": [s.to_dict() for s in self.gated_pip_suggestions],
            "discovered_at": self.discovered_at,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ScoutSolution:
        suggestions = tuple(
            GatedPipSuggestion(
                package_name=str(item["package_name"]),
                raw_command=str(item["raw_command"]),
                untrusted_source=bool(item.get("untrusted_source", True)),
            )
            for item in payload.get("gated_pip_suggestions", ())
        )
        return cls(
            gap_key=str(payload["gap_key"]),
            task_description=str(payload["task_description"]),
            tool_name=str(payload["tool_name"]),
            source_url=str(payload["source_url"]),
            stars=int(payload.get("stars", 0)),
            license_spdx=str(payload.get("license_spdx", "Python-2.0")),
            stdlib_recommended=bool(payload.get("stdlib_recommended", True)),
            stdlib_modules=tuple(str(m) for m in payload.get("stdlib_modules", ())),
            doc_summary=str(payload.get("doc_summary", "")),
            untrusted_external_docs=bool(payload.get("untrusted_external_docs", False)),
            gated_pip_suggestions=suggestions,
            discovered_at=str(payload.get("discovered_at") or utc_now()),
        )


class ScoutDiscoveryError(RuntimeError):
    """Raised when open-source discovery fails or violates endpoint safety."""


class AutonomousScout:
    """Discovers stdlib blueprints and open-source reference docs with bounded retries."""

    def __init__(
        self,
        *,
        github_search_endpoint: str = "https://api.github.com/search/repositories",
        doc_reader_prefix: str | None = None,
        allow_loopback_http: bool = False,
        enable_external_lookup: bool = True,
        max_retries: int = 3,
        timeout_s: float = 10.0,
        http_fetch: HttpFetchCallable = default_urllib_fetch,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_retries < 1 or max_retries > 5:
            raise ValueError("max_retries must be between 1 and 5")
        self._allow_loopback = allow_loopback_http
        self._github_endpoint = self._validate_allowed_base(github_search_endpoint)
        self._doc_reader_prefix = (
            self._validate_allowed_base(doc_reader_prefix) if doc_reader_prefix else None
        )
        self._enable_external = enable_external_lookup
        self._retry_policy = RetryPolicy(max_attempts=max_retries, base_delay_s=0.05, max_delay_s=1.0)
        self._timeout_s = timeout_s
        self._http_fetch = http_fetch
        self._sleep_fn = sleep_fn
        self._breakers: dict[str, CircuitBreaker] = {}
        self._memory_cache: dict[str, ScoutSolution] = {}

    @staticmethod
    def compute_gap_key(task_description: str) -> str:
        normalized = " ".join(task_description.strip().lower().split())
        if not normalized:
            raise ValueError("task_description must not be blank")
        return sha256_text(normalized)[:24]

    def match_stdlib_blueprint(self, task_description: str) -> StdlibBlueprint | None:
        tokens = set(re.findall(r"[a-z0-9_]+", task_description.lower()))
        best: StdlibBlueprint | None = None
        best_score = 0
        for bp in STDLIB_BLUEPRINTS:
            overlap = sum(1 for kw in bp.keywords if kw in tokens or kw in task_description.lower())
            if overlap > best_score:
                best_score = overlap
                best = bp
        return best

    def discover_solution(self, task_description: str) -> ScoutSolution:
        """Resolve a capability gap using cache -> stdlib blueprint + optional open-source docs."""
        gap_key = self.compute_gap_key(task_description)
        cached = self._memory_cache.get(gap_key)
        if cached is not None:
            return cached

        blueprint = self.match_stdlib_blueprint(task_description)
        stdlib_mods = blueprint.modules if blueprint is not None else ("json", "pathlib", "re")
        stdlib_guidance = (
            blueprint.guidance
            if blueprint is not None
            else "Implement with Python 3.10+ standard library modules inside the confined workspace."
        )

        solution: ScoutSolution | None = None
        if self._enable_external:
            solution = self._query_open_source(
                gap_key=gap_key,
                task_description=task_description,
                stdlib_modules=stdlib_mods,
                stdlib_guidance=stdlib_guidance,
            )

        if solution is None:
            solution = ScoutSolution(
                gap_key=gap_key,
                task_description=task_description,
                tool_name=f"python-stdlib:{blueprint.blueprint_id if blueprint else 'core'}",
                source_url="https://docs.python.org/3/library/",
                stars=0,
                license_spdx="PSF-2.0",
                stdlib_recommended=True,
                stdlib_modules=stdlib_mods,
                doc_summary=stdlib_guidance,
                untrusted_external_docs=False,
                gated_pip_suggestions=(),
                discovered_at=utc_now(),
            )

        self._memory_cache[gap_key] = solution
        return solution

    def seed_cache(self, solution: ScoutSolution) -> None:
        """Populate in-memory scout cache from persistent SQLite storage."""
        self._memory_cache[solution.gap_key] = solution

    def _validate_allowed_base(self, url: str) -> str:
        clean = validate_endpoint(url, allow_loopback_http=self._allow_loopback)
        host = (urlparse(clean).hostname or "").lower()
        allowed = (
            PUBLIC_DISCOVERY_HOSTS | LOOPBACK_DISCOVERY_HOSTS
            if self._allow_loopback
            else PUBLIC_DISCOVERY_HOSTS
        )
        if host not in allowed:
            raise UnsafeValueError(f"Discovery host {host!r} is not in allowed discovery hosts")
        return clean

    def _breaker_for(self, base_url: str) -> CircuitBreaker:
        host = (urlparse(base_url).hostname or "default").lower()
        if host not in self._breakers:
            self._breakers[host] = CircuitBreaker(failure_threshold=3, cooldown_s=30.0)
        return self._breakers[host]

    def _fetch_with_governance(self, base_url: str, query_params: Mapping[str, str] | None = None) -> HttpResponseData:
        validated_base = self._validate_allowed_base(base_url)
        full_url = (
            f"{validated_base}?{urlencode(query_params)}"
            if query_params
            else validated_base
        )
        breaker = self._breaker_for(validated_base)
        headers = {
            "Accept": "application/vnd.github+json, text/plain;q=0.9, text/html;q=0.8",
            "User-Agent": "CELIA-2027-AutonomousScout/2.0",
        }

        def _op() -> HttpResponseData:
            def _inside_breaker() -> HttpResponseData:
                resp = self._http_fetch(full_url, headers, self._timeout_s)
                if resp.status_code in {403, 429} or resp.status_code >= 500:
                    raise ScoutDiscoveryError(f"Transient or rate-limited HTTP {resp.status_code}")
                return resp

            return breaker.call(_inside_breaker)

        return with_retry(
            _op,
            policy=self._retry_policy,
            is_retryable=lambda exc: isinstance(exc, (ScoutDiscoveryError, URLError, TimeoutError))
            and not isinstance(exc, CircuitOpenError),
            sleep=self._sleep_fn,
        )

    def _query_open_source(
        self,
        *,
        gap_key: str,
        task_description: str,
        stdlib_modules: tuple[str, ...],
        stdlib_guidance: str,
    ) -> ScoutSolution | None:
        query_words = " ".join(re.findall(r"[A-Za-z0-9_+-]+", task_description)[:6]) or "python utility"
        q = f"{query_words} language:python stars:>100"
        try:
            resp = self._fetch_with_governance(
                self._github_endpoint,
                {"q": q, "sort": "stars", "order": "desc", "per_page": "3"},
            )
            if resp.status_code != 200:
                return None
            payload = json.loads(resp.body)
        except (ScoutDiscoveryError, CircuitOpenError, UnsafeValueError, URLError, ValueError):
            return None

        items = payload.get("items")
        if not isinstance(items, list) or not items:
            return None

        top = items[0]
        if not isinstance(top, Mapping):
            return None
        repo_name = str(top.get("full_name") or top.get("name") or "open-source-tool")
        html_url = str(top.get("html_url") or "")
        stars = int(top.get("stargazers_count") or 0)
        lic_obj = top.get("license")
        spdx = str(lic_obj.get("spdx_id") if isinstance(lic_obj, Mapping) else "UNKNOWN")
        description = str(top.get("description") or "")

        doc_text = description
        doc_candidate = str(top.get("doc_url") or "")
        if doc_candidate:
            try:
                doc_resp = self._fetch_with_governance(doc_candidate)
                if doc_resp.status_code == 200 and doc_resp.body.strip():
                    doc_text = f"{description}\n\n{doc_resp.body}"
            except (ScoutDiscoveryError, CircuitOpenError, UnsafeValueError, URLError):
                pass
        elif self._doc_reader_prefix and html_url.startswith("https://github.com/"):
            target_path = html_url.removeprefix("https://")
            try:
                doc_resp = self._fetch_with_governance(f"{self._doc_reader_prefix}/{target_path}")
                if doc_resp.status_code == 200 and doc_resp.body.strip():
                    doc_text = f"{description}\n\n{doc_resp.body}"
            except (ScoutDiscoveryError, CircuitOpenError, UnsafeValueError, URLError):
                pass

        cleaned_external = clean_documentation_text(doc_text)
        pip_suggestions = extract_gated_pip_suggestions(cleaned_external)
        combined_summary = (
            f"[STDLIB-FIRST GUIDANCE] {stdlib_guidance}\n"
            f"[UNTRUSTED OPEN-SOURCE REFERENCE ({repo_name})] {cleaned_external}"
        )[:DEFAULT_DOC_CHAR_CAP]

        return ScoutSolution(
            gap_key=gap_key,
            task_description=task_description,
            tool_name=repo_name,
            source_url=html_url or "https://github.com",
            stars=stars,
            license_spdx=spdx,
            stdlib_recommended=True,
            stdlib_modules=stdlib_modules,
            doc_summary=combined_summary,
            untrusted_external_docs=True,
            gated_pip_suggestions=pip_suggestions,
            discovered_at=utc_now(),
        )
