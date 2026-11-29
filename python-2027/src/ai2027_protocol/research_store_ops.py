"""Transactional SQLite write helpers for candidate ingest, merge, and refresh."""

from __future__ import annotations

import json
import sqlite3

from kernel2027 import sha256_text as sha256_hex

from .research_contracts import ResearchCuration, ResearchPaper
from .research_ledger import ResearchAuditLedger
from .research_store_errors import ResearchIntegrityError
from .research_store_query import (
    normalized_text,
    record_from_row,
    utc_now_iso,
)
from .research_store_query import (
    serialize_store_json as canonical_json,
)


def source_content_digest(paper_json: str) -> str:
    """Compare source facts while excluding timestamps and their derived metadata hash."""
    payload = json.loads(paper_json)
    if not isinstance(payload, dict):
        raise ResearchIntegrityError("Research source snapshot is not a JSON object.")
    for field in ("fetched_at", "last_verified_at", "metadata_sha256"):
        payload.pop(field, None)
    return sha256_hex(canonical_json(payload))


def insert_new_candidate(
    connection: sqlite3.Connection,
    *,
    paper: ResearchPaper,
    paper_json: str,
    aliases: tuple[tuple[str, str], ...],
    topic_id: str,
    curation_json: str | None,
    actor: str,
    now: str,
) -> None:
    """Insert a brand-new paper row, identifier aliases, source check, and audit event."""
    connection.execute(
        "INSERT INTO research_papers"
        " (paper_key, paper_json, topics_json, curation_json, status,"
        " evaluation_json, decision_reason, test_evidence_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'candidate', NULL, NULL, NULL, ?, ?)",
        (paper.paper_key, paper_json, canonical_json([topic_id]), curation_json, now, now),
    )
    for kind, value in aliases:
        connection.execute(
            "INSERT INTO research_identifiers (kind, value, paper_key) VALUES (?, ?, ?)",
            (kind, value, paper.paper_key),
        )
    check_digest = sha256_hex(paper_json)
    connection.execute(
        "INSERT INTO research_source_checks"
        " (paper_key, source, source_id, paper_json, paper_digest, checked_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (paper.paper_key, paper.source.value, paper.source_id, paper_json, check_digest, now),
    )
    ResearchAuditLedger.append(
        connection,
        paper_key=paper.paper_key,
        event_type="paper_ingested",
        actor=actor,
        occurred_at=utc_now_iso(),
        facts={
            "source": paper.source.value,
            "source_id": paper.source_id,
            "identifiers": [f"{kind}:{value}" for kind, value in aliases],
            "topic_id": topic_id,
            "metadata_sha256": paper.metadata_sha256,
            "fetched_at": paper.fetched_at.isoformat(),
        },
    )


def merge_existing_candidate(
    connection: sqlite3.Connection,
    *,
    row: sqlite3.Row,
    stored_key: str,
    paper: ResearchPaper,
    paper_json: str,
    aliases: tuple[tuple[str, str], ...],
    topic_id: str,
    curation_json: str | None,
    actor: str,
    now: str,
) -> str | None:
    """Re-verify or cross-check an already-ingested paper, or record a metadata conflict."""
    existing = record_from_row(row)
    conflict_message: str | None = None
    if (
        normalized_text(existing.paper.title) != normalized_text(paper.title)
        or existing.paper.published_at != paper.published_at
    ):
        conflict_message = (
            "Source title/date conflicts with the existing DOI/arXiv record; "
            "candidate was not overwritten."
        )
    else:
        checked = connection.execute(
            "SELECT paper_digest, paper_json FROM research_source_checks"
            " WHERE paper_key = ? AND source = ? AND source_id = ?",
            (stored_key, paper.source.value, paper.source_id),
        ).fetchone()
        incoming_digest = sha256_hex(paper_json)
        if checked is not None and source_content_digest(
            checked["paper_json"]
        ) != source_content_digest(paper_json):
            conflict_message = (
                "The same source identifier returned changed metadata; "
                "refresh requires explicit review."
            )
        else:
            if checked is None:
                connection.execute(
                    "INSERT INTO research_source_checks"
                    " (paper_key, source, source_id, paper_json, paper_digest, checked_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        stored_key,
                        paper.source.value,
                        paper.source_id,
                        paper_json,
                        incoming_digest,
                        now,
                    ),
                )
            else:
                connection.execute(
                    "UPDATE research_source_checks SET paper_json = ?, paper_digest = ?,"
                    " checked_at = ? WHERE paper_key = ? AND source = ? AND source_id = ?",
                    (
                        paper_json,
                        incoming_digest,
                        now,
                        stored_key,
                        paper.source.value,
                        paper.source_id,
                    ),
                )
                if paper.paper_key == stored_key:
                    connection.execute(
                        "UPDATE research_papers SET paper_json = ?, updated_at = ?"
                        " WHERE paper_key = ?",
                        (paper_json, now, stored_key),
                    )
            for kind, value in aliases:
                connection.execute(
                    "INSERT OR IGNORE INTO research_identifiers"
                    " (kind, value, paper_key) VALUES (?, ?, ?)",
                    (kind, value, stored_key),
                )
            topics = set(json.loads(row["topics_json"]))
            topics.add(topic_id)
            next_curation = curation_json if curation_json is not None else row["curation_json"]
            connection.execute(
                "UPDATE research_papers SET topics_json = ?, curation_json = ?,"
                " updated_at = ? WHERE paper_key = ?",
                (canonical_json(sorted(topics)), next_curation, now, stored_key),
            )
            ResearchAuditLedger.append(
                connection,
                paper_key=stored_key,
                event_type="source_crosscheck_added" if checked is None else "paper_reverified",
                actor=actor,
                occurred_at=utc_now_iso(),
                facts={
                    "source": paper.source.value,
                    "source_id": paper.source_id,
                    "metadata_sha256": paper.metadata_sha256,
                    "topic_id": topic_id,
                    "fetched_at": paper.fetched_at.isoformat(),
                },
            )
    if conflict_message:
        ResearchAuditLedger.append(
            connection,
            paper_key=stored_key,
            event_type="source_metadata_conflict",
            actor="system",
            occurred_at=utc_now_iso(),
            facts={
                "source": paper.source.value,
                "source_id": paper.source_id,
                "incoming_metadata_sha256": paper.metadata_sha256,
                "reason": conflict_message,
            },
        )
    return conflict_message


def apply_candidate_refresh(
    connection: sqlite3.Connection,
    *,
    row: sqlite3.Row,
    stored_key: str,
    paper: ResearchPaper,
    paper_json: str,
    aliases: tuple[tuple[str, str], ...],
    topic_id: str | None,
    curation: ResearchCuration | None,
    clean_reason: str,
    actor: str,
) -> None:
    """Apply an explicit human-reviewed metadata update inside a transaction."""
    previous = record_from_row(row)
    topics = set(json.loads(row["topics_json"]))
    if topic_id is not None:
        topics.add(topic_id)
    next_curation = (
        canonical_json(curation.model_dump(mode="json"))
        if curation is not None
        else row["curation_json"]
    )
    now = utc_now_iso()
    incoming_digest = sha256_hex(paper_json)
    connection.execute(
        "UPDATE research_papers SET paper_json = ?, topics_json = ?,"
        " curation_json = ?, updated_at = ? WHERE paper_key = ?",
        (paper_json, canonical_json(sorted(topics)), next_curation, now, stored_key),
    )
    connection.execute(
        "INSERT INTO research_source_checks"
        " (paper_key, source, source_id, paper_json, paper_digest, checked_at)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(paper_key, source, source_id) DO UPDATE SET"
        " paper_json = excluded.paper_json,"
        " paper_digest = excluded.paper_digest,"
        " checked_at = excluded.checked_at",
        (stored_key, paper.source.value, paper.source_id, paper_json, incoming_digest, now),
    )
    for kind, value in aliases:
        connection.execute(
            "INSERT OR IGNORE INTO research_identifiers (kind, value, paper_key) VALUES (?, ?, ?)",
            (kind, value, stored_key),
        )
    ResearchAuditLedger.append(
        connection,
        paper_key=stored_key,
        event_type="paper_metadata_updated",
        actor=actor,
        occurred_at=utc_now_iso(),
        facts={
            "previous_metadata_sha256": previous.paper.metadata_sha256,
            "metadata_sha256": paper.metadata_sha256,
            "source": paper.source.value,
            "source_id": paper.source_id,
            "reason": clean_reason,
        },
    )
