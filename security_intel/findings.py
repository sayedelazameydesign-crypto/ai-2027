"""Finding model with an honest lifecycle: CANDIDATE -> CONFIRMED/REJECTED.

A scanner (or any model) output is NEVER a confirmed vulnerability on its own.
``Finding.confirm`` / ``Finding.reject`` require a non-empty independent
verification reference (a test id, a tool run id, or a human review note), and
secret-looking content is redacted before it ever enters this model.
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any

from kernel2027 import canonical_json, require_safe_id, sha256_text, utc_now


class Severity(IntEnum):
    INFO = 1
    LOW = 2
    MEDIUM = 3
    HIGH = 4
    CRITICAL = 5


class FindingStatus(str, Enum):
    CANDIDATE = "CANDIDATE"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    REMEDIATED = "REMEDIATED"


def redact_match(matched: str) -> str:
    """Redact a matched span so its VALUE can never reach reports or logs."""
    if len(matched) <= 4:
        return "…[REDACTED]"
    return f"{matched[:4]}…[REDACTED len={len(matched)}]"


def _safe_relative(path: str) -> str:
    p = Path(path)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"finding path must be repo-relative and contained: {path!r}")
    return p.as_posix()


@dataclass(frozen=True)
class Finding:
    """One scanner candidate. Immutable; lifecycle changes return new copies."""

    scanner: str
    rule_id: str
    severity: Severity
    path: str
    line: int
    title: str
    description: str
    redacted_excerpt: str = ""
    status: FindingStatus = FindingStatus.CANDIDATE
    verification_ref: str | None = None
    finding_id: str = field(default="")
    created_at: str = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        require_safe_id(self.scanner, where="Finding.scanner")
        require_safe_id(self.rule_id, where="Finding.rule_id")
        if self.line < 1:
            raise ValueError("Finding.line must be >= 1")
        _safe_relative(self.path)
        if not self.title.strip():
            raise ValueError("Finding.title must not be blank")
        if self.status in (FindingStatus.CONFIRMED, FindingStatus.REJECTED, FindingStatus.REMEDIATED):
            if not (self.verification_ref and self.verification_ref.strip()):
                raise ValueError(
                    f"{self.status.value} requires an independent verification_ref "
                    "(test id, tool run id, or human review note)"
                )
        if not self.finding_id:
            object.__setattr__(self, "finding_id", self._compute_id())

    def _compute_id(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "scanner": self.scanner,
                    "rule_id": self.rule_id,
                    "path": self.path,
                    "line": self.line,
                    "title": self.title,
                }
            )
        )[:16]

    def with_status(self, status: FindingStatus, verification_ref: str) -> "Finding":
        """Return a copy with a new lifecycle status tied to a verification ref."""
        return Finding(
            scanner=self.scanner,
            rule_id=self.rule_id,
            severity=self.severity,
            path=self.path,
            line=self.line,
            title=self.title,
            description=self.description,
            redacted_excerpt=self.redacted_excerpt,
            status=status,
            verification_ref=verification_ref,
            created_at=self.created_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "finding_id": self.finding_id,
            "scanner": self.scanner,
            "rule_id": self.rule_id,
            "severity": int(self.severity),
            "path": self.path,
            "line": self.line,
            "title": self.title,
            "description": self.description,
            "redacted_excerpt": self.redacted_excerpt,
            "status": self.status.value,
            "verification_ref": self.verification_ref,
            "created_at": self.created_at,
        }


class FindingsBundle:
    """Deduplicated, digest-sealed collection of findings."""

    def __init__(self, findings: list[Finding] | None = None) -> None:
        self._findings: dict[str, Finding] = {}
        for f in findings or []:
            self.add(f)

    def add(self, finding: Finding) -> None:
        if finding.finding_id in self._findings:
            return  # dedupe identical (scanner, rule, path, line, title)
        self._findings[finding.finding_id] = finding

    def apply_verification(
        self, finding_id: str, status: FindingStatus, verification_ref: str
    ) -> None:
        if status == FindingStatus.CANDIDATE:
            raise ValueError("apply_verification cannot move a finding back to CANDIDATE")
        current = self._findings.get(finding_id)
        if current is None:
            raise KeyError(f"unknown finding_id: {finding_id}")
        self._findings[finding_id] = current.with_status(status, verification_ref)

    @property
    def findings(self) -> list[Finding]:
        return sorted(self._findings.values(), key=lambda f: (int(f.severity) * -1, f.path, f.line))

    def count_by_status(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for f in self._findings.values():
            counts[f.status.value] = counts.get(f.status.value, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "findings": [f.to_dict() for f in self.findings],
            "count_by_status": self.count_by_status(),
        }

    def digest(self) -> str:
        """SHA-256 over the canonical serialisation — tamper-evident bundle."""
        return sha256_text(canonical_json(self.to_dict()))
