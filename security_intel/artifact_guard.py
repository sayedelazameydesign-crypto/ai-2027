"""Belt-and-braces leak check for generated Security Intelligence artifacts.

Runs the repository's authoritative secret engine (``scripts/secret_scan.py``)
over the files that are about to be published (findings JSON, dashboard HTML)
and reports any credential-shaped content by file, line and rule only — never
the value. The CI workflow runs this before ``upload-artifact`` and fails the
job on any hit, so a regression in a scanner's redaction cannot silently ship
a secret inside a workflow artifact.
"""

from __future__ import annotations

from pathlib import Path

from .scanners import _load_secret_engine


def find_secret_shapes(paths: list[str | Path]) -> list[str]:
    """Return ``"<file>:<line> <rule>"`` for every credential-shaped hit."""
    engine = _load_secret_engine()
    hits: list[str] = []
    for raw in paths:
        path = Path(raw)
        text = path.read_text(encoding="utf-8", errors="replace")
        for finding in engine.scan_text(text, path.name):
            hits.append(f"{path.name}:{finding.line} {finding.rule}")
    return hits
