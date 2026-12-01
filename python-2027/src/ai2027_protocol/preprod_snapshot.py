"""Snapshot stopped, synthetic Studio fixtures without copying SQLite WAL files.

This experiment refuses unmarked directories and is NOT an online backup API.
The drill owns all writers and stops them before calling this module. A future
live backup requires coordinated quiescence across all application writers.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Literal

from pydantic import Field

from .contracts import StrictModel
from .preprod_storage import (
    FIXTURE_MARKER,
    FIXTURE_MARKER_NAME,
    MAX_OBJECT_BYTES,
    LocalObjectStore,
    PreprodStorageError,
    require_preprod_storage,
    validate_object_key,
)

MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOT_FILES = 10_000
SQLITE_HEADER = b"SQLite format 3\x00"


class SnapshotEntry(StrictModel):
    """Describe one restored file, not the source database's physical WAL layout."""

    path: str = Field(min_length=1, max_length=1024)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0, le=MAX_OBJECT_BYTES)
    kind: Literal["file", "sqlite"]


class SnapshotManifest(StrictModel):
    """Version the offline fixture format and bound untrusted manifest allocations."""

    version: Literal[1] = 1
    scope: Literal["offline-preprod-fixture"] = "offline-preprod-fixture"
    directories: tuple[str, ...] = Field(max_length=MAX_SNAPSHOT_FILES)
    entries: tuple[SnapshotEntry, ...] = Field(min_length=1, max_length=MAX_SNAPSHOT_FILES)


class SnapshotReceipt(StrictModel):
    """Return the independently retained digest required before any restore."""

    manifest_sha256: str
    files: int
    sqlite_databases: int
    bytes: int


def _inventory(root: Path) -> tuple[list[str], list[str]]:
    files: list[str] = []
    directories: list[str] = []
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in sorted(dirs + names):
            path = Path(parent) / name
            metadata = path.lstat()
            relative = path.relative_to(root).as_posix()
            validate_object_key(relative)
            if stat.S_ISDIR(metadata.st_mode):
                directories.append(relative)
            elif stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1:
                if metadata.st_size > MAX_OBJECT_BYTES:
                    raise PreprodStorageError("Source object exceeds size limit.")
                files.append(relative)
            else:
                raise PreprodStorageError("Links and special source files are refused.")
            if len(files) + len(directories) > MAX_SNAPSHOT_FILES:
                raise PreprodStorageError("Source inventory exceeds limit.")
    return sorted(files), sorted(directories)


def _sqlite_copy(source: Path, target: Path) -> None:
    deadline = time.monotonic() + 5.0

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() > deadline:
            raise PreprodStorageError("SQLite snapshot timed out; stop all writers first.")

    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as src,
        closing(sqlite3.connect(target)) as dst,
    ):
        src.backup(dst, pages=128, progress=progress, sleep=0.01)
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise PreprodStorageError("Source SQLite integrity check failed.")
        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        dst.execute("PRAGMA journal_mode=DELETE")
    target.chmod(0o600)


def snapshot_offline_fixture(source: Path, destination: Path) -> SnapshotReceipt:
    """Publish a bounded fixture bundle after its controlled writers have stopped."""
    require_preprod_storage()
    if source.is_symlink() or destination.is_symlink():
        raise PreprodStorageError("Linked roots are refused.")
    source, destination = source.resolve(), destination.resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise PreprodStorageError("Source and snapshot must be disjoint.")
    if destination.exists():
        raise PreprodStorageError("Snapshot destination must not exist.")
    if not source.is_dir():
        raise PreprodStorageError("Source fixture must already exist.")
    source_store = LocalObjectStore(source)
    if source_store.get(FIXTURE_MARKER_NAME) != FIXTURE_MARKER:
        raise PreprodStorageError("Only explicitly marked offline fixtures are supported.")
    files, directories = _inventory(source)
    databases: set[str] = set()
    for name in files:
        path = source / name
        with path.open("rb") as stream:
            header = stream.read(16)
        if header == SQLITE_HEADER:
            databases.add(name)
        elif path.suffix in {".db", ".sqlite", ".sqlite3"}:
            raise PreprodStorageError("Invalid SQLite source header.")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".preprod-snapshot-", dir=destination.parent))
    try:
        objects = LocalObjectStore(stage / "data")
        for directory in directories:
            (objects.root / directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        entries: list[SnapshotEntry] = []
        total = 0
        for name in files:
            if name.endswith(("-wal", "-shm", "-journal")):
                main = name.rsplit("-", 1)[0]
                if main not in databases:
                    raise PreprodStorageError("Orphan database sidecar refused.")
                continue
            if name in databases:
                target = objects.root / name
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                _sqlite_copy(source / name, target)
                payload = objects.get(name)
            else:
                payload = source_store.get(name)
                objects.put(name, payload)
            total += len(payload)
            if total > MAX_SNAPSHOT_BYTES:
                raise PreprodStorageError("Snapshot exceeds the total size limit.")
            entries.append(
                SnapshotEntry(
                    path=name,
                    sha256=hashlib.sha256(payload).hexdigest(),
                    size=len(payload),
                    kind="sqlite" if name in databases else "file",
                )
            )
        manifest = SnapshotManifest(directories=tuple(directories), entries=tuple(entries))
        manifest_bytes = manifest.model_dump_json(indent=2).encode()
        LocalObjectStore(stage).put("manifest.json", manifest_bytes)
        os.rename(stage, destination)
        return SnapshotReceipt(
            manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            files=len(entries),
            sqlite_databases=len(databases),
            bytes=total,
        )
    finally:
        if stage.exists():
            shutil.rmtree(stage)
