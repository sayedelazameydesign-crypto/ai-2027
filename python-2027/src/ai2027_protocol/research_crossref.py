"""Fixed-host Crossref DOI fallback adapter with bounded HTTPS and strict date checks."""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, date, datetime

import httpx

from .research_contracts import (
    IdentifierKind,
    PaperIdentifier,
    PeerReviewStatus,
    ResearchInputError,
    ResearchPaper,
    ResearchSource,
    ResearchSourceNotFoundError,
    ResearchSourceUnavailableError,
    _clean_text,
    normalize_doi,
)
from .research_sources import CROSSREF_API_URL, _get_bounded

_XML_TAG = re.compile(r"<[^>]+>")


def _strip_jats(raw: object) -> str:
    """Strip bounded JATS/XML tags from Crossref abstracts without executing markup."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    if len(raw) > 64_000:
        raise ResearchSourceUnavailableError("Crossref returned an oversized abstract field.")
    unescaped = html.unescape(_XML_TAG.sub(" ", raw))
    return _clean_text(unescaped)[:16_000]


def _extract_complete_date(item: dict[str, object]) -> date:
    """Require an explicit [year, month, day] date tuple from Crossref metadata."""
    for field in ("published-print", "published-online", "published", "issued"):
        block = item.get(field)
        if not isinstance(block, dict):
            continue
        parts_outer = block.get("date-parts")
        if not isinstance(parts_outer, list) or not parts_outer:
            continue
        parts = parts_outer[0]
        if (
            isinstance(parts, list)
            and len(parts) >= 3
            and all(isinstance(x, int) and not isinstance(x, bool) for x in parts[:3])
        ):
            try:
                return date(parts[0], parts[1], parts[2])
            except ValueError as exc:
                raise ResearchSourceUnavailableError(
                    "Crossref returned an invalid calendar date."
                ) from exc
    raise ResearchSourceUnavailableError("Crossref record lacks a complete publication date.")


def _extract_authors(raw: object) -> tuple[str, ...]:
    """Read bounded Crossref author records into canonical display strings."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > 50:
        raise ResearchSourceUnavailableError("Crossref returned invalid author metadata.")
    authors: list[str] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ResearchSourceUnavailableError("Crossref returned malformed author metadata.")
        given = entry.get("given")
        family = entry.get("family")
        literal = entry.get("name")
        if isinstance(given, str) and isinstance(family, str):
            full = _clean_text(f"{given} {family}")
        elif isinstance(family, str):
            full = _clean_text(family)
        elif isinstance(literal, str):
            full = _clean_text(literal)
        else:
            continue
        if full:
            authors.append(full)
    return tuple(authors)


def _extract_license(raw: object) -> str | None:
    """Read the first Crossref-reported license URL as bounded metadata only."""
    if not isinstance(raw, list) or not raw:
        return None
    first = raw[0]
    if not isinstance(first, dict):
        return None
    url = first.get("URL")
    if isinstance(url, str) and 1 <= len(url.strip()) <= 200:
        return url.strip()
    return None


def _peer_review_status(item: dict[str, object]) -> PeerReviewStatus:
    """Infer peer-review state conservatively from Crossref work type."""
    work_type = item.get("type")
    if work_type in {"journal-article", "proceedings-article", "book-chapter"}:
        return PeerReviewStatus.PEER_REVIEWED
    if work_type == "posted-content":
        return PeerReviewStatus.PREPRINT
    return PeerReviewStatus.UNVERIFIED


class CrossrefAdapter:
    """Read-only DOI fallback resolver using the fixed public Crossref works API."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Accept an optional mock transport for hermetic offline testing."""
        self._transport = transport

    async def resolve(self, identifier: PaperIdentifier) -> ResearchPaper:
        """Resolve one canonical DOI through Crossref and verify exact identifier parity."""
        if identifier.kind is not IdentifierKind.DOI:
            raise ResearchInputError("Crossref resolver requires a DOI.")
        body = await _get_bounded(
            CROSSREF_API_URL,
            params={"filter": f"doi:{identifier.value}", "rows": "2"},
            transport=self._transport,
        )
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ResearchSourceUnavailableError(
                "Crossref returned malformed JSON metadata."
            ) from exc
        message = payload.get("message") if isinstance(payload, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            raise ResearchSourceUnavailableError(
                "Crossref response did not match the works schema."
            )
        matches = [
            item
            for item in items
            if isinstance(item, dict)
            and isinstance(item.get("DOI"), str)
            and self._same_doi(item["DOI"], identifier.value)
        ]
        if not matches:
            raise ResearchSourceNotFoundError("Crossref has no work matching that exact DOI.")
        if len(matches) != 1:
            raise ResearchSourceUnavailableError(
                "Crossref returned ambiguous records for this DOI."
            )
        item = matches[0]
        titles = item.get("title")
        if not isinstance(titles, list) or not titles or not isinstance(titles[0], str):
            raise ResearchSourceUnavailableError("Crossref record is missing a title.")
        title = _clean_text(titles[0])
        published = _extract_complete_date(item)
        authors = _extract_authors(item.get("author"))
        abstract = _strip_jats(item.get("abstract"))
        containers = item.get("container-title")
        venue = (
            _clean_text(containers[0])[:500]
            if isinstance(containers, list) and containers and isinstance(containers[0], str)
            else ""
        )
        license_value = _extract_license(item.get("license"))
        review_status = _peer_review_status(item)
        fields = ["title", "published_at", "doi"]
        if authors:
            fields.append("authors")
        if abstract:
            fields.append("abstract")
        if venue:
            fields.append("venue")
        if license_value:
            fields.append("license")
        if review_status is not PeerReviewStatus.UNVERIFIED:
            fields.append("peer_review_status")
        try:
            return ResearchPaper.from_verified_source(
                paper_key=f"doi:{identifier.value}",
                source=ResearchSource.CROSSREF,
                source_id=identifier.value,
                arxiv_id=None,
                doi=identifier.value,
                title=title,
                abstract=abstract,
                published_at=published,
                categories=(),
                authors=authors,
                source_url=f"https://doi.org/{identifier.value}",
                fetched_at=datetime.now(UTC),
                publication_year=published.year,
                venue=venue,
                peer_review_status=review_status,
                license=license_value,
                field_provenance={field: ResearchSource.CROSSREF for field in fields},
            )
        except ValueError as exc:
            raise ResearchSourceUnavailableError(
                "Crossref record failed metadata validation."
            ) from exc

    @staticmethod
    def _same_doi(raw: str, expected: str) -> bool:
        """Compare a Crossref DOI string against the requested normalized DOI."""
        try:
            return normalize_doi(raw) == expected
        except ResearchInputError:
            return False
