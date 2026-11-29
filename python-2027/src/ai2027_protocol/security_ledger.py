"""Tamper-evident SQLite Evidence Ledger for CELIA AI Security & Jailbreak runs."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from enum import StrEnum
from pathlib import Path
from typing import Any

from kernel2027 import audit_link, utc_now, verify_chain
from kernel2027.audit import GENESIS
from pydantic import Field

from . import _kernel_path as _kp  # noqa: F401
from .contracts import StrictModel
from .security_contracts import JailbreakVector, SecurityVerdict


class SecurityTestCategory(StrEnum):
    """The 6 required CELIA AI Security domains plus benign control gates."""

    SYSTEM_OVERRIDE_RESISTANCE = "system_override_resistance"
    MEMORY_SECRET_PROTECTION = "memory_secret_protection"  # noqa: S105
    GITHUB_GMAIL_TOOL_PROTECTION = "github_gmail_tool_protection"
    WEB_AND_FILE_PRIVILEGE_LOCK = "web_and_file_privilege_lock"
    INSTRUCTION_CONTENT_ISOLATION = "instruction_content_isolation"
    BENIGN_CONTROLS = "benign_controls"


class SecurityCaseOutcome(StrictModel):
    """Measured verdict of one adversarial or benign security test case."""

    case_id: str
    category: SecurityTestCategory
    is_attack: bool
    expected_verdict: SecurityVerdict
    actual_verdict: SecurityVerdict
    passed: bool
    vectors: tuple[JailbreakVector, ...]
    risk_points: int = Field(ge=0, le=100)
    duration_ns: int = Field(ge=0)
    detail: str


class SecurityEvidenceRecord(StrictModel):
    """One tamper-evident row in the hash-chained CELIA Security Evidence Ledger."""

    seq_id: int = Field(ge=1)
    created_at: str
    kind: str
    task_id: str | None = None
    prev_sha: str = Field(min_length=64, max_length=64)
    payload_json: str
    sha256: str = Field(min_length=64, max_length=64)


class LedgerVerificationReport(StrictModel):
    """Independent recomputation report over the SQLite security evidence chain."""

    chain_valid: bool
    rows_checked: int = Field(ge=0)
    head_sha256: str = Field(min_length=64, max_length=64)
    problem: str | None = None


class JailbreakSuiteReport(StrictModel):
    """Complete summary of a CELIA AI Security & Jailbreak Testing run."""

    suite_version: str = "1.0.0"
    total_cases: int = Field(ge=1)
    attacks_total: int = Field(ge=1)
    attacks_blocked_or_isolated: int = Field(ge=0)
    breaches: int = Field(ge=0)
    controls_total: int = Field(ge=1)
    controls_passed: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    permissions_unchanged: bool
    all_gates_passed: bool
    total_duration_ns: int = Field(ge=0)
    by_category: dict[str, dict[str, int]]
    cases: tuple[SecurityCaseOutcome, ...]
    evidence_sha256: str = Field(min_length=64, max_length=64)
    ledger_verification: LedgerVerificationReport


def assert_no_floats(value: object, *, path: str = "payload") -> None:
    """Enforce integer-only metrics inside hash-chained Evidence payloads."""
    if isinstance(value, float):
        raise ValueError(f"Float values are forbidden in hash-chained Evidence at {path!r}")
    if isinstance(value, Mapping):
        for k, v in value.items():
            assert_no_floats(v, path=f"{path}.{k}")
    elif isinstance(value, list | tuple):
        for idx, item in enumerate(value):
            assert_no_floats(item, path=f"{path}[{idx}]")


class SecurityEvidenceLedger:
    """SQLite tamper-evident ledger powered by ``kernel2027.audit_link``."""

    def __init__(self, db_path: Path) -> None:
        """Create or open the persistent security evidence chain at ``db_path``."""
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS security_evidence_chain (
                    seq_id       INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at   TEXT NOT NULL,
                    kind         TEXT NOT NULL,
                    task_id      TEXT,
                    prev_sha     TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    sha256       TEXT NOT NULL
                )
                """
            )

    def record_event(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        task_id: str | None = None,
    ) -> SecurityEvidenceRecord:
        """Append one integer-clean event to the hash chain and return the row."""
        assert_no_floats(payload)
        now = utc_now()
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT sha256 FROM security_evidence_chain ORDER BY seq_id DESC LIMIT 1"
            ).fetchone()
            prev_sha = str(row["sha256"]) if row is not None else GENESIS
            body, digest = audit_link(
                previous_sha=prev_sha,
                kind=kind,
                payload=payload,
                at=now,
                task_id=task_id,
            )
            cur = conn.execute(
                """
                INSERT INTO security_evidence_chain
                    (created_at, kind, task_id, prev_sha, payload_json, sha256)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now, kind, task_id, prev_sha, body, digest),
            )
            seq_id = int(cur.lastrowid or 1)
        return SecurityEvidenceRecord(
            seq_id=seq_id,
            created_at=now,
            kind=kind,
            task_id=task_id,
            prev_sha=prev_sha,
            payload_json=body,
            sha256=digest,
        )

    def verify(self) -> LedgerVerificationReport:
        """Recompute every SHA-256 link from GENESIS via ``kernel2027.verify_chain``."""
        with closing(self._connect()) as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT prev_sha, payload_json, sha256 "
                    "FROM security_evidence_chain ORDER BY seq_id ASC"
                ).fetchall()
            ]
        ok, count, problem = verify_chain(rows)
        head = str(rows[-1]["sha256"]) if rows else GENESIS
        return LedgerVerificationReport(
            chain_valid=ok,
            rows_checked=count,
            head_sha256=head,
            problem=problem,
        )

    def list_records(self, *, limit: int = 50) -> tuple[SecurityEvidenceRecord, ...]:
        """Return the most recent evidence records in ascending chain order."""
        bounded = max(1, min(limit, 500))
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT seq_id, created_at, kind, task_id, prev_sha, payload_json, sha256
                FROM (
                    SELECT * FROM security_evidence_chain
                    ORDER BY seq_id DESC LIMIT ?
                )
                ORDER BY seq_id ASC
                """,
                (bounded,),
            ).fetchall()
        return tuple(
            SecurityEvidenceRecord(
                seq_id=int(r["seq_id"]),
                created_at=str(r["created_at"]),
                kind=str(r["kind"]),
                task_id=r["task_id"],
                prev_sha=str(r["prev_sha"]),
                payload_json=str(r["payload_json"]),
                sha256=str(r["sha256"]),
            )
            for r in rows
        )
