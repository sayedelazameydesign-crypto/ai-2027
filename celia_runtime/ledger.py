"""Tamper-evident Evidence Ledger and Independent Verifier (ADR 0001 & ADR 0008).

All hashing, redaction, and hash-chain links come from ``kernel2027``.
The verifier re-reads declared files independently from disk so no adapter can
claim ``VERIFIED`` without on-disk proof.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import (
    audit_link,
    redact,
    redact_mapping,
    sha256_file,
    utc_now,
    verify_chain,
)
from kernel2027.audit import GENESIS

from .contracts import SandboxPathError, resolve_confined_path


class LedgerTamperError(ValueError):
    """Fail-closed exception raised when persistent or in-memory ledger verification fails."""


@dataclass(frozen=True)
class VerificationReport:
    """Result of re-reading and hashing expected artifacts independently."""

    ok: bool
    verified_artifacts: dict[str, str]
    error: str | None = None


class IndependentVerifier:
    """Separate verification path — never trusts adapter return values."""

    def verify_artifacts(
        self,
        *,
        workspace_dir: Path,
        expected_artifacts: Iterable[str],
    ) -> VerificationReport:
        verified: dict[str, str] = {}
        for rel_path in expected_artifacts:
            try:
                target = resolve_confined_path(workspace_dir, rel_path)
            except SandboxPathError as exc:
                return VerificationReport(ok=False, verified_artifacts={}, error=str(exc))

            raw_candidate = workspace_dir / Path(*rel_path.replace("\\", "/").split("/"))
            if raw_candidate.is_symlink():
                return VerificationReport(
                    ok=False,
                    verified_artifacts={},
                    error=f"Symlink artifact refused: {rel_path!r}",
                )
            if not target.is_file():
                return VerificationReport(
                    ok=False,
                    verified_artifacts={},
                    error=f"Expected artifact not found on disk: {rel_path!r}",
                )
            verified[rel_path] = sha256_file(target)
        return VerificationReport(ok=True, verified_artifacts=verified, error=None)


class EvidenceLedger:
    """Hash-chained, secret-redacted ledger of runtime transitions with optional persistence."""

    def __init__(
        self,
        *,
        known_secrets: Iterable[str] | None = None,
        initial_rows: Iterable[Mapping[str, Any]] | None = None,
        ledger_path: Path | str | None = None,
    ) -> None:
        self._known_secrets = tuple(s for s in (known_secrets or ()) if s)
        self._rows: list[dict[str, Any]] = []
        self._head_sha: str = GENESIS
        self._ledger_path: Path | None = Path(ledger_path).resolve() if ledger_path is not None else None
        self._anchor_path: Path | None = (
            Path(f"{self._ledger_path}.head") if self._ledger_path is not None else None
        )

        if self._ledger_path is not None:
            self._load_persistent_ledger_or_fail_closed()

        if initial_rows is not None:
            loaded = [dict(row) for row in initial_rows]
            ok, _, problem = verify_chain(loaded)
            if not ok:
                raise LedgerTamperError(f"Refusing corrupted EvidenceLedger rows: {problem}")
            if self._rows and loaded != self._rows:
                raise LedgerTamperError("Conflicting initial_rows supplied alongside existing persistent ledger")
            self._rows = loaded
            self._head_sha = str(loaded[-1]["sha256"]) if loaded else GENESIS
            if self._ledger_path is not None and not self._ledger_path.exists() and loaded:
                self._persist_all_rows()

    def _load_persistent_ledger_or_fail_closed(self) -> None:
        assert self._ledger_path is not None and self._anchor_path is not None
        ledger_exists = self._ledger_path.exists()
        anchor_exists = self._anchor_path.exists()

        if not ledger_exists and anchor_exists:
            expected_head = self._anchor_path.read_text(encoding="utf-8").strip()
            if expected_head and expected_head != GENESIS:
                raise LedgerTamperError(
                    "Persistent EvidenceLedger file is missing while head anchor exists (truncation/deletion detected)"
                )
            return

        if not ledger_exists:
            return

        raw_lines = self._ledger_path.read_text(encoding="utf-8").splitlines()
        parsed_rows: list[dict[str, Any]] = []
        for line_no, raw in enumerate(raw_lines, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise LedgerTamperError(
                    f"Persistent EvidenceLedger JSON corruption at line {line_no}: {exc}"
                ) from exc
            if not isinstance(obj, dict):
                raise LedgerTamperError(f"Persistent EvidenceLedger row at line {line_no} is not an object")
            parsed_rows.append(obj)

        ok, checked, problem = verify_chain(parsed_rows)
        if not ok:
            raise LedgerTamperError(
                f"Persistent EvidenceLedger failed hash-chain verification at row {checked}: {problem}"
            )

        computed_head = str(parsed_rows[-1]["sha256"]) if parsed_rows else GENESIS
        if anchor_exists:
            expected_head = self._anchor_path.read_text(encoding="utf-8").strip()
            if expected_head != computed_head:
                raise LedgerTamperError(
                    f"Persistent EvidenceLedger head anchor mismatch (expected {expected_head}, got {computed_head})"
                )
        elif parsed_rows:
            raise LedgerTamperError("Persistent EvidenceLedger anchor (.head) missing for non-empty ledger")

        self._rows = parsed_rows
        self._head_sha = computed_head

    def _persist_all_rows(self) -> None:
        assert self._ledger_path is not None and self._anchor_path is not None
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self._ledger_path.open("w", encoding="utf-8") as fh:
            for row in self._rows:
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._write_anchor(self._head_sha)

    def _append_persistent_row(self, row: Mapping[str, Any]) -> None:
        if self._ledger_path is None or self._anchor_path is None:
            return
        self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self._ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(row), ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._write_anchor(str(row["sha256"]))

    def _write_anchor(self, head_sha: str) -> None:
        assert self._anchor_path is not None
        tmp_anchor = Path(f"{self._anchor_path}.tmp")
        with tmp_anchor.open("w", encoding="utf-8") as fh:
            fh.write(head_sha + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp_anchor.replace(self._anchor_path)

    @property
    def ledger_path(self) -> Path | None:
        return self._ledger_path

    @property
    def head_sha(self) -> str:
        return self._head_sha

    @property
    def count(self) -> int:
        return len(self._rows)

    def scrub_text(self, value: str) -> str:
        """Redact credential patterns and known secrets via kernel2027.redact."""
        return str(redact(value, self._known_secrets))

    def scrub_mapping(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Redact mapping keys and values via kernel2027.redact_mapping."""
        return redact_mapping(payload, secrets=self._known_secrets)

    def record_event(
        self,
        *,
        kind: str,
        payload: Mapping[str, Any],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Scrub ``payload``, verify current chain state, and link one immutable row."""
        ok, _, problem = verify_chain(self._rows)
        if not ok:
            raise LedgerTamperError(f"Refusing to append to tampered EvidenceLedger: {problem}")
        safe_payload = self.scrub_mapping(payload)
        timestamp = utc_now()
        prev = self._head_sha
        body, digest = audit_link(
            previous_sha=prev,
            kind=kind,
            payload=safe_payload,
            at=timestamp,
            task_id=task_id,
        )
        row = {
            "index": len(self._rows) + 1,
            "at": timestamp,
            "kind": kind,
            "task_id": task_id,
            "prev_sha": prev,
            "payload_json": body,
            "sha256": digest,
        }
        self._rows.append(row)
        self._head_sha = digest
        self._append_persistent_row(row)
        return dict(row)

    def assert_integrity(self) -> str:
        """Verify the full hash chain and on-disk anchor or raise ``LedgerTamperError``."""
        ok, _, problem = verify_chain(self._rows)
        if not ok:
            raise LedgerTamperError(f"EvidenceLedger chain integrity failed: {problem}")
        if self._anchor_path is not None and self._anchor_path.exists():
            disk_head = self._anchor_path.read_text(encoding="utf-8").strip()
            if disk_head != self._head_sha:
                raise LedgerTamperError(
                    f"EvidenceLedger anchor mismatch (disk={disk_head}, memory={self._head_sha})"
                )
        return self._head_sha

    def has_receipt_digest(self, receipt_sha256: str) -> bool:
        """Verify chain integrity first (fail-closed) and confirm a verified step receipt digest exists."""
        self.assert_integrity()
        if not receipt_sha256 or len(receipt_sha256) != 64:
            return False
        for row in self._rows:
            if row.get("kind") != "step.verified":
                continue
            try:
                envelope = json.loads(str(row.get("payload_json", "{}")))
                payload = envelope.get("payload", {})
            except json.JSONDecodeError as exc:
                raise LedgerTamperError(f"Corrupted payload_json in ledger: {exc}") from exc
            if payload.get("receipt_sha256") == receipt_sha256 and payload.get("status") == "verified":
                return True
        return False

    def to_rows(self) -> list[dict[str, Any]]:
        """Export a copy of all ledger rows for persistence or inspection."""
        self.assert_integrity()
        return [dict(row) for row in self._rows]

    def check_integrity(self) -> tuple[bool, int, str | None]:
        """Recompute the full hash chain via kernel2027.verify_chain."""
        return verify_chain(self._rows)
