"""Owner-local quarantined metadata history, separate from the runtime model catalog."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .hub_intelligence import HubModelCandidate


class HubCandidateStore:
    """Explicit local SQLite store; no approval, routing mutation, cloud sync or raw cards."""

    def __init__(self, path: Path) -> None:
        """Open an operator-selected new or compatible private metadata database."""
        path = path.absolute()
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError("Candidate storage must not traverse symlinks.")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = path
        with self._connection() as connection:
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            if (
                version not in {0, 1}
                or (version == 0 and tables)
                or (version == 1 and {row[0] for row in tables} != {"hub_candidate_observations"})
            ):
                raise ValueError("Unsupported or nonempty foreign candidate database.")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS hub_candidate_observations "
                "(digest TEXT PRIMARY KEY, repository_id TEXT NOT NULL, "
                "revision TEXT NOT NULL, observed_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute("PRAGMA user_version=1")
        path.chmod(0o600)

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            with connection:
                yield connection
        finally:
            connection.close()

    def record(self, candidate: HubModelCandidate) -> str:
        """Commit a content-bound observation; identical insertion is idempotent."""
        digest = candidate.observation_digest
        with self._connection() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO hub_candidate_observations VALUES (?, ?, ?, ?, ?)",
                (
                    digest,
                    candidate.repository_id,
                    candidate.revision,
                    candidate.observed_at.isoformat(),
                    candidate.model_dump_json(),
                ),
            )
        # Re-read committed bytes and schema; a corrupted existing row is never silently accepted.
        if self.get(digest) != candidate:
            raise ValueError("Candidate readback mismatch.")
        return digest

    def get(self, digest: str) -> HubModelCandidate:
        """Revalidate and hash a committed observation; absence is not success."""
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid observation digest.")
        with self._connection() as connection:
            row = connection.execute(
                "SELECT payload FROM hub_candidate_observations WHERE digest=?", (digest,)
            ).fetchone()
        if row is None:
            raise KeyError("Candidate observation not found.")
        candidate = HubModelCandidate.model_validate_json(row[0])
        if candidate.observation_digest != digest:
            raise ValueError("Candidate observation digest mismatch.")
        return candidate

    def observations(self, repository_id: str, *, limit: int = 20) -> tuple[str, ...]:
        """List bounded observation references, not a ranked or approved model catalog."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("History limit must be 1-100.")
        with self._connection() as connection:
            return tuple(
                row[0]
                for row in connection.execute(
                    "SELECT digest FROM hub_candidate_observations WHERE repository_id=? "
                    "ORDER BY observed_at DESC, digest LIMIT ?",
                    (repository_id, limit),
                )
            )
