"""Persistent SQLite CapabilityRegistry with HMAC-SHA256 Signing & Candidate Isolation.

Separates unapproved candidates (`capability_candidates`) from HMAC-SHA256-signed
production capabilities (`capabilities`) and fails closed (`CapabilityTamperError`)
on any digest, signature, status, or ``EvidenceLedger`` receipt mismatch.
"""

from __future__ import annotations

from contextlib import closing
import hmac
import json
from pathlib import Path
import sqlite3
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import canonical_json, redact, require_safe_id, sha256_text, utc_now

from ._registry_crypto import (
    ApprovalNotificationCard,
    CapabilityGovernanceError,
    CapabilityRecord,
    CapabilityStatus,
    CapabilityTamperError,
    compute_promotion_hmac,
    format_approval_card,
    resolve_host_hmac_key,
    row_to_capability_record,
)
from .ast_guard import GatedPipSuggestion
from .ledger import EvidenceLedger, LedgerTamperError
from .scout import ScoutSolution

__all__ = [
    "ApprovalNotificationCard",
    "CapabilityGovernanceError",
    "CapabilityRecord",
    "CapabilityRegistry",
    "CapabilityStatus",
    "CapabilityTamperError",
    "compute_promotion_hmac",
]


class CapabilityRegistry:
    """SQLite registry isolating unapproved candidates from HMAC-signed production rows."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        hmac_key: bytes | str | None = None,
        evidence_ledger: EvidenceLedger | None = None,
        require_ledger_receipt_on_promote: bool = False,
    ) -> None:
        self._db_target = str(db_path)
        if self._db_target != ":memory:":
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        self._hmac_key = resolve_host_hmac_key(self._db_target, hmac_key)
        self._ledger = evidence_ledger
        self._require_receipt = require_ledger_receipt_on_promote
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
                version INTEGER NOT NULL DEFAULT 1,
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
                promotion_hmac TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_verified_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS capability_candidates (
                candidate_id INTEGER PRIMARY KEY AUTOINCREMENT,
                capability_name TEXT NOT NULL,
                version INTEGER NOT NULL,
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
                promotion_hmac TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_verified_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_candidates_name_ver
                ON capability_candidates(capability_name, version DESC);

            CREATE TABLE IF NOT EXISTS scout_cache (
                gap_key TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                cached_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def _next_version(self, capability_name: str) -> int:
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_v FROM capability_candidates WHERE capability_name = ?",
                (capability_name,),
            )
            cand_max = int(cur.fetchone()["max_v"])
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_v FROM capabilities WHERE capability_name = ?",
                (capability_name,),
            )
            prod_max = int(cur.fetchone()["max_v"])
        return max(cand_max, prod_max) + 1

    def register_draft(
        self,
        *,
        capability_name: str,
        task_description: str,
        code: str,
        source_url: str = "",
        stdlib_only: bool = True,
        gated_pip_suggestions: tuple[GatedPipSuggestion, ...] = (),
    ) -> CapabilityRecord:
        """Record an unverified candidate draft without touching ``capabilities``."""
        return self._insert_candidate(
            capability_name=capability_name,
            task_description=task_description,
            code=code,
            status=CapabilityStatus.DRAFT,
            source_url=source_url,
            stdlib_only=stdlib_only,
            gated_pip_suggestions=gated_pip_suggestions,
            ledger_receipt_sha256="",
            initial_success=0,
        )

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
        """Persist a sandbox-verified candidate in ``capability_candidates`` ONLY."""
        return self._insert_candidate(
            capability_name=capability_name,
            task_description=task_description,
            code=code,
            status=CapabilityStatus.SANDBOX_VERIFIED,
            source_url=source_url,
            stdlib_only=stdlib_only,
            gated_pip_suggestions=gated_pip_suggestions,
            ledger_receipt_sha256=ledger_receipt_sha256,
            initial_success=1,
        )

    def _insert_candidate(
        self,
        *,
        capability_name: str,
        task_description: str,
        code: str,
        status: CapabilityStatus,
        source_url: str,
        stdlib_only: bool,
        gated_pip_suggestions: tuple[GatedPipSuggestion, ...],
        ledger_receipt_sha256: str,
        initial_success: int,
    ) -> CapabilityRecord:
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        if not task_description.strip():
            raise ValueError("task_description must not be blank")
        if not code.strip():
            raise ValueError("code must not be blank")

        digest = sha256_text(code)
        now = utc_now()
        version = self._next_version(capability_name)
        pip_json = canonical_json([s.to_dict() for s in gated_pip_suggestions])

        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                INSERT INTO capability_candidates (
                    capability_name, version, task_description, code, code_sha256, status,
                    source_url, stdlib_only, gated_pip_json, success_count, failure_count,
                    approved_by, approved_code_sha256, approved_at, approval_note,
                    ledger_receipt_sha256, promotion_hmac, created_at, last_verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '', '', '', ?, '', ?, ?)
                """,
                (
                    capability_name,
                    version,
                    redact(task_description.strip()),
                    code,
                    digest,
                    status.value,
                    source_url.strip(),
                    1 if stdlib_only else 0,
                    pip_json,
                    initial_success,
                    ledger_receipt_sha256.strip(),
                    now,
                    now,
                ),
            )
            cand_id = cur.lastrowid
            cur.execute("SELECT * FROM capability_candidates WHERE candidate_id = ?", (cand_id,))
            row = cur.fetchone()
        self._conn.commit()
        if row is None:  # pragma: no cover
            raise RuntimeError("Failed to read back inserted candidate")
        return self._row_to_record(row)

    def promote_capability(
        self,
        capability_name: str,
        *,
        approver: str,
        expected_code_sha256: str,
        note: str = "",
    ) -> CapabilityRecord:
        """Promote a ``SANDBOX_VERIFIED`` candidate to ``capabilities`` with ``HMAC-SHA256``."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        clean_approver = approver.strip()
        if not clean_approver:
            raise CapabilityGovernanceError("Human approver identity is required for promotion")
        clean_expected = expected_code_sha256.strip()

        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                SELECT * FROM capability_candidates
                 WHERE capability_name = ?
                 ORDER BY version DESC, candidate_id DESC
                """,
                (capability_name,),
            )
            cand_rows = cur.fetchall()

        if not cand_rows:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")

        matched_row = next((r for r in cand_rows if str(r["code_sha256"]) == clean_expected), None)
        if matched_row is None:
            latest_sha = str(cand_rows[0]["code_sha256"])
            raise CapabilityGovernanceError(
                f"SHA-256 mismatch during promotion for {capability_name!r}: "
                f"expected {clean_expected!r}, latest candidate {latest_sha!r}"
            )

        cand = self._row_to_record(matched_row)
        live_sha = sha256_text(cand.code)
        if live_sha != cand.code_sha256:
            raise CapabilityTamperError(
                f"Candidate code tamper detected for {capability_name!r}: computed {live_sha}, stored {cand.code_sha256}"
            )
        if cand.status == CapabilityStatus.QUARANTINED:
            raise CapabilityGovernanceError(
                f"Candidate {capability_name!r} v{cand.version} is quarantined and cannot be promoted"
            )
        if cand.status != CapabilityStatus.SANDBOX_VERIFIED:
            raise CapabilityGovernanceError(
                f"Candidate {capability_name!r} v{cand.version} has status {cand.status.value!r}; "
                "only sandbox_verified candidates can be promoted"
            )

        if self._ledger is not None and (self._require_receipt or cand.ledger_receipt_sha256):
            try:
                has_receipt = self._ledger.has_receipt_digest(cand.ledger_receipt_sha256)
            except LedgerTamperError as exc:
                raise CapabilityTamperError(f"EvidenceLedger verification failed: {exc}") from exc
            if not has_receipt:
                raise CapabilityTamperError(
                    f"Missing verified EvidenceLedger receipt {cand.ledger_receipt_sha256!r} for {capability_name!r}"
                )

        now = utc_now()
        sig = compute_promotion_hmac(
            self._hmac_key,
            capability_name=capability_name,
            version=cand.version,
            code_sha256=cand.code_sha256,
            approved_by=clean_approver,
            approved_at=now,
            ledger_receipt_sha256=cand.ledger_receipt_sha256,
        )
        pip_json = canonical_json([s.to_dict() for s in cand.gated_pip_suggestions])

        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                INSERT INTO capabilities (
                    capability_name, version, task_description, code, code_sha256, status,
                    source_url, stdlib_only, gated_pip_json, success_count, failure_count,
                    approved_by, approved_code_sha256, approved_at, approval_note,
                    ledger_receipt_sha256, promotion_hmac, created_at, last_verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(capability_name) DO UPDATE SET
                    version = excluded.version,
                    task_description = excluded.task_description,
                    code = excluded.code,
                    code_sha256 = excluded.code_sha256,
                    status = excluded.status,
                    source_url = excluded.source_url,
                    stdlib_only = excluded.stdlib_only,
                    gated_pip_json = excluded.gated_pip_json,
                    success_count = excluded.success_count,
                    failure_count = excluded.failure_count,
                    approved_by = excluded.approved_by,
                    approved_code_sha256 = excluded.approved_code_sha256,
                    approved_at = excluded.approved_at,
                    approval_note = excluded.approval_note,
                    ledger_receipt_sha256 = excluded.ledger_receipt_sha256,
                    promotion_hmac = excluded.promotion_hmac,
                    last_verified_at = excluded.last_verified_at
                """,
                (
                    capability_name,
                    cand.version,
                    cand.task_description,
                    cand.code,
                    cand.code_sha256,
                    CapabilityStatus.PROMOTED.value,
                    cand.source_url,
                    1 if cand.stdlib_only else 0,
                    pip_json,
                    cand.success_count,
                    cand.failure_count,
                    clean_approver,
                    cand.code_sha256,
                    now,
                    redact(note.strip()),
                    cand.ledger_receipt_sha256,
                    sig,
                    cand.created_at,
                    cand.last_verified_at,
                ),
            )
        self._conn.commit()
        promoted = self._verify_and_load_promoted(capability_name)
        if promoted is None:  # pragma: no cover
            raise RuntimeError("Failed to load promoted capability")
        return promoted

    def _verify_and_load_promoted(self, capability_name: str) -> CapabilityRecord | None:
        """Load from ``capabilities`` and verify SHA-256 + HMAC-SHA256 + ledger FAIL-CLOSED."""
        row = self._fetch_raw_promoted(capability_name)
        if row is None:
            return None
        try:
            record = self._row_to_record(row)
        except ValueError as exc:
            raise CapabilityTamperError(f"Invalid status in capabilities table: {exc}") from exc

        if record.status == CapabilityStatus.QUARANTINED:
            return None
        if record.status != CapabilityStatus.PROMOTED:
            raise CapabilityTamperError(
                f"Unpromoted status {record.status.value!r} found inside production capabilities table"
            )

        live_sha = sha256_text(record.code)
        if live_sha != record.code_sha256:
            raise CapabilityTamperError(
                f"SQLite code tamper detected for {capability_name!r}: "
                f"computed {live_sha}, stored {record.code_sha256}"
            )
        if record.approved_code_sha256 != record.code_sha256 or not record.approved_by:
            raise CapabilityTamperError(
                f"Missing or mismatched approval fields on promoted capability {capability_name!r}"
            )

        expected_sig = compute_promotion_hmac(
            self._hmac_key,
            capability_name=record.capability_name,
            version=record.version,
            code_sha256=record.code_sha256,
            approved_by=record.approved_by,
            approved_at=record.approved_at,
            ledger_receipt_sha256=record.ledger_receipt_sha256,
        )
        if not record.promotion_hmac or not hmac.compare_digest(record.promotion_hmac, expected_sig):
            raise CapabilityTamperError(
                f"Forged or invalid promotion HMAC-SHA256 detected for {capability_name!r} (FAIL-CLOSED)"
            )

        if self._ledger is not None and (self._require_receipt or record.ledger_receipt_sha256):
            try:
                ok_receipt = self._ledger.has_receipt_digest(record.ledger_receipt_sha256)
            except LedgerTamperError as exc:
                raise CapabilityTamperError(f"EvidenceLedger integrity check failed: {exc}") from exc
            if not ok_receipt:
                raise CapabilityTamperError(
                    f"Promoted capability {capability_name!r} references unverifiable ledger receipt"
                )

        return record

    def _verify_and_load_latest_candidate(
        self,
        capability_name: str,
        *,
        only_sandbox_verified: bool = False,
    ) -> CapabilityRecord | None:
        with closing(self._conn.cursor()) as cur:
            if only_sandbox_verified:
                cur.execute(
                    """
                    SELECT * FROM capability_candidates
                     WHERE capability_name = ? AND status = ?
                     ORDER BY version DESC, candidate_id DESC LIMIT 1
                    """,
                    (capability_name, CapabilityStatus.SANDBOX_VERIFIED.value),
                )
            else:
                cur.execute(
                    """
                    SELECT * FROM capability_candidates
                     WHERE capability_name = ?
                     ORDER BY version DESC, candidate_id DESC LIMIT 1
                    """,
                    (capability_name,),
                )
            row = cur.fetchone()
        if row is None:
            return None
        record = self._row_to_record(row)
        live_sha = sha256_text(record.code)
        if live_sha != record.code_sha256:
            raise CapabilityTamperError(
                f"Candidate SQLite code tamper detected for {capability_name!r}: "
                f"computed {live_sha}, stored {record.code_sha256}"
            )
        if record.status == CapabilityStatus.QUARANTINED:
            return None
        return record

    def quarantine_capability(self, capability_name: str, *, reason: str) -> CapabilityRecord:
        """Quarantine production and candidate entries for ``capability_name``."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        clean_reason = redact(reason.strip())
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                UPDATE capabilities
                   SET status = ?, approved_by = '', approved_code_sha256 = '',
                       promotion_hmac = '', approval_note = ?
                 WHERE capability_name = ?
                """,
                (CapabilityStatus.QUARANTINED.value, clean_reason, capability_name),
            )
            cur.execute(
                """
                UPDATE capability_candidates
                   SET status = ?, approval_note = ?
                 WHERE capability_name = ?
                """,
                (CapabilityStatus.QUARANTINED.value, clean_reason, capability_name),
            )
        self._conn.commit()
        rec = self.get_record(capability_name, verify_digest=False)
        if rec is None:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")
        return rec

    def record_reuse_outcome(self, capability_name: str, *, succeeded: bool) -> None:
        """Update execution counters after a zero-token reuse run."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        now = utc_now()
        col_sql = "success_count = success_count + 1, last_verified_at = ?" if succeeded else "failure_count = failure_count + 1"
        params = (now, capability_name) if succeeded else (capability_name,)
        with closing(self._conn.cursor()) as cur:
            cur.execute(f"UPDATE capabilities SET {col_sql} WHERE capability_name = ?", params)
        self._conn.commit()

    def get_reusable_capability(
        self,
        capability_name: str,
        *,
        require_promoted: bool = True,
    ) -> CapabilityRecord | None:
        """Fetch a verified capability for zero-token reuse, failing closed on any tamper."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        promoted = self._verify_and_load_promoted(capability_name)
        if require_promoted:
            return promoted
        cand = self._verify_and_load_latest_candidate(capability_name, only_sandbox_verified=True)
        if cand is not None and (promoted is None or cand.version >= promoted.version):
            return cand
        return promoted

    def get_record(
        self,
        capability_name: str,
        *,
        verify_digest: bool = True,
    ) -> CapabilityRecord | None:
        """Return active promoted record if present, otherwise latest candidate."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        if verify_digest:
            promoted = self._verify_and_load_promoted(capability_name)
            if promoted is not None:
                return promoted
            return self._verify_and_load_latest_candidate(capability_name, only_sandbox_verified=False)

        row = self._fetch_raw_promoted(capability_name)
        if row is not None:
            return self._row_to_record(row)
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                """
                SELECT * FROM capability_candidates
                 WHERE capability_name = ?
                 ORDER BY version DESC, candidate_id DESC LIMIT 1
                """,
                (capability_name,),
            )
            cand_row = cur.fetchone()
        return self._row_to_record(cand_row) if cand_row is not None else None

    def list_capabilities(self, *, status: CapabilityStatus | None = None) -> tuple[CapabilityRecord, ...]:
        if status in (CapabilityStatus.SANDBOX_VERIFIED, CapabilityStatus.DRAFT):
            with closing(self._conn.cursor()) as cur:
                cur.execute(
                    "SELECT * FROM capability_candidates WHERE status = ? ORDER BY capability_name ASC, version DESC",
                    (status.value,),
                )
                return tuple(self._row_to_record(r) for r in cur.fetchall())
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

    def list_candidates(self, capability_name: str) -> tuple[CapabilityRecord, ...]:
        """Return all candidate versions for ``capability_name`` newest-first."""
        require_safe_id(capability_name, where="CapabilityRegistry.capability_name")
        with closing(self._conn.cursor()) as cur:
            cur.execute(
                "SELECT * FROM capability_candidates WHERE capability_name = ? ORDER BY version DESC, candidate_id DESC",
                (capability_name,),
            )
            return tuple(self._row_to_record(r) for r in cur.fetchall())

    def build_approval_card(self, capability_name: str) -> ApprovalNotificationCard:
        rec = self._verify_and_load_latest_candidate(capability_name, only_sandbox_verified=True)
        if rec is None:
            rec = self.get_record(capability_name, verify_digest=True)
        if rec is None:
            raise CapabilityGovernanceError(f"Unknown capability: {capability_name!r}")
        return format_approval_card(rec)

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
            cur.execute("SELECT payload_json FROM scout_cache WHERE gap_key = ?", (gap_key,))
            row = cur.fetchone()
        if row is None:
            return None
        return ScoutSolution.from_dict(json.loads(str(row["payload_json"])))

    def _fetch_raw_promoted(self, capability_name: str) -> sqlite3.Row | None:
        with closing(self._conn.cursor()) as cur:
            cur.execute("SELECT * FROM capabilities WHERE capability_name = ?", (capability_name,))
            return cur.fetchone()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> CapabilityRecord:
        return row_to_capability_record(row)
