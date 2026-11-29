"""Stage-2 CELIA Academy Knowledge Store: persistent SQLite progression & curriculum."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from .academy_connector import ALLOWED_ACADEMY_KINDS, normalize_academy_url
from .celia_memory import CeliaMemoryStore
from .contracts import StrictModel
from .security import SecurityValidationError, redact_secrets


class LearningStatus(StrEnum):
    """Strict 6-stage learning progression gate from discovery to verified adoption."""

    DISCOVERED = "discovered"
    READ = "read"
    UNDERSTOOD = "understood"
    PRACTICED = "practiced"
    VERIFIED = "verified"
    ADOPTED = "adopted"


_STATUS_ORDER: dict[LearningStatus, int] = {
    LearningStatus.DISCOVERED: 0,
    LearningStatus.READ: 1,
    LearningStatus.UNDERSTOOD: 2,
    LearningStatus.PRACTICED: 3,
    LearningStatus.VERIFIED: 4,
    LearningStatus.ADOPTED: 5,
}

_SHA256_HEX_LEN = 64


class CurriculumTrack(StrictModel):
    """One level of the recommended 5-stage AI-2027 × Claude Academy curriculum."""

    level: int = Field(ge=1, le=5)
    title_en: str
    title_ar: str
    lessons_count: int = Field(ge=0)
    duration_hint_ar: str
    url: str
    focus_ar: str


ACADEMY_CURRICULUM: tuple[CurriculumTrack, ...] = (
    CurriculumTrack(
        level=1,
        title_en="Introduction to Model Context Protocol",
        title_ar="المستوى الأول: بناء MCP الأساسي",
        lessons_count=10,
        duration_hint_ar="ساعة تقريباً",
        url="https://academy.claude.com/courses/introduction-to-model-context-protocol",
        focus_ar="بناء MCP Clients وServers وفهم الأدوات والموارد والاتصال بين الأنظمة.",
    ),
    CurriculumTrack(
        level=2,
        title_en="Model Context Protocol: Advanced Topics",
        title_ar="المستوى الثاني: MCP المتقدم",
        lessons_count=11,
        duration_hint_ar="ساعة ونصف تقريباً",
        url="https://academy.claude.com/courses/model-context-protocol-advanced-topics",
        focus_ar="Sampling والإشعارات وRoots والاتصالات واعتبارات الإنتاج.",
    ),
    CurriculumTrack(
        level=3,
        title_en="Introduction to Agent Skills",
        title_ar="المستوى الثالث: Agent Skills",
        lessons_count=6,
        duration_hint_ar="ساعة تقريباً",
        url="https://academy.claude.com/courses/introduction-to-agent-skills",
        focus_ar="بناء المهارات المتخصصة وملفات SKILL.md والتوزيع واختبار المهارات.",
    ),
    CurriculumTrack(
        level=4,
        title_en="Claude Code 101",
        title_ar="المستوى الرابع: Claude Code 101",
        lessons_count=12,
        duration_hint_ar="ساعة ونصف تقريباً",
        url="https://academy.claude.com/en/courses/claude-code-101",
        focus_ar="دورة حياة وكيل البرمجة Explore → Plan → Code → Commit والذاكرة وMCP.",
    ),
    CurriculumTrack(
        level=5,
        title_en="Agent Evaluation & Verification (Evals)",
        title_ar="المستوى الخامس: التقييم والاختبار (Evals)",
        lessons_count=8,
        duration_hint_ar="مستمر حسب القدرة",
        url="https://academy.claude.com/courses",
        focus_ar="منهجية Evals وقياس جودة استجابات الوكلاء قبل اعتماد قدراتهم.",
    ),
)


class AcademyExperimentEvidence(StrictModel):
    """Sandbox test proof required before a knowledge record reaches VERIFIED."""

    experiment_id: str = Field(min_length=4, max_length=64)
    sandbox_summary: str = Field(min_length=4, max_length=600)
    test_passed: bool
    evidence_sha256: str = Field(min_length=64, max_length=64)
    recorded_at: str
    improvement_proposal: str = ""

    @field_validator("evidence_sha256")
    @classmethod
    def _check_hex(cls, value: str) -> str:
        clean = value.strip().lower()
        if len(clean) != _SHA256_HEX_LEN or any(c not in "0123456789abcdef" for c in clean):
            raise ValueError("evidence_sha256 must be a 64-char lowercase hex SHA-256 digest.")
        return clean


class AcademyKnowledgeRecord(StrictModel):
    """Structured CELIA Memory knowledge record with SHA-256 provenance and Arabic summary."""

    record_id: str
    source: Literal["Claude Academy"] = "Claude Academy"
    title: str
    source_url: str
    content_type: Literal["course", "lesson", "tutorial", "use_case"] = "course"
    product: str = "MCP"
    language: Literal["en"] = "en"
    retrieved_at: str
    content_sha256: str = Field(min_length=64, max_length=64)
    summary_ar: str = ""
    learning_notes: str = ""
    learning_status: LearningStatus = LearningStatus.DISCOVERED
    verified: bool = False
    experiment: AcademyExperimentEvidence | None = None
    proposal_ref: str | None = None


_ACADEMY_SQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS academy_knowledge (
    record_id        TEXT PRIMARY KEY,
    source           TEXT NOT NULL,
    title            TEXT NOT NULL,
    source_url       TEXT NOT NULL UNIQUE,
    content_type     TEXT NOT NULL,
    product          TEXT NOT NULL,
    language         TEXT NOT NULL,
    retrieved_at     TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,
    summary_ar       TEXT NOT NULL,
    learning_notes   TEXT NOT NULL,
    learning_status  TEXT NOT NULL,
    verified         INTEGER NOT NULL DEFAULT 0,
    experiment_json  TEXT,
    proposal_ref     TEXT
);
CREATE INDEX IF NOT EXISTS idx_academy_status ON academy_knowledge(learning_status);
"""


def _record_id_for_url(canonical_url: str) -> str:
    return "acad_" + hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:16]


class CeliaAcademyKnowledgeStore:
    """Persistent SQLite store enforcing CELIA's 6-stage learning progression gate."""

    def __init__(self, db_path: Path, *, rag_store: CeliaMemoryStore | None = None) -> None:
        """Bind the knowledge store to ``db_path`` (survives restarts; $0 local SQLite)."""
        self._db_path = db_path.resolve()
        self._rag_store = rag_store
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(_ACADEMY_SQL_SCHEMA)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> AcademyKnowledgeRecord:
        exp_raw = row["experiment_json"]
        exp = (
            AcademyExperimentEvidence.model_validate(json.loads(exp_raw))
            if isinstance(exp_raw, str) and exp_raw
            else None
        )
        ctype = str(row["content_type"])
        return AcademyKnowledgeRecord(
            record_id=str(row["record_id"]),
            title=str(row["title"]),
            source_url=str(row["source_url"]),
            content_type=ctype if ctype in ALLOWED_ACADEMY_KINDS else "course",  # type: ignore[arg-type]
            product=str(row["product"]),
            retrieved_at=str(row["retrieved_at"]),
            content_sha256=str(row["content_sha256"]),
            summary_ar=str(row["summary_ar"]),
            learning_notes=str(row["learning_notes"]),
            learning_status=LearningStatus(str(row["learning_status"])),
            verified=bool(row["verified"]),
            experiment=exp,
            proposal_ref=row["proposal_ref"],
        )

    async def upsert_knowledge(
        self,
        *,
        title: str,
        source_url: str,
        content_type: str = "course",
        product: str = "MCP",
        content_sha256: str,
        summary_ar: str = "",
        learning_notes: str = "",
        target_status: LearningStatus = LearningStatus.DISCOVERED,
    ) -> AcademyKnowledgeRecord:
        """Insert or update an Academy record without allowing unverified jumps."""
        if target_status in (LearningStatus.VERIFIED, LearningStatus.ADOPTED):
            raise SecurityValidationError(
                "Reading or summarizing alone cannot mark a topic VERIFIED or ADOPTED; "
                "run record_experiment() with passing sandbox evidence first."
            )
        canonical_url = normalize_academy_url(source_url)
        clean_type = content_type.strip().lower()
        if clean_type not in ALLOWED_ACADEMY_KINDS:
            clean_type = "course"
        digest = (
            content_sha256.strip().lower()
            if len(content_sha256.strip()) == _SHA256_HEX_LEN
            else hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
        )
        rec_id = _record_id_for_url(canonical_url)
        now_iso = datetime.now(UTC).isoformat()

        def _write() -> AcademyKnowledgeRecord:
            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if existing is not None:
                    prev = self._row_to_record(existing)
                    effective_status = (
                        prev.learning_status
                        if _STATUS_ORDER[prev.learning_status] > _STATUS_ORDER[target_status]
                        else target_status
                    )
                    merged_summary = redact_secrets(summary_ar.strip()) or prev.summary_ar
                    merged_notes = redact_secrets(learning_notes.strip()) or prev.learning_notes
                    conn.execute(
                        """UPDATE academy_knowledge
                           SET title=?, content_type=?, product=?, retrieved_at=?,
                               content_sha256=?, summary_ar=?, learning_notes=?, learning_status=?
                           WHERE record_id=?""",
                        (
                            redact_secrets(title.strip())[:240] or prev.title,
                            clean_type,
                            redact_secrets(product.strip())[:80] or prev.product,
                            now_iso,
                            digest,
                            merged_summary[:4000],
                            merged_notes[:4000],
                            effective_status.value,
                            rec_id,
                        ),
                    )
                else:
                    conn.execute(
                        """INSERT INTO academy_knowledge
                           (record_id,source,title,source_url,content_type,product,language,
                            retrieved_at,content_sha256,summary_ar,learning_notes,learning_status,
                            verified,experiment_json,proposal_ref)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,NULL,NULL)""",
                        (
                            rec_id,
                            "Claude Academy",
                            redact_secrets(title.strip())[:240] or "Claude Academy",
                            canonical_url,
                            clean_type,
                            redact_secrets(product.strip())[:80] or "MCP",
                            "en",
                            now_iso,
                            digest,
                            redact_secrets(summary_ar.strip())[:4000],
                            redact_secrets(learning_notes.strip())[:4000],
                            target_status.value,
                        ),
                    )
                saved = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if saved is None:  # pragma: no cover
                    raise RuntimeError("Failed to persist Academy knowledge record.")
                return self._row_to_record(saved)

        record = await asyncio.to_thread(_write)
        if self._rag_store is not None and record.summary_ar:
            note_dir = self._db_path.parent / "academy_notes"
            note_dir.mkdir(parents=True, exist_ok=True)
            note_file = note_dir / f"{record.record_id}.md"
            md = (
                f"# {record.title}\n\n"
                f"- Source: {record.source_url}\n"
                f"- Product: {record.product} ({record.content_type})\n"
                f"- Status: {record.learning_status.value}\n"
                f"- SHA-256: {record.content_sha256}\n\n"
                f"## الملخص العربي\n{record.summary_ar}\n"
            )
            await asyncio.to_thread(note_file.write_text, md, "utf-8")
            await self._rag_store.index_paths(
                self._db_path.parent, ("academy_notes",), max_files=64
            )
        return record

    async def record_experiment(
        self,
        source_url: str,
        *,
        experiment_id: str,
        sandbox_summary: str,
        test_passed: bool,
        evidence_sha256: str,
        improvement_proposal: str = "",
    ) -> AcademyKnowledgeRecord:
        """Record a Sandbox experiment; advances to VERIFIED iff ``test_passed`` is True."""
        canonical_url = normalize_academy_url(source_url)
        rec_id = _record_id_for_url(canonical_url)
        evidence = AcademyExperimentEvidence(
            experiment_id=experiment_id.strip(),
            sandbox_summary=redact_secrets(sandbox_summary.strip()),
            test_passed=test_passed,
            evidence_sha256=evidence_sha256,
            recorded_at=datetime.now(UTC).isoformat(),
            improvement_proposal=redact_secrets(improvement_proposal.strip())[:1000],
        )

        def _update() -> AcademyKnowledgeRecord:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if row is None:
                    raise SecurityValidationError(
                        "Cannot verify an unknown lesson; read and store the lesson first."
                    )
                new_status = LearningStatus.VERIFIED if test_passed else LearningStatus.PRACTICED
                conn.execute(
                    """UPDATE academy_knowledge
                       SET learning_status=?, verified=?, experiment_json=?
                       WHERE record_id=?""",
                    (
                        new_status.value,
                        1 if test_passed else 0,
                        evidence.model_dump_json(),
                        rec_id,
                    ),
                )
                updated = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if updated is None:  # pragma: no cover
                    raise RuntimeError("Failed to reload updated Academy record.")
                return self._row_to_record(updated)

        return await asyncio.to_thread(_update)

    async def mark_adopted(self, source_url: str, *, proposal_ref: str) -> AcademyKnowledgeRecord:
        """Transition a VERIFIED record to ADOPTED once an approved PR/proposal exists."""
        clean_ref = proposal_ref.strip()
        if len(clean_ref) < 3:
            raise SecurityValidationError("ADOPTED requires a non-empty approved PR/proposal ref.")
        canonical_url = normalize_academy_url(source_url)
        rec_id = _record_id_for_url(canonical_url)

        def _adopt() -> AcademyKnowledgeRecord:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if row is None or not bool(row["verified"]):
                    raise SecurityValidationError(
                        "Cannot adopt unverified knowledge; passing Sandbox evidence is required."
                    )
                conn.execute(
                    """UPDATE academy_knowledge
                       SET learning_status=?, proposal_ref=?
                       WHERE record_id=?""",
                    (LearningStatus.ADOPTED.value, redact_secrets(clean_ref)[:160], rec_id),
                )
                updated = conn.execute(
                    "SELECT * FROM academy_knowledge WHERE record_id = ?", (rec_id,)
                ).fetchone()
                if updated is None:  # pragma: no cover
                    raise RuntimeError("Failed to reload adopted Academy record.")
                return self._row_to_record(updated)

        return await asyncio.to_thread(_adopt)

    async def list_records(
        self, *, status: LearningStatus | None = None, limit: int = 50
    ) -> tuple[AcademyKnowledgeRecord, ...]:
        """List stored Academy knowledge records ordered by most recently retrieved."""
        bounded = max(1, min(limit, 200))

        def _query() -> tuple[AcademyKnowledgeRecord, ...]:
            with self._connect() as conn:
                if status is not None:
                    rows = conn.execute(
                        "SELECT * FROM academy_knowledge WHERE learning_status=? "
                        "ORDER BY retrieved_at DESC LIMIT ?",
                        (status.value, bounded),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM academy_knowledge ORDER BY retrieved_at DESC LIMIT ?",
                        (bounded,),
                    ).fetchall()
                return tuple(self._row_to_record(r) for r in rows)

        return await asyncio.to_thread(_query)

    async def search_saved(
        self, query: str, *, limit: int = 10
    ) -> tuple[AcademyKnowledgeRecord, ...]:
        """Search locally persisted Academy records (used automatically when offline)."""
        needle = f"%{query.strip().lower()}%"
        bounded = max(1, min(limit, 50))

        def _search() -> tuple[AcademyKnowledgeRecord, ...]:
            with self._connect() as conn:
                rows = conn.execute(
                    """SELECT * FROM academy_knowledge
                       WHERE lower(title) LIKE ?
                          OR lower(summary_ar) LIKE ?
                          OR lower(product) LIKE ?
                       ORDER BY verified DESC, retrieved_at DESC LIMIT ?""",
                    (needle, needle, needle, bounded),
                ).fetchall()
                return tuple(self._row_to_record(r) for r in rows)

        return await asyncio.to_thread(_search)
