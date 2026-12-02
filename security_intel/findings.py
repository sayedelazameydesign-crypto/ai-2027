"""Finding model with an evidence-backed lifecycle.

A scanner (or any model) output is NEVER a confirmed vulnerability on its own.
Every finding starts as a heuristic ``CANDIDATE``. Moving it to ``CONFIRMED``,
``REJECTED`` or ``REMEDIATED`` requires a structured :class:`VerificationRecord`
whose reference is a *checkable pointer to evidence* — not free text:

* ``test``    — a repository test node id ``path/test_x.py::Class::test_name``.
                When applied to a bundle it is checked against the checkout:
                the file must exist inside the repo and define the test.
* ``ci_run``  — a GitHub Actions run (or job) URL in THIS repository.
* ``review``  — a GitHub pull-request review / review-comment / issue-comment
                URL in THIS repository.
* ``commit``  — a full 40-hex commit URL in THIS repository (REMEDIATED only).

Honest scope: this module runs offline at $0, so it validates the *shape and
locality* of each reference (and, for ``test``, its existence in the checkout);
it does not fetch GitHub to prove that a run passed or that a review says what
it claims. The reference is therefore independently checkable by a human, and
``verified_by`` is recorded as a claim, not as authenticated identity.

Lifecycle transitions are constrained: CANDIDATE -> CONFIRMED | REJECTED, and
CONFIRMED -> REMEDIATED. Known test fixtures are NOT rejected: they keep their
``CANDIDATE`` status and are tagged separately with ``fixture_id`` from the
exact-fingerprint registry (:mod:`security_intel.known_fixtures`).

Secret-looking content never enters this model unmasked: scanners only pass the
authoritative engine's masked form (or nothing at all).
"""

from __future__ import annotations

from . import _kernel_path as _bootstrap_kernel  # noqa: F401

import ast
import re
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any

from kernel2027 import canonical_json, require_safe_id, sha256_text, utc_now

#: The only repository whose CI runs / reviews / commits count as evidence.
#: Pinned: ``VerificationRecord`` does not accept a caller-supplied repository,
#: and the URL patterns below are compiled once from this value at import time.
DEFAULT_EVIDENCE_REPO = "sayedelazameydesign-crypto/ai-2027"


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


class VerificationKind(str, Enum):
    TEST = "test"
    CI_RUN = "ci_run"
    REVIEW = "review"
    COMMIT = "commit"


#: Which evidence kinds may justify which target status.
ALLOWED_EVIDENCE: dict[FindingStatus, frozenset[VerificationKind]] = {
    FindingStatus.CONFIRMED: frozenset({VerificationKind.TEST, VerificationKind.CI_RUN, VerificationKind.REVIEW}),
    FindingStatus.REJECTED: frozenset({VerificationKind.TEST, VerificationKind.CI_RUN, VerificationKind.REVIEW}),
    FindingStatus.REMEDIATED: frozenset({VerificationKind.COMMIT, VerificationKind.CI_RUN}),
}

#: Allowed lifecycle transitions.
ALLOWED_TRANSITIONS: dict[FindingStatus, frozenset[FindingStatus]] = {
    FindingStatus.CANDIDATE: frozenset({FindingStatus.CONFIRMED, FindingStatus.REJECTED}),
    FindingStatus.CONFIRMED: frozenset({FindingStatus.REMEDIATED}),
    FindingStatus.REJECTED: frozenset(),
    FindingStatus.REMEDIATED: frozenset(),
}

_GITHUB_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$")
_TEST_NODE = re.compile(
    r"^(?P<path>[A-Za-z0-9_\-./]+\.py)::(?:(?P<cls>[A-Za-z_][A-Za-z0-9_]*)::)?(?P<name>test[A-Za-z0-9_]*)$"
)


def _repo_url_patterns(repo: str) -> dict[VerificationKind, re.Pattern[str]]:
    base = r"https://github\.com/" + re.escape(repo)
    return {
        VerificationKind.CI_RUN: re.compile(base + r"/actions/runs/\d{6,}(?:/job/\d{6,})?$"),
        VerificationKind.REVIEW: re.compile(
            base + r"/pull/\d+#(?:pullrequestreview-\d+|discussion_r\d+|issuecomment-\d+)$"
        ),
        VerificationKind.COMMIT: re.compile(base + r"/commit/[0-9a-f]{40}$"),
    }


#: Evidence URL patterns for the pinned repository (not caller-configurable).
_EVIDENCE_URL_PATTERNS = _repo_url_patterns(DEFAULT_EVIDENCE_REPO)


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
class VerificationRecord:
    """Structured, checkable evidence for a lifecycle transition."""

    kind: VerificationKind
    reference: str
    verified_by: str
    verified_at: str = field(default_factory=utc_now)
    #: Not an ``__init__`` argument: evidence can only come from the pinned repo.
    repo: str = field(default=DEFAULT_EVIDENCE_REPO, init=False)

    def __post_init__(self) -> None:
        if self.repo != DEFAULT_EVIDENCE_REPO:
            raise ValueError("VerificationRecord evidence must come from the pinned repository")
        if not isinstance(self.kind, VerificationKind):
            raise ValueError("VerificationRecord.kind must be a VerificationKind")
        if not _GITHUB_LOGIN.match(self.verified_by or ""):
            raise ValueError("VerificationRecord.verified_by must be a GitHub login")
        if not _ISO_UTC.match(self.verified_at or ""):
            raise ValueError("VerificationRecord.verified_at must be an ISO-8601 UTC timestamp")
        ref = (self.reference or "").strip()
        if ref != self.reference or not ref:
            raise ValueError("VerificationRecord.reference must be a non-blank, trimmed pointer")
        if self.kind == VerificationKind.TEST:
            match = _TEST_NODE.match(ref)
            if match is None:
                raise ValueError("test reference must be 'path/test_x.py::[Class::]test_name'")
            _safe_relative(match.group("path"))
        else:
            if _EVIDENCE_URL_PATTERNS[self.kind].match(ref) is None:
                raise ValueError(
                    f"{self.kind.value} reference must be a {self.kind.value} URL in "
                    f"github.com/{DEFAULT_EVIDENCE_REPO}"
                )

    def check_against_checkout(self, repo_root: str | Path) -> None:
        """For ``test`` evidence: the file must exist in the checkout and define the test."""
        if self.kind != VerificationKind.TEST:
            return
        match = _TEST_NODE.match(self.reference)
        assert match is not None  # validated in __post_init__
        root = Path(repo_root).resolve()
        target = (root / match.group("path")).resolve()
        if root not in target.parents or not target.is_file():
            raise ValueError("test reference does not point to a test file in this checkout")
        tree = ast.parse(target.read_text(encoding="utf-8"), filename=str(target))
        cls_name, test_name = match.group("cls"), match.group("name")
        scope: list[ast.stmt] = tree.body
        if cls_name:
            classes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name]
            if not classes:
                raise ValueError("test reference class not found in the referenced file")
            scope = classes[0].body
        if not any(
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == test_name for n in scope
        ):
            raise ValueError("test reference function not found in the referenced file")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "reference": self.reference,
            "verified_by": self.verified_by,
            "verified_at": self.verified_at,
            "repo": self.repo,
        }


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
    verification: VerificationRecord | None = None
    fixture_id: str | None = None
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
        if self.status == FindingStatus.CANDIDATE:
            if self.verification is not None:
                raise ValueError("a CANDIDATE carries no verification record")
        else:
            if not isinstance(self.verification, VerificationRecord):
                raise ValueError(
                    f"{self.status.value} requires a structured VerificationRecord "
                    "(test / ci_run / review / commit evidence), not free text"
                )
            if self.verification.kind not in ALLOWED_EVIDENCE[self.status]:
                raise ValueError(
                    f"{self.verification.kind.value} evidence cannot justify {self.status.value}"
                )
        if self.fixture_id is not None and not re.fullmatch(r"[0-9a-f]{16}", self.fixture_id):
            raise ValueError("Finding.fixture_id must be a 16-hex fixture fingerprint prefix")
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

    def with_status(
        self,
        status: FindingStatus,
        verification: VerificationRecord,
        *,
        repo_root: str | Path | None = None,
    ) -> "Finding":
        """Return a copy with a new lifecycle status tied to structured evidence."""
        if not isinstance(verification, VerificationRecord):
            raise ValueError("with_status requires a VerificationRecord, not free text")
        if status not in ALLOWED_TRANSITIONS[self.status]:
            raise ValueError(f"illegal lifecycle transition {self.status.value} -> {status.value}")
        if verification.kind == VerificationKind.TEST:
            if repo_root is None:
                raise ValueError("test evidence must be checked against a repo checkout (repo_root)")
            verification.check_against_checkout(repo_root)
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
            verification=verification,
            fixture_id=self.fixture_id,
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
            "verification": self.verification.to_dict() if self.verification else None,
            "fixture_id": self.fixture_id,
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
        self,
        finding_id: str,
        status: FindingStatus,
        verification: VerificationRecord,
        *,
        repo_root: str | Path | None = None,
    ) -> None:
        if status == FindingStatus.CANDIDATE:
            raise ValueError("apply_verification cannot move a finding back to CANDIDATE")
        current = self._findings.get(finding_id)
        if current is None:
            raise KeyError(f"unknown finding_id: {finding_id}")
        self._findings[finding_id] = current.with_status(status, verification, repo_root=repo_root)

    @property
    def findings(self) -> list[Finding]:
        return sorted(self._findings.values(), key=lambda f: (int(f.severity) * -1, f.path, f.line))

    def count_by_status(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for f in self._findings.values():
            counts[f.status.value] = counts.get(f.status.value, 0) + 1
        return counts

    def known_fixture_count(self) -> int:
        return sum(1 for f in self._findings.values() if f.fixture_id is not None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "2.0",
            "findings": [f.to_dict() for f in self.findings],
            "count_by_status": self.count_by_status(),
            "known_fixture_candidates": self.known_fixture_count(),
        }

    def digest(self) -> str:
        """SHA-256 over the canonical serialisation — tamper-evident bundle."""
        return sha256_text(canonical_json(self.to_dict()))
