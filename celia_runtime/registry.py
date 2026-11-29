"""Persistent SQLite CapabilityRegistry with SHA-256 Approval Pinning.

Separates **automatic sandbox verification** (`SANDBOX_VERIFIED`) from
**human-approved production adoption** (`PROMOTED`):
  - Capabilities synthesized and proven in ``celia_runtime``'s isolated sandbox
    enter SQLite solely as ``SANDBOX_VERIFIED``.
  - Production reuse (`require_promoted=True`) refuses any capability whose
    status is not ``PROMOTED`` or whose live ``sha256_text(code)`` diverges from
    ``approved_code_sha256`` (defeating both post-approval drift and raw SQLite
    tampering).
  - Emits redacted Human-in-the-Loop approval cards compatible with the
    repository's Telegram approval bot workflow.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import sqlite3
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import canonical_json, redact, require_safe_id, sha256_text, utc_now

from .ast_guard import GatedPipSuggestion
from .scout import ScoutSolution


class CapabilityStatus(str, Enum):
    """Lifecycle states enforcing strict draft-vs-production governance."""

    SANDBOX_VERIFIED = "sandbox_verified"
    PROMOTED = "promoted"
    QUARANTINED = "quarantined"


class CapabilityGovernanceError(PermissionError):
    """Raised when promotion or reuse violates human-approval governance."""


class CapabilityTamperError(RuntimeError):
    """Raised when stored capability code diverges from its recorded SHA-256."""


@dataclass(frozen=True)
class CapabilityRecord:
    """Immutable view of one persisted capability in SQLite."""

    capability_name: str
    task_description: str
    code: str
    code_sha256: str
    status: CapabilityStatus
    source_url: str
    stdlib_only: bool
    gated_pip_suggestions: tuple[GatedPipSuggestion, ...]
    success_count: int
    failure_count: int
    approved_by: str
    approved_code_sha256: str
    approved_at: str
    approval_note: str
    ledger_receipt_sha256: str
    created_at: str
    last_verified_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_name": self.capability_name,
            "task_description": self.task_description,
            "code_sha256": self.code_sha256,
            "status": self.status.value,
            "source_url": self.source_url,
            "stdlib_only": self.stdlib_only,
            "gated_pip_suggestions": [s.to_dict() for s in self.gated_pip_suggestions],
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "approved_by": self.approved_by,
            "approved_code_sha256": self.approved_code_sha256,
            "approved_at": self.approved_at,
            "approval_note": self.approval_note,
            "ledger_receipt_sha256": self.ledger_receipt_sha256,
            "created_at": self.created_at,
            "last_verified_at": self.last_verified_at,
        }


@dataclass(frozen=True)
class ApprovalNotificationCard:
    """Human-in-the-loop Telegram/operator card for promoting a sandbox capability."""

    capability_name: str
    task_description: str
    source_url: str
    stdlib_only: bool
    code_sha256: str
    ledger_receipt_sha256: str
    gated_pip_packages: tuple[str, ...]
    callback_token: str
    message_ar: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_name": self.capability_name,
            "task_description": self.task_description,
            "source_url": self.source_url,
            "stdlib_only": self.stdlib_only,
            "code_sha256": self.code_sha256,
            "ledger_receipt_sha256": self.ledger_receipt_sha256,
            "gated_pip_packages": list(self.gated_pip_packages),
            "callback_token": self.callback_token,
            "message_ar": self.message_ar,
        }


class CapabilityRegistry:
    """SQLite WAL registry persisting sandbox-verified & operator-promoted capabilities."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_target = str(db_path)
        if self._db_target != ":memory:":
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._closed = False
        if self._db_target != ":memory:":
            with closing(self._conn.cursor()) as cur:
                cur.execute("PRAGMA journal_mode=WAL;")
        with closing(self._conn.cursor()) as cur:
            cur.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def close(self) -> None:
        """Close the underlying SQLite connection deterministically (Windows NTFS safe)."""
        if self._closed:
            return
        self._closed = True
        if self._db_target != ":memory:":
            try:
                with closing(self._conn.cursor()) as cur:
                    cur.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    cur.execute("PRAGMA journal_mode=DELETE;")
                self._conn.commit()
            except sqlite3.Error:
                pass
        self._conn.close()

    def __enter__(self) -> CapabilityRegistry:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS capabilities (
                capability_name TEXT PRIMARY KEY,
                task_description TEXT NOT NULL,
                code TEXT NOT NULL,
                code_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                stdlib_only INTEGER NOT NULL DEFAULT 1,
                gated_pip_json TEXT NOT NULL DEFAULT '[]',
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                approved_by TEXT NOT NULL DEFAULT '',
                approved_code_sha256 TEXT NOT NULL DEFAULT '',
                approved_at TEXT NOT NULL DEFAULT '',
                approval_note TEXT NOT NULL DEFAULT '',
                ledger_receipt_sha256 TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_verified_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS scout_cache (
                gap_key TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                cached_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def register_sandbox_verified(
        self,
        *,
        capability_name: str,
        task_description: str,
        code: str,
        source_url: str = "",
        stdlib_only: bool = True,
        gated_pip_suggestions: tuple[GatedPipSuggestion, ...] = (),
        ledger_receipt_sha256: str = "",
    ) -> CapabilityRecord:
        """Persist code verified in an isolated sandbox WITHOUT promoting it automatically."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        if not task_description.strip():
            raise ValueError("task_description must not be blank")
        if not code.strip():
            raise ValueError("code must not be blank")

        digest = sha256_text(code)
        now = utc_now()
        pip_json = canonical_json([s.to_dict() for s in gated_pip_suggestions])

        existing = self._fetch_raw(capability_name)
        with closing(self._conn.cursor()) as cur:
            if existing is None:
                cur.execute(
                    """
                    INSERT INTO capabilities (
                        capability_name, task_description, code, code_sha256, status,
                        source_url, stdlib_only, gated_pip_json, success_count, failure_count,
                        approved_by, approved_code_sha256, approved_at, approval_note,
                        ledger_receipt_sha256, created_at, last_verified_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 0, '', '', '', '', ?, ?, ?)
                    """,
                    (
                        capability_name,
                        redact(task_description.strip()),
                        code,
                        digest,
                        CapabilityStatus.SANDBOX_VERIFIED.value,
                        source_url.strip(),
                        1 if stdlib_only else 0,
                        pip_json,
                        ledger_receipt_sha256,
                        now,
                        now,
                    ),
                )
            else:
                same_approved_digest = (
                    existing["status"] == CapabilityStatus.PROMOTED.value
                    and existing["approved_code_sha256"] == digest
                )
                next_status = (
                    CapabilityStatus.PROMOTED.value
                    if same_approved_digest
                    else CapabilityStatus.SANDBOX_VERIFIED.value
                )
                approved_by = existing["approved_by"] if same_approved_digest else ""
                approved_sha = existing["approved_code_sha256"] if same_approved_digest else ""
                approved_at = existing["approved_at"] if same_approved_digest else ""
                approval_note = existing["approval_note"] if same_approved_digest else ""

                cur.execute(
                    """
                    UPDATE capabilities
                       SET task_description = ?,
                           code = ?,
                           code_sha256 = ?,
                           status = ?,
                           source_url = ?,
                           stdlib_only = ?,
                           gated_pip_json = ?,
                           success_count = success_count + 1,
                           approved_by = ?,
                           approved_code_sha256 = ?,
                           approved_at = ?,
                           approval_note = ?,
                           ledger_receipt_sha256 = ?,
                           last_verified_at = ?
                     WHERE capability_name = ?
                    """,
                    (
                        redact(task_description.strip()),
                        code,
                        digest,
                        next_status,
                        source_url.strip(),
                        1 if stdlib_only else 0,
                        pip_json,
                        approved_by,
                        approved_sha,
                        approved_at,
                        approval_note,
                        ledger_receipt_sha256,
                        now,
                        capability_name,
                    ),
                )
        self._conn.commit()
        rec = self.get_record(capability_name)
        if rec is None:  # pragma: no cover - defensive
            raise RuntimeError("Failed to read back saved capability")
        return rec

    def promote_capability(
        self,
        capability_name: str,
        *,
        approver: str,
        expected_code_sha256: str,
        note: str = "",
    ) -> CapabilityRecord:
        """Promote a sandbox-verified capability to ``PROMOTED`` with SHA-256 pinning."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        clean_approver = approver.strip()
        if not clean_approver:
            raise CapabilityGovernanceError("Human approver identity is required for promotion")

        rec = self.get_record(capability_name)
        if rec is None:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")
        if rec.status == CapabilityStatus.QUARANTINED:
            raise CapabilityGovernanceError(
                f"Capability {capability_name!r} is quarantined and cannot be promoted"
            )
        if rec.code_sha256 != expected_code_sha256.strip():
            raise CapabilityGovernanceError(
                f"SHA-256 mismatch during promotion for {capability_name!r}: "
                f"expected {expected_code_sha256!r}, stored {rec.code_sha256!r}"
            )

        now = utc_now()
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                UPDATE capabilities
                   SET status = ?,
                       approved_by = ?,
                       approved_code_sha256 = ?,
                       approved_at = ?,
                       approval_note = ?
                 WHERE capability_name = ?
                """,
                (
                    CapabilityStatus.PROMOTED.value,
                    clean_approver,
                    rec.code_sha256,
                    now,
                    redact(note.strip()),
                    capability_name,
                ),
            )
        self._conn.commit()
        promoted = self.get_record(capability_name)
        if promoted is None:  # pragma: no cover
            raise RuntimeError("Failed to load promoted capability")
        return promoted

    def quarantine_capability(self, capability_name: str, *, reason: str) -> CapabilityRecord:
        """Quarantine a capability immediately so neither sandbox nor prod reuses it."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        rec = self.get_record(capability_name, verify_digest=False)
        if rec is None:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                UPDATE capabilities
                   SET status = ?,
                       approved_by = '',
                       approved_code_sha256 = '',
                       approval_note = ?
                 WHERE capability_name = ?
                """,
                (CapabilityStatus.QUARANTINED.value, redact(reason.strip()), capability_name),
            )
        self._conn.commit()
        updated = self.get_record(capability_name, verify_digest=False)
        if updated is None:  # pragma: no cover
            raise RuntimeError("Failed to read quarantined capability")
        return updated

    def record_reuse_outcome(self, capability_name: str, *, succeeded: bool) -> None:
        """Update execution counters after a zero-token reuse run."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        now = utc_now()
        with closing(self._conn.cursor()) as cur:
            if succeeded:
                cur.execute(
                    """
                    UPDATE capabilities
                       SET success_count = success_count + 1,
                           last_verified_at = ?
                     WHERE capability_name = ?
                    """,
                    (now, capability_name),
                )
            else:
                cur.execute(
                    """
                    UPDATE capabilities
                       SET failure_count = failure_count + 1
                     WHERE capability_name = ?
                    """,
                    (capability_name,),
                )
        self._conn.commit()

    def get_reusable_capability(
        self,
        capability_name: str,
        *,
        require_promoted: bool = True,
    ) -> CapabilityRecord | None:
        """Fetch a verified capability for zero-token reuse, enforcing promotion policy."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        rec = self.get_record(capability_name, verify_digest=True)
        if rec is None or rec.status == CapabilityStatus.QUARANTINED:
            return None
        if require_promoted:
            if rec.status != CapabilityStatus.PROMOTED:
                return None
            if rec.approved_code_sha256 != rec.code_sha256 or not rec.approved_by:
                return None
        return rec

    def get_record(
        self,
        capability_name: str,
        *,
        verify_digest: bool = True,
    ) -> CapabilityRecord | None:
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        row = self._fetch_raw(capability_name)
        if row is None:
            return None
        record = self._row_to_record(row)
        if verify_digest:
            live_sha = sha256_text(record.code)
            if live_sha != record.code_sha256:
                raise CapabilityTamperError(
                    f"SQLite code tamper detected for {capability_name!r}: "
                    f"computed {live_sha}, stored {record.code_sha256}"
                )
        return record

    def list_capabilities(self, *, status: CapabilityStatus | None = None) -> tuple[CapabilityRecord, ...]:
        with closing(self._conn.cursor()) as cur:
            if status is None:
                cur.execute("SELECT * FROM capabilities ORDER BY capability_name ASC")
            else:
                cur.execute(
                    "SELECT * FROM capabilities WHERE status = ? ORDER BY capability_name ASC",
                    (status.value,),
                )
            rows = cur.fetchall()
        return tuple(self._row_to_record(r) for r in rows)

    def build_approval_card(self, capability_name: str) -> ApprovalNotificationCard:
        """Build a redacted Human-in-the-Loop Telegram approval card for an unpromoted draft."""
        rec = self.get_record(capability_name, verify_digest=True)
        if rec is None:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")
        pip_names = tuple(s.package_name for s in rec.gated_pip_suggestions)
        short_sha = rec.code_sha256[:16]
        callback_token = f"approve:{rec.capability_name}:{short_sha}"
        pip_line = (
            f"حزم خارجية مقترحة (محجوزة خلف المستوى 4): {', '.join(pip_names)}"
            if pip_names
            else "الاعتماديات: مكتبة Python القياسية فقط ($0 · بدون pip)"
        )
        msg = redact(
            f"[CELIA Self-Discovery · طلب اعتماد قدرة جديدة]\n"
            f"• القدرة: {rec.capability_name}\n"
            f"• الفجوة المكتشفة: {rec.task_description}\n"
            f"• المرجع المفتوح: {rec.source_url or 'python-stdlib'}\n"
            f"• {pip_line}\n"
            f"• بصمة الكود المختبر في العزل: {short_sha}\n"
            f"• إيصال سجل الأدلة: {rec.ledger_receipt_sha256[:16] or 'n/a'}\n"
            f"• للاعتماد في الإنتاج: {callback_token}"
        )
        return ApprovalNotificationCard(
            capability_name=rec.capability_name,
            task_description=rec.task_description,
            source_url=rec.source_url,
            stdlib_only=rec.stdlib_only,
            code_sha256=rec.code_sha256,
            ledger_receipt_sha256=rec.ledger_receipt_sha256,
            gated_pip_packages=pip_names,
            callback_token=callback_token,
            message_ar=msg,
        )

    def save_scout_solution(self, solution: ScoutSolution) -> None:
        payload_json = canonical_json(solution.to_dict())
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                INSERT INTO scout_cache (gap_key, payload_json, cached_at)
                VALUES (?, ?, ?)
                ON CONFLICT(gap_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    cached_at = excluded.cached_at
                """,
                (solution.gap_key, payload_json, utc_now()),
            )
        self._conn.commit()

    def load_scout_solution(self, gap_key: str) -> ScoutSolution | None:
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                "SELECT payload_json FROM scout_cache WHERE gap_key = ?",
                (gap_key,),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return ScoutSolution.from_dict(json.loads(str(row["payload_json"])))

    def _fetch_raw(self, capability_name: str) -> sqlite3.Row | None:
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                "SELECT * FROM capabilities WHERE capability_name = ?",
                (capability_name,),
            )
            return cur.fetchone()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> CapabilityRecord:
        raw_pip = json.loads(str(row["gated_pip_json"] or "[]"))
        suggestions = tuple(
            GatedPipSuggestion(
                package_name=str(item["package_name"]),
                raw_command=str(item["raw_command"]),
                untrusted_source=bool(item.get("untrusted_source", True)),
            )
            for item in raw_pip
        )
        return CapabilityRecord(
            capability_name=str(row["capability_name"]),
            task_description=str(row["task_description"]),
            code=str(row["code"]),
            code_sha256=str(row["code_sha256"]),
            status=CapabilityStatus(str(row["status"])),
            source_url=str(row["source_url"]),
            stdlib_only=bool(row["stdlib_only"]),
            gated_pip_suggestions=suggestions,
            success_count=int(row["success_count"]),
            failure_count=int(row["failure_count"]),
            approved_by=str(row["approved_by"]),
            approved_code_sha256=str(row["approved_code_sha256"]),
            approved_at=str(row["approved_at"]),
            approval_note=str(row["approval_note"]),
            ledger_receipt_sha256=str(row["ledger_receipt_sha256"]),
            created_at=str(row["created_at"]),
            last_verified_at=str(row["last_verified_at"]),
        )
