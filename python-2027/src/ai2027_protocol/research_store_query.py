"""Schema, row deserialization, and multi-facet search helpers for ResearchStore."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from kernel2027 import canonical_json as _kernel_canonical_json

from .research_contracts import (
    CeliaComponent,
    IntakeWave,
    PeerReviewStatus,
    ResearchClassification,
    ResearchCuration,
    ResearchEvaluation,
    ResearchPaper,
    ResearchRecord,
    ResearchStatus,
    TestEvidence,
)
from .research_store_errors import ResearchIntegrityError

ZERO_HASH = "0" * 64
SCHEMA_VERSION = 2
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_papers (
    paper_key TEXT PRIMARY KEY,
    paper_json TEXT NOT NULL,
    topics_json TEXT NOT NULL,
    curation_json TEXT,
    status TEXT NOT NULL CHECK (status IN ('candidate', 'tested', 'rejected')),
    evaluation_json TEXT,
    decision_reason TEXT,
    test_evidence_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_identifiers (
    kind TEXT NOT NULL CHECK (kind IN ('arxiv', 'doi')),
    value TEXT NOT NULL,
    paper_key TEXT NOT NULL REFERENCES research_papers(paper_key) ON DELETE CASCADE,
    PRIMARY KEY (kind, value)
);
CREATE INDEX IF NOT EXISTS research_identifiers_by_paper
    ON research_identifiers (paper_key);
CREATE TABLE IF NOT EXISTS research_source_checks (
    paper_key TEXT NOT NULL REFERENCES research_papers(paper_key) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    paper_json TEXT NOT NULL,
    paper_digest TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (paper_key, source, source_id)
);
CREATE TABLE IF NOT EXISTS research_audit (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_key TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    details_json TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    event_hash TEXT NOT NULL
);
"""


def serialize_store_json(value: object) -> str:
    """Serialize data deterministically via kernel2027 for local storage."""
    try:
        return _kernel_canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise ResearchIntegrityError(
            "Research record contains a non-canonical JSON value."
        ) from exc


def utc_now_iso() -> str:
    """Return an explicit UTC timestamp for the local audit ledger."""
    return datetime.now(UTC).isoformat()


def normalized_text(value: str) -> str:
    """Normalize whitespace and case for exact source title and search comparisons."""
    return " ".join(value.split()).casefold()


def topic_id_safe(value: str) -> bool:
    """Keep storage topic IDs aligned with the loader's slug contract."""
    return re.fullmatch(r"[a-z][a-z0-9-]{1,48}", value) is not None


def searchable_blob(record: ResearchRecord) -> str:
    """Build a normalized haystack for multi-token local registry search."""
    parts = [
        record.paper.paper_key,
        record.paper.title,
        record.paper.abstract,
        record.paper.venue,
        record.paper.arxiv_id or "",
        record.paper.doi or "",
        record.paper.peer_review_status.value,
        *record.paper.authors,
        *record.topics,
    ]
    if record.curation is not None:
        parts.append(record.curation.short_name)
        parts.append(record.curation.classification.value)
        parts.append(record.curation.intake_wave.value)
        parts.extend(comp.value for comp in record.curation.celia_components)
    return normalized_text(" ".join(parts))


def record_from_row(row: sqlite3.Row) -> ResearchRecord:
    """Rehydrate and validate the current public state from a SQLite row."""
    try:
        paper = ResearchPaper.model_validate_json(row["paper_json"])
        topics_raw = json.loads(row["topics_json"])
        if not isinstance(topics_raw, list) or not all(
            isinstance(item, str) for item in topics_raw
        ):
            raise ValueError("topics are not a string list")
        curation = (
            ResearchCuration.model_validate_json(row["curation_json"])
            if "curation_json" in row.keys() and row["curation_json"] is not None
            else None
        )
        evaluation = (
            ResearchEvaluation.model_validate_json(row["evaluation_json"])
            if row["evaluation_json"] is not None
            else None
        )
        evidence = (
            TestEvidence.model_validate_json(row["test_evidence_json"])
            if row["test_evidence_json"] is not None
            else None
        )
        return ResearchRecord(
            paper=paper,
            topics=tuple(topics_raw),
            curation=curation,
            status=ResearchStatus(row["status"]),
            evaluation=evaluation,
            decision_reason=row["decision_reason"],
            test_evidence=evidence,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ResearchIntegrityError("Stored research record failed schema validation.") from exc


def filter_and_sort_rows(
    rows: list[sqlite3.Row],
    *,
    query: str | None = None,
    status: ResearchStatus | None = None,
    classification: ResearchClassification | None = None,
    component: CeliaComponent | None = None,
    topic_id: str | None = None,
    peer_review_status: PeerReviewStatus | None = None,
    intake_wave: IntakeWave | None = None,
    limit: int = 100,
) -> tuple[ResearchRecord, ...]:
    """Filter validated records across all supported facets and sort by wave priority."""
    tokens = tuple(normalized_text(query).split()) if query and query.strip() else ()
    matched: list[ResearchRecord] = []
    for row in rows:
        record = record_from_row(row)
        if status is not None and record.status is not status:
            continue
        if peer_review_status is not None and (
            record.paper.peer_review_status is not peer_review_status
        ):
            continue
        if topic_id is not None and topic_id not in record.topics:
            continue
        if classification is not None and (
            record.curation is None or record.curation.classification is not classification
        ):
            continue
        if component is not None and (
            record.curation is None or component not in record.curation.celia_components
        ):
            continue
        if intake_wave is not None and (
            record.curation is None or record.curation.intake_wave is not intake_wave
        ):
            continue
        if tokens:
            haystack = searchable_blob(record)
            if any(token not in haystack for token in tokens):
                continue
        matched.append(record)
    matched.sort(
        key=lambda rec: (
            rec.curation.priority_rank
            if rec.curation is not None and rec.curation.priority_rank is not None
            else 10_000,
            -rec.updated_at.timestamp(),
            rec.paper.paper_key,
        )
    )
    return tuple(matched[:limit])


def build_audit_report(connection: sqlite3.Connection, *, limit: int) -> dict[str, Any]:
    """Assemble a bounded audit-chain report from an already-verified connection."""
    rows = connection.execute(
        "SELECT * FROM research_audit ORDER BY event_id DESC LIMIT ?", (limit,)
    ).fetchall()
    events = [
        {
            "event_id": int(row["event_id"]),
            "paper_key": str(row["paper_key"]),
            "event_type": str(row["event_type"]),
            "actor": str(row["actor"]),
            "occurred_at": str(row["occurred_at"]),
            "details": json.loads(row["details_json"]),
            "previous_hash": str(row["previous_hash"]),
            "event_hash": str(row["event_hash"]),
        }
        for row in reversed(rows)
    ]
    head = connection.execute(
        "SELECT event_hash FROM research_audit ORDER BY event_id DESC LIMIT 1"
    ).fetchone()
    return {
        "integrity_valid": True,
        "event_count": int(connection.execute("SELECT COUNT(*) FROM research_audit").fetchone()[0]),
        "head_hash": str(head["event_hash"]) if head is not None else ZERO_HASH,
        "events": events,
    }
