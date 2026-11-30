"""Keep the local restore experiment isolated from real credentials and paid storage.

This is not a replacement for SessionStore or a distributed database. The local
object interface stages offline fixture snapshots only. The S3 branch is a hard
refusal, not a live adapter: no SDK, credentials or network are touched.
"""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path, PurePosixPath
from typing import Protocol

from .security import resolve_safe_path

MAX_OBJECT_BYTES = 16 * 1024 * 1024
FIXTURE_MARKER = b'{"scope":"offline-preprod-fixture","version":1}\n'
FIXTURE_MARKER_NAME = ".preprod-fixture.json"


class PreprodStorageError(ValueError):
    """Refuse an unsafe or unapproved local storage operation."""


def require_preprod_storage() -> None:
    """Require an explicit flag without enabling any application HTTP route."""
    if os.environ.get("AI2027_PREPROD_STORAGE") != "1":
        raise PreprodStorageError("Set AI2027_PREPROD_STORAGE=1 for the offline fixture drill.")


def validate_object_key(key: str) -> None:
    """Reject traversal, normalization ambiguities and platform-specific paths."""
    path = PurePosixPath(key)
    if (
        key in {"", "."}
        or len(key) > 1024
        or path.is_absolute()
        or path.as_posix() != key
        or any(part in {".", ".."} for part in path.parts)
        or any(char in key for char in ("\\", ":", "\x00"))
        or any(ord(char) < 32 for char in key)
    ):
        raise PreprodStorageError("Invalid object key.")


class ObjectStore(Protocol):
    """Bounded immutable-object staging contract, not a transaction coordinator."""

    def put(self, key: str, data: bytes) -> None:
        """Publish bytes under a canonical relative key."""
        ...

    def get(self, key: str) -> bytes:
        """Read one bounded object without following links."""
        ...


class LocalObjectStore:
    """Stage fixture objects on an owner-controlled local filesystem."""

    def __init__(self, root: Path) -> None:
        """Reject links before creating an explicitly opted-in local store."""
        require_preprod_storage()
        if root.is_symlink():
            raise PreprodStorageError("Linked store roots are refused.")
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _target(self, key: str) -> Path:
        require_preprod_storage()
        validate_object_key(key)
        target = resolve_safe_path(self.root, key)
        candidate = self.root
        for part in PurePosixPath(key).parts:
            candidate /= part
            if candidate.is_symlink():
                raise PreprodStorageError("Linked store paths are refused.")
        if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
            raise PreprodStorageError("Objects must be regular, unlinked files.")
        return target

    def put(self, key: str, data: bytes) -> None:
        """Atomically publish one bounded object; callers control snapshot commits."""
        if len(data) > MAX_OBJECT_BYTES:
            raise PreprodStorageError("Object exceeds the local size limit.")
        target = self._target(key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".preprod-object-", dir=target.parent)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        """Read only a regular bounded object from the private staging directory."""
        target = self._target(key)
        metadata = target.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_OBJECT_BYTES:
            raise PreprodStorageError("Invalid or oversized object.")
        with target.open("rb") as stream:
            data = stream.read(MAX_OBJECT_BYTES + 1)
        if len(data) > MAX_OBJECT_BYTES:
            raise PreprodStorageError("Object grew beyond the size limit.")
        return data


class DisabledS3ObjectStore:
    """Represent the cloud branch while refusing it before any network operation."""

    def put(self, key: str, data: bytes) -> None:
        """Refuse cloud writes even if credentials or a caller flag are present."""
        raise PreprodStorageError("BLOCKED: external storage billing prevention is unverified.")

    def get(self, key: str) -> bytes:
        """Refuse cloud reads too; reads and requests may also be billable."""
        raise PreprodStorageError("BLOCKED: external storage billing prevention is unverified.")
