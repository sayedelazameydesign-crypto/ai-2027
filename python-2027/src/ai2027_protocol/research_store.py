"""SQLite research registry with deduplication, search, curation, and audit chain.

Only records returned by the trusted source gateway should reach ``add_candidate``. The store
keeps the provider snapshot, CELIA subsystem curation, agent evaluation, human decision,
identifier aliases, and a chained audit event in one local transaction.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, cast

from kernel2027 import sha256_text as sha256_hex

from .research_contracts import (
    CeliaComponent,
    IdentifierKind,
    IntakeWave,
    PeerReviewStatus,
    ResearchClassification,
    ResearchCuration,
    ResearchEvaluation,
    ResearchPaper,
    ResearchRecord,
    ResearchStatus,
    TestEvidence,
    arxiv_base_id,
    parse_paper_identifier,
)
from .research_experiment_store import (
    experiment_results_schema,
    list_experiment_results,
    record_experiment_result,
)
from .research_ledger import ResearchAuditLedger
from .research_store_errors import (
    ResearchConflictError,
    ResearchIntegrityError,
    ResearchNotFoundError,
    ResearchTransitionError,
)
from .research_store_ops import (
    apply_candidate_refresh,
    insert_new_candidate,
    merge_existing_candidate,
)
from .research_store_query import (
    SCHEMA_SQL,
    SCHEMA_VERSION,
    build_audit_report,
    filter_and_sort_rows,
    normalized_text,
    record_from_row,
    topic_id_safe,
    utc_now_iso,
)
from .research_store_query import (
    serialize_store_json as canonical_json,
)

_SCHEMA_VERSION = SCHEMA_VERSION


class ResearchStore:
    """Local SQLite registry enforcing verified ingestion, deduplication, search, and audit."""

    def __init__(self, path: Path) -> None:
        """Create or open a private local registry database at ``path``."""
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = self._connect()
        try:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > _SCHEMA_VERSION:
                raise ResearchIntegrityError(
                    "Research database schema is newer than this application supports."
                )
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA_SQL)
            connection.executescript(experiment_results_schema())
            cols = {
                str(r["name"])
                for r in connection.execute("PRAGMA table_info(research_papers)").fetchall()
            }
            if "curation_json" not in cols:
                connection.execute("ALTER TABLE research_papers ADD COLUMN curation_json TEXT")
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            connection.commit()
        finally:
            connection.close()
        if os.name != "nt" and self.path.exists():
            self.path.chmod(0o600)

    def _connect(self) -> sqlite3.Connection:
        """Open a short-lived SQLite connection with bounded lock wait and FK checks."""
        connection = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @staticmethod
    def _aliases(paper: ResearchPaper) -> tuple[tuple[str, str], ...]:
        """Return identifier aliases in stable order for deduplication."""
        return tuple(
            sorted((identifier.kind.value, identifier.value) for identifier in paper.identifiers)
        )

    @staticmethod
    def _paper_json(paper: ResearchPaper) -> str:
        """Serialize all normalized verified metadata, including its digest."""
        return canonical_json(paper.model_dump(mode="json"))

    def _assert_integrity(self, connection: sqlite3.Connection) -> None:
        """Fail closed if the audit ledger and stored state differ."""
        ResearchAuditLedger.assert_valid(connection)

    def _append_event(
        self,
        connection: sqlite3.Connection,
        *,
        paper_key: str,
        event_type: str,
        actor: str,
        facts: dict[str, object],
    ) -> None:
        """Append an audited state snapshot inside the caller's transaction."""
        ResearchAuditLedger.append(
            connection,
            paper_key=paper_key,
            event_type=event_type,
            actor=actor,
            occurred_at=utc_now_iso(),
            facts=facts,
        )

    @staticmethod
    def _find_existing_key(
        connection: sqlite3.Connection, aliases: tuple[tuple[str, str], ...]
    ) -> set[str]:
        """Find papers already bound to any canonical DOI/arXiv alias."""
        matching_keys: set[str] = set()
        for kind, value in aliases:
            rows = connection.execute(
                "SELECT paper_key FROM research_identifiers WHERE kind = ? AND value = ?",
                (kind, value),
            ).fetchall()
            matching_keys.update(str(row["paper_key"]) for row in rows)
        return matching_keys

    @staticmethod
    def _load_row(connection: sqlite3.Connection, paper_key: str) -> sqlite3.Row:
        """Fetch one existing registry row or raise a typed not-found result."""
        row = connection.execute(
            "SELECT * FROM research_papers WHERE paper_key = ?", (paper_key,)
        ).fetchone()
        if row is None:
            raise ResearchNotFoundError("Verified paper is not in the local registry.")
        return cast(sqlite3.Row, row)

    def _record_for_identifier(
        self, connection: sqlite3.Connection, raw_identifier: str
    ) -> ResearchRecord:
        """Resolve a normalized alias to its independently validated paper record."""
        identifier = parse_paper_identifier(raw_identifier)
        lookup_value = (
            arxiv_base_id(identifier.value)
            if identifier.kind is IdentifierKind.ARXIV
            else identifier.value
        )
        row = connection.execute(
            "SELECT p.* FROM research_papers AS p JOIN research_identifiers AS i"
            " ON p.paper_key = i.paper_key WHERE i.kind = ? AND i.value = ?",
            (identifier.kind.value, lookup_value),
        ).fetchone()
        if row is None:
            raise ResearchNotFoundError("Verified paper is not in the local registry.")
        return record_from_row(row)

    def add_candidate(
        self,
        paper: ResearchPaper,
        *,
        topic_id: str,
        curation: ResearchCuration | None = None,
        actor: str = "agent",
    ) -> ResearchRecord:
        """Persist verified source metadata as a candidate and log provenance atomically."""
        if not topic_id_safe(topic_id):
            raise ValueError("topic_id must be a configured lower-case slug.")
        aliases = self._aliases(paper)
        if not aliases:
            raise ResearchIntegrityError("Verified paper has no DOI or arXiv alias.")
        paper_json = self._paper_json(paper)
        curation_json = (
            canonical_json(curation.model_dump(mode="json")) if curation is not None else None
        )
        now = utc_now_iso()
        conflict_message: str | None = None
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            matching_keys = self._find_existing_key(connection, aliases)
            if len(matching_keys) > 1:
                raise ResearchConflictError(
                    "DOI/arXiv aliases point to multiple records; manual review required."
                )
            if not matching_keys:
                insert_new_candidate(
                    connection,
                    paper=paper,
                    paper_json=paper_json,
                    aliases=aliases,
                    topic_id=topic_id,
                    curation_json=curation_json,
                    actor=actor,
                    now=now,
                )
                stored_key = paper.paper_key
            else:
                stored_key = next(iter(matching_keys))
                conflict_message = merge_existing_candidate(
                    connection,
                    row=self._load_row(connection, stored_key),
                    stored_key=stored_key,
                    paper=paper,
                    paper_json=paper_json,
                    aliases=aliases,
                    topic_id=topic_id,
                    curation_json=curation_json,
                    actor=actor,
                    now=now,
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        if conflict_message:
            raise ResearchConflictError(conflict_message)
        return self.get_by_key(stored_key)

    def refresh_candidate(
        self,
        paper: ResearchPaper,
        *,
        reason: str,
        topic_id: str | None = None,
        curation: ResearchCuration | None = None,
        actor: str = "human",
    ) -> ResearchRecord:
        """Explicitly update an existing paper snapshot after human-reviewed source revision."""
        clean_reason = reason.strip()
        if not 4 <= len(clean_reason) <= 500:
            raise ValueError("Refresh reason must be between 4 and 500 characters.")
        if topic_id is not None and not topic_id_safe(topic_id):
            raise ValueError("topic_id must be a configured lower-case slug.")
        aliases = self._aliases(paper)
        if not aliases:
            raise ResearchIntegrityError("Verified paper has no DOI or arXiv alias.")
        paper_json = self._paper_json(paper)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            matching_keys = self._find_existing_key(connection, aliases)
            if not matching_keys:
                raise ResearchNotFoundError("Verified paper is not in the local registry.")
            if len(matching_keys) > 1:
                raise ResearchConflictError(
                    "DOI/arXiv aliases point to multiple records; manual review required."
                )
            stored_key = next(iter(matching_keys))
            if paper.paper_key != stored_key:
                raise ResearchConflictError(
                    "Refreshed metadata must preserve the canonical paper_key."
                )
            apply_candidate_refresh(
                connection,
                row=self._load_row(connection, stored_key),
                stored_key=stored_key,
                paper=paper,
                paper_json=paper_json,
                aliases=aliases,
                topic_id=topic_id,
                curation=curation,
                clean_reason=clean_reason,
                actor=actor,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return self.get_by_key(stored_key)

    def save_curation(
        self,
        raw_identifier: str,
        curation: ResearchCuration,
        *,
        actor: str = "human",
    ) -> ResearchRecord:
        """Bind CELIA.SH component links, classification, and wave priority with audit logging."""
        curation_json = canonical_json(curation.model_dump(mode="json"))
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            current = self._record_for_identifier(connection, raw_identifier)
            now = utc_now_iso()
            connection.execute(
                "UPDATE research_papers SET curation_json = ?, updated_at = ? WHERE paper_key = ?",
                (curation_json, now, current.paper.paper_key),
            )
            self._append_event(
                connection,
                paper_key=current.paper.paper_key,
                event_type="curation_saved",
                actor=actor,
                facts={
                    "curation_sha256": sha256_hex(curation_json),
                    "classification": curation.classification.value,
                    "components": [comp.value for comp in curation.celia_components],
                    "intake_wave": curation.intake_wave.value,
                    "priority_rank": curation.priority_rank,
                },
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return self.get_by_key(current.paper.paper_key)

    def get(self, raw_identifier: str) -> ResearchRecord:
        """Read one paper by DOI/arXiv alias after checking the entire integrity chain."""
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            return self._record_for_identifier(connection, raw_identifier)
        finally:
            connection.close()

    def get_by_key(self, paper_key: str) -> ResearchRecord:
        """Read one paper by its internal stable key after integrity verification."""
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            return record_from_row(self._load_row(connection, paper_key))
        finally:
            connection.close()

    def list_records(
        self,
        *,
        status: ResearchStatus | None = None,
        limit: int = 100,
    ) -> tuple[ResearchRecord, ...]:
        """List newest records only when all registry and audit hashes verify."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM research_papers ORDER BY updated_at DESC, paper_key LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM research_papers WHERE status = ?"
                    " ORDER BY updated_at DESC, paper_key LIMIT ?",
                    (status.value, limit),
                ).fetchall()
            return tuple(record_from_row(row) for row in rows)
        finally:
            connection.close()

    def query_records(
        self,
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
        """Search and filter verified records across text, CELIA components, and taxonomy."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            rows = connection.execute(
                "SELECT * FROM research_papers ORDER BY updated_at DESC, paper_key"
            ).fetchall()
            return filter_and_sort_rows(
                rows,
                query=query,
                status=status,
                classification=classification,
                component=component,
                topic_id=topic_id,
                peer_review_status=peer_review_status,
                intake_wave=intake_wave,
                limit=limit,
            )
        finally:
            connection.close()

    def save_evaluation(
        self,
        raw_identifier: str,
        evaluation: ResearchEvaluation,
        *,
        actor: str = "agent",
    ) -> ResearchRecord:
        """Save an analysis only when each source quote occurs in the fetched title/abstract."""
        evaluation_json = canonical_json(evaluation.model_dump(mode="json"))
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            current = self._record_for_identifier(connection, raw_identifier)
            for evidence in evaluation.source_evidence:
                source_text = (
                    current.paper.title if evidence.field == "title" else current.paper.abstract
                )
                if normalized_text(evidence.quote) not in normalized_text(source_text):
                    raise ResearchIntegrityError(
                        "Evaluation quote does not occur in the verified source title/abstract."
                    )
            now = utc_now_iso()
            connection.execute(
                "UPDATE research_papers SET evaluation_json = ?, updated_at = ? "
                "WHERE paper_key = ?",
                (evaluation_json, now, current.paper.paper_key),
            )
            self._append_event(
                connection,
                paper_key=current.paper.paper_key,
                event_type="evaluation_saved",
                actor=actor,
                facts={
                    "evaluation_sha256": sha256_hex(evaluation_json),
                    "evidence_quote_count": len(evaluation.source_evidence),
                },
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return self.get_by_key(current.paper.paper_key)

    def decide(
        self,
        raw_identifier: str,
        *,
        status: ResearchStatus,
        reason: str | None = None,
        evidence: TestEvidence | None = None,
        actor: str = "human",
        proof: str | None = None,
    ) -> ResearchRecord:
        """Move a candidate to tested/rejected only with the required independent evidence.

        A human decision is a privileged write: ``actor="human"`` is never granted
        automatically. Callers acting on behalf of a human must supply a non-empty
        ``proof`` token, so an unauthenticated or proxied request cannot mint a
        "human" decision into the tamper-evident audit chain.
        """
        try:
            status = ResearchStatus(status)
        except ValueError as exc:
            raise ResearchTransitionError("Decision status must be tested or rejected.") from exc
        if status is ResearchStatus.CANDIDATE:
            raise ResearchTransitionError("A decision must be tested or rejected, not candidate.")
        if actor == "human" and not (proof and proof.strip()):
            raise ResearchTransitionError("A human decision requires an authenticated proof token.")
        if status is ResearchStatus.TESTED:
            if evidence is None or not evidence.gates.all_passed:
                raise ResearchTransitionError(
                    "Tested requires all four verification gates to pass."
                )
            if reason is not None:
                raise ResearchTransitionError("Tested decisions cannot carry a rejection reason.")
        elif status is ResearchStatus.REJECTED:
            if evidence is not None or reason is None or not reason.strip():
                raise ResearchTransitionError("Rejected requires a reason and no test evidence.")
            reason = reason.strip()
            if len(reason) > 1000:
                raise ResearchTransitionError("Rejection reason must not exceed 1000 characters.")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            current = self._record_for_identifier(connection, raw_identifier)
            if current.status is not ResearchStatus.CANDIDATE:
                raise ResearchTransitionError(
                    "Only candidate papers may receive a terminal decision."
                )
            now = utc_now_iso()
            evidence_json = (
                canonical_json(evidence.model_dump(mode="json")) if evidence is not None else None
            )
            connection.execute(
                "UPDATE research_papers SET status = ?, decision_reason = ?, "
                "test_evidence_json = ?, updated_at = ? WHERE paper_key = ?",
                (status.value, reason, evidence_json, now, current.paper.paper_key),
            )
            self._append_event(
                connection,
                paper_key=current.paper.paper_key,
                event_type="status_decided",
                actor=actor,
                facts={
                    "from": current.status.value,
                    "to": status.value,
                    "reason": reason,
                    "test_evidence_sha256": sha256_hex(evidence_json) if evidence_json else None,
                },
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return self.get_by_key(current.paper.paper_key)

    def record_experiment_result(
        self, raw_identifier: str, evidence: TestEvidence, *, actor: str = "agent"
    ) -> int:
        """Persist every result (incl. failures) durably; ``tested`` needs :meth:`decide`."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            self._assert_integrity(connection)
            paper_key = self._record_for_identifier(connection, raw_identifier).paper.paper_key
            result_id = record_experiment_result(connection, paper_key, evidence, actor)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return result_id

    def list_experiment_results(
        self, raw_identifier: str, *, limit: int = 50
    ) -> tuple[dict[str, Any], ...]:
        """Return durable, auditable experiment results for a paper."""
        if not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            paper_key = self._record_for_identifier(connection, raw_identifier).paper.paper_key
            return list_experiment_results(connection, paper_key, limit=limit)
        finally:
            connection.close()

    def audit_report(self, *, limit: int = 200) -> dict[str, Any]:
        """Verify the full local chain and return a bounded tail for human review."""
        if not 1 <= limit <= 1000:
            raise ValueError("audit limit must be between 1 and 1000.")
        connection = self._connect()
        try:
            self._assert_integrity(connection)
            return build_audit_report(connection, limit=limit)
        finally:
            connection.close()
