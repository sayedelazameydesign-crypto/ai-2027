"""Tamper-evident Evidence Ledger and Independent Verifier (ADR 0001 & ADR 0008).

All hashing, redaction, and hash-chain links come from ``kernel2027``.
The verifier re-reads declared files independently from disk so no adapter can
claim ``VERIFIED`` without on-disk proof.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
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
    """Hash-chained, secret-redacted ledger of runtime transitions."""

    def __init__(
        self,
        *,
        known_secrets: Iterable[str] | None = None,
        initial_rows: Iterable[Mapping[str, Any]] | None = None,
    ) -> None:
        self._known_secrets = tuple(s for s in (known_secrets or ()) if s)
        self._rows: list[dict[str, Any]] = []
        self._head_sha: str = GENESIS
        if initial_rows is not None:
            loaded = [dict(row) for row in initial_rows]
            ok, _, problem = verify_chain(loaded)
            if not ok:
                raise ValueError(f"Refusing corrupted EvidenceLedger rows: {problem}")
            self._rows = loaded
            if loaded:
                self._head_sha = str(loaded[-1]["sha256"])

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
        """Scrub ``payload`` and link one immutable row onto the chain."""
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
        return dict(row)

    def to_rows(self) -> list[dict[str, Any]]:
        """Export a copy of all ledger rows for persistence or inspection."""
        return [dict(row) for row in self._rows]

    def check_integrity(self) -> tuple[bool, int, str | None]:
        """Recompute the full hash chain via kernel2027.verify_chain."""
        return verify_chain(self._rows)
