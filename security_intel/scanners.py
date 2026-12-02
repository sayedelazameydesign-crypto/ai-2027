"""Zero-dependency, read-only heuristic scanners for P0.

Honesty rules enforced here:
  * Every finding is a CANDIDATE heuristic — never a confirmed vulnerability.
  * Secret scanning DELEGATES to the repository's authoritative pre-commit
    engine (``scripts/secret_scan.py``): one pattern bank, one allowlist, one
    masking policy — no duplication. Its masked output is mapped into the
    unified Finding model; full values never surface.
  * The dangerous-construct scanner stores NO source excerpt at all. A matched
    line can carry a credential on the same line as a dynamic-evaluation call
    or a disabled-TLS-verification flag; persisting even a truncated copy would publish it in the
    JSON bundle, the HTML dashboard and the CI artifact. Location (path:line),
    rule id and description are enough to triage.
  * Known test fixtures are identified by an exact per-line fingerprint
    (:mod:`security_intel.known_fixtures`), computed in memory only; they keep
    CANDIDATE status and are merely tagged.
  * Filesystem access is read-only, size-capped, and skips VCS/dependency and
    binary directories.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from .findings import FindingsBundle, Finding, Severity
from .known_fixtures import match_fixture

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
    ".next", "dist", "build", "target",
}
MAX_FILE_BYTES = 512_000
TEXT_SUFFIXES = {
    ".py", ".js", ".ts", ".json", ".yml", ".yaml", ".md", ".html", ".css",
    ".toml", ".cfg", ".ini", ".sh", ".ps1", ".txt", ".sql", ".tsx", ".jsx",
}

_SECRET_ENGINE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "secret_scan.py"
_secret_engine: Any = None


def _load_secret_engine() -> Any:
    """Load the authoritative secret-scan engine (single source of patterns)."""
    global _secret_engine
    if _secret_engine is None:
        if not _SECRET_ENGINE_PATH.is_file():
            raise RuntimeError(f"authoritative secret engine missing: {_SECRET_ENGINE_PATH}")
        spec = importlib.util.spec_from_file_location("secret_scan_engine", _SECRET_ENGINE_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load secret_scan engine module")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _secret_engine = module
    return _secret_engine


def _compile(expr: str) -> re.Pattern[str]:
    return re.compile(expr)


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    severity: Severity
    title: str
    description: str
    pattern: re.Pattern[str]


DANGEROUS_RULES: tuple[_Rule, ...] = (
    _Rule("eval_or_exec", Severity.MEDIUM,
          "eval/exec usage",
          "Dynamic evaluation construct found; verify input provenance independently.",
          _compile(r"\b(?:eval|exec)\s*\(")),
    _Rule("pickle_loads", Severity.MEDIUM,
          "pickle deserialization",
          "pickle.loads can execute arbitrary code for attacker-controlled input.",
          _compile(r"pickle\.loads?\s*\(")),
    _Rule("subprocess_shell_true", Severity.MEDIUM,
          "subprocess with the shell option enabled",
          "Enabling the subprocess shell option allows command injection when inputs are not constant.",
          _compile(r"shell\s*=\s*True")),
    _Rule("yaml_unsafe_load", Severity.MEDIUM,
          "yaml.load without safe Loader",
          "yaml.load without SafeLoader can instantiate arbitrary objects.",
          _compile(r"yaml\.load\s*\((?![^)]*Loader)")),
    _Rule("tls_verify_disabled", Severity.HIGH,
          "TLS verification disabled",
          "Turning the requests verify option off disables certificate validation.",
          _compile(r"verify\s*=\s*False")),
)

# Rule titles/descriptions are copied into every finding, and committed reports
# are themselves scanned. They therefore must never match any rule pattern, or
# each regenerated report re-detects its own text (a feedback loop that grew the
# count 407 -> 557 between two regenerations). Enforced at import time.
for _r in DANGEROUS_RULES:
    for _other in DANGEROUS_RULES:
        if _other.pattern.search(_r.title) or _other.pattern.search(_r.description):
            raise RuntimeError(f"rule text of {_r.rule_id} matches pattern {_other.rule_id}")

# Engine severity -> unified Severity (engine 'warn' = review-only candidate).
_ENGINE_SEVERITY_MAP = {"high": Severity.CRITICAL, "warn": Severity.MEDIUM}


def _iter_text_files(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        yield path


class SecretPatternScanner:
    """Adapter over ``scripts/secret_scan.py`` (the authoritative engine).

    The engine owns the pattern bank, KNOWN_FAKE/placeholder allowlist and
    entropy filtering; this adapter maps its MASKED findings into the unified
    CANDIDATE model. Values stay masked exactly as the engine produces them.
    """

    scanner_id = "secret_scan"

    def scan(self, root: Path) -> FindingsBundle:
        engine = _load_secret_engine()
        bundle = FindingsBundle()
        for path in _iter_text_files(root):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            lines = text.splitlines()
            for engine_finding in engine.scan_text(text, rel):
                line_no = max(engine_finding.line, 1)
                line_text = lines[line_no - 1] if line_no <= len(lines) else ""
                bundle.add(
                    Finding(
                        scanner=self.scanner_id,
                        rule_id=engine_finding.rule,
                        severity=_ENGINE_SEVERITY_MAP.get(
                            engine_finding.severity, Severity.MEDIUM
                        ),
                        path=rel,
                        line=line_no,
                        title=f"Secret-shape candidate: {engine_finding.rule}",
                        description=(
                            "Matched by the repository's authoritative secret-scan "
                            "engine; value is masked. Verify provenance independently "
                            "before treating as a real exposure."
                        ),
                        redacted_excerpt=engine_finding.masked,
                        fixture_id=match_fixture(engine_finding.rule, rel, line_text),
                    )
                )
        return bundle


class DangerousPatternScanner:
    """Heuristic dangerous-construct matcher for CANDIDATE review only."""

    scanner_id = "code_scan"

    def scan(self, root: Path) -> FindingsBundle:
        bundle = FindingsBundle()
        for path in _iter_text_files(root):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = path.relative_to(root).as_posix()
            for line_no, line in enumerate(text.splitlines(), start=1):
                for rule in DANGEROUS_RULES:
                    if rule.pattern.search(line) is None:
                        continue
                    bundle.add(
                        Finding(
                            scanner=self.scanner_id,
                            rule_id=rule.rule_id,
                            severity=rule.severity,
                            path=rel,
                            line=line_no,
                            title=rule.title,
                            description=rule.description,
                            # Deliberately empty: raw source lines are never
                            # persisted (they may hold a secret on the same line).
                            redacted_excerpt="",
                            fixture_id=match_fixture(rule.rule_id, rel, line),
                        )
                    )
        return bundle


class WorkflowPermissionScanner:
    """Flags workflow files that lack an explicit top-level ``permissions:`` block.

    Text-level heuristic (no YAML dependency): a missing ``permissions:`` line
    is a CANDIDATE for human review, not a confirmed misconfiguration.
    """

    scanner_id = "workflow_scan"

    def scan(self, root: Path) -> FindingsBundle:
        bundle = FindingsBundle()
        workflows = root / ".github" / "workflows"
        if not workflows.is_dir():
            return bundle
        for path in sorted(workflows.glob("*.y*ml")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if re.search(r"^permissions\s*:", text, flags=re.MULTILINE) is None:
                bundle.add(
                    Finding(
                        scanner=self.scanner_id,
                        rule_id="missing_permissions_block",
                        severity=Severity.LOW,
                        path=path.relative_to(root).as_posix(),
                        line=1,
                        title="Workflow lacks explicit permissions block",
                        description=(
                            "No top-level 'permissions:' found; GitHub defaults may grant "
                            "broader token scopes than intended. Verify and pin scopes."
                        ),
                    )
                )
        return bundle


def run_full_scan(root: str | Path) -> FindingsBundle:
    """Run all P0 read-only scanners against ``root`` and merge the bundles."""
    root_path = Path(root)
    if not root_path.is_dir():
        raise NotADirectoryError(f"scan root is not a directory: {root_path}")
    bundle = FindingsBundle()
    for partial in (
        SecretPatternScanner().scan(root_path),
        DangerousPatternScanner().scan(root_path),
        WorkflowPermissionScanner().scan(root_path),
    ):
        for finding in partial.findings:
            bundle.add(finding)
    return bundle
