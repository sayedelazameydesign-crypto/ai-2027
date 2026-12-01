"""Bound Starsessions' server-side memory adapter and prevent revoked-ID resurrection.

No OAuth, cookie or CSRF cryptography lives here. This is single-process pre-prod
storage only: restarting drops all logins. Revocation tombstones remain until
restart so a concurrent response cannot rewrite a revoked session into existence.
Capacity exhaustion refuses new session writes rather than evicting tombstones.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from starsessions.stores.base import SessionStore


@dataclass
class _Entry:
    payload: bytes
    expires: float
    touched: float


class BrowserSessions(SessionStore):
    """Adapt the maintained session middleware to bounded, expiring local storage."""

    def __init__(
        self,
        *,
        idle_seconds: int = 1800,
        absolute_seconds: int = 28_800,
        capacity: int = 512,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Set finite pre-prod limits; capacity includes revocation tombstones."""
        self.idle_seconds = idle_seconds
        self.absolute_seconds = absolute_seconds
        self.capacity = capacity
        self.clock = clock
        self.entries: dict[str, _Entry | None] = {}

    @property
    def full(self) -> bool:
        """Report refusal posture without evicting old revoked identifiers."""
        return len(self.entries) >= self.capacity

    async def read(self, session_id: str, lifetime: int) -> bytes:
        """Load unexpired state; unknown, expired and revoked IDs are anonymous."""
        entry = self.entries.get(session_id)
        if entry is None:
            return b""
        now = self.clock()
        if now >= entry.expires or now - entry.touched >= self.idle_seconds:
            self.entries[session_id] = None
            return b""
        entry.touched = now
        return entry.payload

    async def write(self, session_id: str, data: bytes, lifetime: int, ttl: int) -> str:
        """Store middleware state without reviving revoked, expired or oversized IDs."""
        now = self.clock()
        entry = self.entries.get(session_id)
        if session_id in self.entries and (
            entry is None or now >= entry.expires or now - entry.touched >= self.idle_seconds
        ):
            self.entries[session_id] = None
            return session_id
        if ttl <= 0 or len(data) > 32_768 or (entry is None and self.full):
            return session_id
        expires = min(now + ttl, now + self.absolute_seconds)
        if entry is not None:
            expires = min(expires, entry.expires)
        self.entries[session_id] = _Entry(data, expires, now)
        return session_id

    def consume(self, session_id: str | None) -> bool:
        """Atomically claim a pending login before awaiting Google's token endpoint."""
        if session_id is None:
            return False
        entry = self.entries.get(session_id)
        if entry is None:
            return False
        now = self.clock()
        self.entries[session_id] = None
        return now < entry.expires and now - entry.touched < self.idle_seconds

    async def remove(self, session_id: str) -> None:
        """Revoke known sessions permanently for this process, including in-flight writers."""
        if session_id in self.entries:
            self.entries[session_id] = None
