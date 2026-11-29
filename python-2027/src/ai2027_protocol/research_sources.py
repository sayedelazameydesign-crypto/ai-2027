"""Fixed-host academic source adapters with bounded HTTPS and strict metadata parsing."""

from __future__ import annotations

import asyncio
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from .research_contracts import (
    _CATEGORY,
    IdentifierKind,
    PaperIdentifier,
    PeerReviewStatus,
    ResearchInputError,
    ResearchPaper,
    ResearchSource,
    ResearchSourceNotFoundError,
    ResearchSourceUnavailableError,
    _clean_text,
    arxiv_base_id,
    normalize_arxiv_id,
    normalize_doi,
)

if TYPE_CHECKING:
    from .research_crossref import CrossrefAdapter

ARXIV_API_URL = "https://export.arxiv.org/api/query"
OPENALEX_API_URL = "https://api.openalex.org/works"
CROSSREF_API_URL = "https://api.crossref.org/works"
MAX_SOURCE_BYTES = 512_000
_MAX_ARXIV_RESULTS = 50
_MAX_RETRIES = 1
_CACHE_TTL_SECONDS = 60.0
_CACHE_MAX_ENTRIES = 128
_ATOM_NS = "http://www.w3.org/2005/Atom"
_ARXIV_NS = "http://arxiv.org/schemas/atom"
_ALLOWED_HOSTS = {"export.arxiv.org", "api.openalex.org", "api.crossref.org"}
_response_cache: OrderedDict[
    tuple[httpx.AsyncBaseTransport | None, str, tuple[tuple[str, str], ...]], tuple[float, bytes]
] = OrderedDict()
_rate_guard = asyncio.Lock()
_last_request_at: dict[str, float] = {}


def _cached_response(
    key: tuple[httpx.AsyncBaseTransport | None, str, tuple[tuple[str, str], ...]],
) -> bytes | None:
    """Return a fresh metadata response from the small process-local cache."""
    cached = _response_cache.get(key)
    if cached is None:
        return None
    created, body = cached
    if time.monotonic() - created > _CACHE_TTL_SECONDS:
        del _response_cache[key]
        return None
    _response_cache.move_to_end(key)
    return body


def _cache_response(
    key: tuple[httpx.AsyncBaseTransport | None, str, tuple[tuple[str, str], ...]], body: bytes
) -> None:
    """Cache successful bounded source responses only."""
    _response_cache[key] = (time.monotonic(), body)
    _response_cache.move_to_end(key)
    while len(_response_cache) > _CACHE_MAX_ENTRIES:
        _response_cache.popitem(last=False)


async def _wait_for_host(host: str, interval: float) -> None:
    """Serialize source requests in this process and enforce a host-specific interval."""
    async with _rate_guard:
        wait = interval - (time.monotonic() - _last_request_at.get(host, 0.0))
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at[host] = time.monotonic()


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    """Honor numeric Retry-After while clamping backoff to one second at most."""
    try:
        delay = float(response.headers.get("Retry-After", ""))
    except ValueError:
        delay = 0.1 * (attempt + 1)
    return min(max(delay, 0.05), 1.0)


async def _get_bounded(
    url: str,
    *,
    params: Mapping[str, str],
    transport: httpx.AsyncBaseTransport | None,
    min_interval: float = 0.1,
) -> bytes:
    """Fetch an allow-listed HTTPS API with bounded cache, rate, retries, and response size."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
            raise ResearchSourceUnavailableError("Academic source host is not allow-listed.")
        normalized = tuple(sorted((str(key), str(value)) for key, value in params.items()))
        key = (transport, url, normalized)
        cached = _cached_response(key)
        if cached is not None:
            return cached
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(6.0, connect=2.0),
            follow_redirects=False,
            trust_env=False,
            headers={
                "Accept": "application/atom+xml, application/json",
                "User-Agent": "AI-2027-Research-Radar/2.0 (metadata-only; no PDF retrieval)",
            },
        ) as client:
            for attempt in range(_MAX_RETRIES + 1):
                await _wait_for_host(parsed.hostname, min_interval)
                async with client.stream("GET", url, params=dict(params)) as response:
                    if response.status_code == 404:
                        raise ResearchSourceNotFoundError(
                            "The academic source has no record for this identifier."
                        )
                    retryable = response.status_code == 429 or 500 <= response.status_code <= 504
                    if retryable and attempt < _MAX_RETRIES:
                        delay = _retry_delay(response, attempt)
                        await response.aclose()
                        await asyncio.sleep(delay)
                        continue
                    if response.status_code != 200:
                        raise ResearchSourceUnavailableError(
                            f"Academic source returned HTTP {response.status_code}."
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_SOURCE_BYTES:
                            raise ResearchSourceUnavailableError(
                                "Academic source response exceeded the size limit."
                            )
                        body.extend(chunk)
                    result = bytes(body)
                    _cache_response(key, result)
                    return result
        raise ResearchSourceUnavailableError("Academic source request did not complete.")
    except (ResearchSourceUnavailableError, ResearchSourceNotFoundError):
        raise
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise ResearchSourceUnavailableError("Academic source could not be reached.") from exc
    except httpx.InvalidURL as exc:
        raise ResearchSourceUnavailableError(
            "Academic source returned an invalid response URL."
        ) from exc


def _text_at(element: ET.Element, path: str, *, required: bool = False) -> str:
    """Read one bounded Atom text field and normalize its whitespace."""
    found = element.find(path, {"atom": _ATOM_NS, "arxiv": _ARXIV_NS})
    value = _clean_text(found.text or "") if found is not None else ""
    if required and not value:
        raise ResearchSourceUnavailableError("arXiv record is missing a required metadata field.")
    return value


def _arxiv_id_from_entry(entry: ET.Element) -> str:
    """Validate the arXiv Atom entry ID and return its canonical versioned ID."""
    raw_id = _text_at(entry, "atom:id", required=True)
    try:
        parsed = urlsplit(raw_id)
    except ValueError as exc:
        raise ResearchSourceUnavailableError(
            "arXiv returned a malformed entry identifier."
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.netloc.lower() != "arxiv.org"
        or parsed.query
        or parsed.fragment
    ):
        raise ResearchSourceUnavailableError("arXiv returned a non-canonical entry identifier.")
    match = re.fullmatch(r"/abs/([^/]+)", parsed.path)
    if match is None:
        raise ResearchSourceUnavailableError("arXiv returned an invalid entry path.")
    try:
        return normalize_arxiv_id(match.group(1))
    except ResearchInputError as exc:
        raise ResearchSourceUnavailableError("arXiv returned an invalid entry identifier.") from exc


def _parse_published(value: str) -> date:
    """Parse an upstream RFC3339-like date, refusing missing or malformed dates."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ResearchSourceUnavailableError(
            "Academic source returned an invalid publication date."
        ) from exc


def _arxiv_paper(entry: ET.Element) -> ResearchPaper:
    """Convert one validated Atom entry into digest-bound source metadata."""
    arxiv_id = _arxiv_id_from_entry(entry)
    title = _text_at(entry, "atom:title", required=True)
    abstract = _text_at(entry, "atom:summary")
    published = _parse_published(_text_at(entry, "atom:published", required=True))
    categories = tuple(
        dict.fromkeys(
            item.attrib.get("term", "").strip()
            for item in entry.findall("atom:category", {"atom": _ATOM_NS})
            if item.attrib.get("term", "").strip()
        )
    )
    if len(categories) > 12 or any(not _CATEGORY.fullmatch(item) for item in categories):
        raise ResearchSourceUnavailableError("arXiv returned invalid category metadata.")
    authors = tuple(
        _clean_text(author.text or "")
        for author in entry.findall("atom:author/atom:name", {"atom": _ATOM_NS})
        if _clean_text(author.text or "")
    )
    if len(authors) > 50:
        raise ResearchSourceUnavailableError(
            "arXiv returned too many authors for a bounded record."
        )
    doi_value = _text_at(entry, "arxiv:doi")
    journal_ref = _text_at(entry, "arxiv:journal_ref")[:500]
    try:
        doi = normalize_doi(doi_value) if doi_value else None
    except ResearchInputError as exc:
        raise ResearchSourceUnavailableError("arXiv returned an invalid DOI field.") from exc
    paper_key = f"doi:{doi}" if doi else f"arxiv:{arxiv_base_id(arxiv_id)}"
    review_status = PeerReviewStatus.PEER_REVIEWED if journal_ref else PeerReviewStatus.PREPRINT
    try:
        fields = ["title", "published_at", "arxiv_id", "categories", "peer_review_status"]
        if abstract:
            fields.append("abstract")
        if authors:
            fields.append("authors")
        if doi:
            fields.append("doi")
        if journal_ref:
            fields.append("venue")
        return ResearchPaper.from_verified_source(
            paper_key=paper_key,
            source=ResearchSource.ARXIV,
            source_id=arxiv_id,
            arxiv_id=arxiv_id,
            doi=doi,
            title=title,
            abstract=abstract,
            published_at=published,
            categories=categories,
            authors=authors,
            source_url=f"https://arxiv.org/abs/{arxiv_id}",
            fetched_at=datetime.now(UTC),
            publication_year=published.year,
            venue=journal_ref,
            peer_review_status=review_status,
            field_provenance={field: ResearchSource.ARXIV for field in fields},
        )
    except ValueError as exc:
        raise ResearchSourceUnavailableError("arXiv record failed metadata validation.") from exc


class ArxivAdapter:
    """Bounded read-only arXiv Atom search and exact-ID resolver."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Use an optional transport for deterministic offline tests."""
        self._transport = transport

    async def search(self, query: str, *, limit: int) -> tuple[ResearchPaper, ...]:
        """Search arXiv by an already constrained query and newest submission date."""
        if not 1 <= limit <= _MAX_ARXIV_RESULTS:
            raise ResearchInputError("arXiv search limit must be between 1 and 50.")
        body = await _get_bounded(
            ARXIV_API_URL,
            params={
                "search_query": query,
                "start": "0",
                "max_results": str(limit),
                "sortBy": "submittedDate",
                "sortOrder": "descending",
            },
            transport=self._transport,
        )
        return self._parse_feed(body)

    async def resolve(self, identifier: PaperIdentifier) -> ResearchPaper:
        """Fetch and exactly match one arXiv identifier, preserving an explicit version."""
        if identifier.kind is not IdentifierKind.ARXIV:
            raise ResearchInputError("arXiv resolver requires an arXiv identifier.")
        body = await _get_bounded(
            ARXIV_API_URL,
            params={"id_list": identifier.value, "start": "0", "max_results": "2"},
            transport=self._transport,
        )
        papers = self._parse_feed(body)
        for paper in papers:
            if identifier.value == paper.arxiv_id or (
                identifier.value == arxiv_base_id(identifier.value)
                and identifier.value == arxiv_base_id(paper.arxiv_id or "")
            ):
                return paper
        raise ResearchSourceNotFoundError("arXiv did not return the exact requested identifier.")

    @staticmethod
    def _parse_feed(body: bytes) -> tuple[ResearchPaper, ...]:
        """Parse a bounded Atom response and reject DTD/entity payloads."""
        if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
            raise ResearchSourceUnavailableError(
                "arXiv response contained a forbidden XML declaration."
            )
        try:
            root = ET.fromstring(body)  # noqa: S314
        except ET.ParseError as exc:
            raise ResearchSourceUnavailableError("arXiv returned malformed Atom metadata.") from exc
        entries = root.findall(f"{{{_ATOM_NS}}}entry")
        return tuple(_arxiv_paper(entry) for entry in entries[:_MAX_ARXIV_RESULTS])


class OpenAlexAdapter:
    """Read-only DOI verification through the no-key OpenAlex works API."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Use an optional transport for deterministic offline tests."""
        self._transport = transport

    async def resolve(self, identifier: PaperIdentifier) -> ResearchPaper:
        """Resolve one DOI and require an exact DOI match in the OpenAlex response."""
        if identifier.kind is not IdentifierKind.DOI:
            raise ResearchInputError("OpenAlex resolver requires a DOI.")
        body = await _get_bounded(
            OPENALEX_API_URL,
            params={
                "filter": f"doi:https://doi.org/{identifier.value}",
                "per-page": "2",
                "select": (
                    "id,doi,title,publication_date,authorships,abstract_inverted_index,"
                    "primary_location,best_oa_location,type"
                ),
            },
            transport=self._transport,
        )
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ResearchSourceUnavailableError(
                "OpenAlex returned malformed JSON metadata."
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            raise ResearchSourceUnavailableError(
                "OpenAlex response did not match the works schema."
            )
        matches = [
            item
            for item in payload["results"]
            if isinstance(item, dict)
            and isinstance(item.get("doi"), str)
            and self._same_doi(item["doi"], identifier.value)
        ]
        if not matches:
            raise ResearchSourceNotFoundError("OpenAlex has no work matching that exact DOI.")
        if len(matches) != 1:
            raise ResearchSourceUnavailableError(
                "OpenAlex returned ambiguous records for this DOI."
            )
        item = matches[0]
        work_id = self._work_id(item.get("id"))
        title = item.get("title")
        published_at = item.get("publication_date")
        if not isinstance(title, str) or not isinstance(published_at, str):
            raise ResearchSourceUnavailableError(
                "OpenAlex record is missing a title or publication date."
            )
        authors = self._authors(item.get("authorships", []))
        raw_doi = str(item["doi"]).strip()
        if raw_doi.lower().startswith("https://doi.org/"):
            raw_doi = raw_doi[len("https://doi.org/") :]
        try:
            doi = normalize_doi(raw_doi)
            published = _parse_published(published_at)
            abstract = self._abstract(item.get("abstract_inverted_index"))
            venue = self._venue(item)
            review_status = self._peer_review_status(item)
            open_access_url, license_value = self._open_access(item)
            fields = ["title", "published_at", "doi", "authors"]
            if abstract:
                fields.append("abstract")
            if venue:
                fields.append("venue")
            if review_status is not PeerReviewStatus.UNVERIFIED:
                fields.append("peer_review_status")
            if open_access_url:
                fields.append("open_access_url")
            if license_value:
                fields.append("license")
            return ResearchPaper.from_verified_source(
                paper_key=f"doi:{identifier.value}",
                source=ResearchSource.OPENALEX,
                source_id=work_id,
                arxiv_id=None,
                doi=doi,
                title=_clean_text(title),
                abstract=abstract,
                published_at=published,
                categories=(),
                authors=authors,
                source_url=f"https://openalex.org/{work_id}",
                fetched_at=datetime.now(UTC),
                publication_year=published.year,
                venue=venue,
                peer_review_status=review_status,
                open_access_url=open_access_url,
                license=license_value,
                field_provenance={field: ResearchSource.OPENALEX for field in fields},
            )
        except ValueError as exc:
            raise ResearchSourceUnavailableError(
                "OpenAlex record failed metadata validation."
            ) from exc

    @staticmethod
    def _authors(authorships: object) -> tuple[str, ...]:
        """Extract bounded display names from OpenAlex authorship entries."""
        if not isinstance(authorships, list) or len(authorships) > 50:
            raise ResearchSourceUnavailableError("OpenAlex returned invalid author metadata.")
        authors: list[str] = []
        for authorship in authorships:
            if not isinstance(authorship, dict):
                raise ResearchSourceUnavailableError("OpenAlex returned malformed author metadata.")
            author = authorship.get("author")
            if isinstance(author, dict) and isinstance(author.get("display_name"), str):
                name = _clean_text(author["display_name"])
                if name:
                    authors.append(name)
        return tuple(authors)

    @staticmethod
    def _abstract(raw: object) -> str:
        """Rebuild a bounded abstract from OpenAlex's word-position index."""
        if raw is None:
            return ""
        if not isinstance(raw, dict) or len(raw) > 5000:
            raise ResearchSourceUnavailableError("OpenAlex returned malformed abstract metadata.")
        words: dict[int, str] = {}
        for term, positions in raw.items():
            if not isinstance(term, str) or len(term) > 200 or not isinstance(positions, list):
                raise ResearchSourceUnavailableError(
                    "OpenAlex returned malformed abstract metadata."
                )
            for position in positions:
                if not isinstance(position, int) or position < 0 or position > 100_000:
                    raise ResearchSourceUnavailableError(
                        "OpenAlex returned invalid abstract positions."
                    )
                words[position] = term
        return _clean_text(" ".join(words[index] for index in sorted(words)))[:16_000]

    @staticmethod
    def _venue(item: dict[str, object]) -> str:
        """Read a source name from the indexed primary publication location."""
        location = item.get("primary_location")
        source = location.get("source") if isinstance(location, dict) else None
        name = source.get("display_name") if isinstance(source, dict) else None
        return _clean_text(name)[:500] if isinstance(name, str) else ""

    @staticmethod
    def _peer_review_status(item: dict[str, object]) -> PeerReviewStatus:
        """Attribute peer-review state conservatively from OpenAlex location/type."""
        work_type = item.get("type")
        location = item.get("primary_location")
        source = location.get("source") if isinstance(location, dict) else None
        source_type = source.get("type") if isinstance(source, dict) else None
        is_published = bool(location.get("is_published")) if isinstance(location, dict) else False
        if work_type == "preprint" or source_type == "repository":
            return PeerReviewStatus.PREPRINT
        if is_published and work_type in {"article", "conference-paper", "book-chapter"}:
            return PeerReviewStatus.PEER_REVIEWED
        return PeerReviewStatus.UNVERIFIED

    @classmethod
    def _open_access(cls, item: dict[str, object]) -> tuple[str | None, str | None]:
        """Keep the source-reported OA URL/license as metadata only; never fetch them."""
        location = item.get("best_oa_location") or item.get("primary_location")
        if not isinstance(location, dict):
            return None, None
        raw_url = location.get("pdf_url") or location.get("landing_page_url")
        link = cls._safe_https_link(raw_url)
        license_value = location.get("license")
        if not isinstance(license_value, str) or len(license_value) > 200:
            license_value = None
        return link, license_value

    @staticmethod
    def _safe_https_link(raw: object) -> str | None:
        """Accept only credential-free HTTPS links returned as metadata."""
        if not isinstance(raw, str) or len(raw) > 1000:
            return None
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return None
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return None
        return raw

    @staticmethod
    def _same_doi(raw: str, expected: str) -> bool:
        """Compare OpenAlex DOI URL/identifier without accepting a different DOI."""
        value = raw.strip()
        if value.lower().startswith("https://doi.org/"):
            value = value[len("https://doi.org/") :]
        try:
            return normalize_doi(value) == expected
        except ResearchInputError:
            return False

    @staticmethod
    def _work_id(raw: object) -> str:
        """Extract an OpenAlex W-ID from its canonical HTTPS record URL."""
        if not isinstance(raw, str):
            raise ResearchSourceUnavailableError("OpenAlex returned a missing work identifier.")
        try:
            parsed = urlsplit(raw)
        except ValueError as exc:
            raise ResearchSourceUnavailableError(
                "OpenAlex returned a malformed work identifier."
            ) from exc
        match = re.fullmatch(r"/([Ww]\d+)", parsed.path)
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower() != "openalex.org"
            or parsed.query
            or parsed.fragment
            or match is None
        ):
            raise ResearchSourceUnavailableError(
                "OpenAlex returned a non-canonical work identifier."
            )
        return match.group(1).upper()


class OpenAcademicGateway:
    """Compose arXiv search with free OpenAlex DOI lookup and Crossref fallback."""

    def __init__(
        self,
        *,
        arxiv: ArxivAdapter | None = None,
        openalex: OpenAlexAdapter | None = None,
        crossref: CrossrefAdapter | None = None,
    ) -> None:
        """Allow adapter injection without changing the trust boundary."""
        self._arxiv = arxiv or ArxivAdapter()
        self._openalex = openalex or OpenAlexAdapter()
        if crossref is None:
            from .research_crossref import CrossrefAdapter

            crossref = CrossrefAdapter()
        self._crossref = crossref

    async def search(self, query: str, *, limit: int) -> tuple[ResearchPaper, ...]:
        """Search arXiv only; searches never auto-write candidates to the registry."""
        return await self._arxiv.search(query, limit=limit)

    async def resolve(self, identifier: PaperIdentifier) -> ResearchPaper:
        """Route identifiers to their fixed authoritative metadata adapter."""
        if identifier.kind is IdentifierKind.ARXIV:
            return await self._arxiv.resolve(identifier)
        try:
            return await self._openalex.resolve(identifier)
        except (ResearchSourceNotFoundError, ResearchSourceUnavailableError):
            return await self._crossref.resolve(identifier)


def __getattr__(name: str) -> object:
    """Lazily preserve the CrossrefAdapter import path on research_sources."""
    if name == "CrossrefAdapter":
        from .research_crossref import CrossrefAdapter

        return CrossrefAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
