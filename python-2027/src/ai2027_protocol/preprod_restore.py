"""Independently verify fixture bundles before restoring into a clean directory.

The verifier never calls the snapshot writer, its inventory routine or its object
store. The manifest digest must be retained outside the bundle; a digest inside
an attacker-editable bundle would not detect manifest replacement.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from .preprod_snapshot import MAX_SNAPSHOT_BYTES, MAX_SNAPSHOT_FILES, SnapshotManifest
from .preprod_storage import MAX_OBJECT_BYTES, PreprodStorageError, require_preprod_storage


def _safe_name(name: str) -> None:
    path = PurePosixPath(name)
    if (
        name in {"", "."}
        or path.is_absolute()
        or path.as_posix() != name
        or ".." in path.parts
        or any(char in name for char in ("\\", ":", "\x00"))
        or any(ord(char) < 32 for char in name)
    ):
        raise PreprodStorageError("Unsafe manifest path.")


def _verify_tree(root: Path, manifest: SnapshotManifest) -> None:
    """Re-read exact file membership, hashes and SQLite integrity independently."""
    expected: dict[str, tuple[int, str, str]] = {}
    directories = set(manifest.directories)
    if len(directories) != len(manifest.directories):
        raise PreprodStorageError("Duplicate manifest directory.")
    for directory in directories:
        _safe_name(directory)
    for entry in manifest.entries:
        _safe_name(entry.path)
        if entry.path in expected or entry.path in directories:
            raise PreprodStorageError("Duplicate or conflicting manifest path.")
        expected[entry.path] = (entry.size, entry.sha256, entry.kind)
    seen: set[str] = set()
    seen_dirs: set[str] = set()
    total = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = Path(parent) / name
            metadata = path.lstat()
            relative = path.relative_to(root).as_posix()
            if stat.S_ISDIR(metadata.st_mode):
                seen_dirs.add(relative)
            elif stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1:
                if relative not in expected:
                    raise PreprodStorageError("Unlisted snapshot file.")
                size, digest, kind = expected[relative]
                if metadata.st_size != size or size > MAX_OBJECT_BYTES:
                    raise PreprodStorageError("Snapshot size mismatch.")
                total += size
                if total > MAX_SNAPSHOT_BYTES:
                    raise PreprodStorageError("Snapshot exceeds total size limit.")
                with path.open("rb") as stream:
                    payload = stream.read(MAX_OBJECT_BYTES + 1)
                if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
                    raise PreprodStorageError("Snapshot hash mismatch.")
                if kind == "sqlite":
                    try:
                        with closing(
                            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
                        ) as database:
                            if database.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                                raise PreprodStorageError("Restored SQLite integrity failed.")
                    except sqlite3.DatabaseError as exc:
                        raise PreprodStorageError("Invalid SQLite snapshot.") from exc
                seen.add(relative)
            else:
                raise PreprodStorageError("Links and special snapshot files are refused.")
            if len(seen) + len(seen_dirs) > MAX_SNAPSHOT_FILES:
                raise PreprodStorageError("Snapshot inventory exceeds limit.")
    if seen != set(expected) or seen_dirs != directories:
        raise PreprodStorageError("Snapshot membership mismatch.")


def verify_snapshot(bundle: Path, *, expected_manifest_sha256: str) -> SnapshotManifest:
    """Verify the pinned manifest and data without trusting the writer's receipt alone."""
    require_preprod_storage()
    if bundle.is_symlink() or not bundle.is_dir():
        raise PreprodStorageError("Invalid snapshot directory.")
    bundle = bundle.resolve()
    if {path.name for path in bundle.iterdir()} != {"manifest.json", "data"}:
        raise PreprodStorageError("Unexpected snapshot root contents.")
    manifest_path = bundle / "manifest.json"
    metadata = manifest_path.lstat()
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_nlink != 1
        or metadata.st_size > 2 * 1024 * 1024
        or (bundle / "data").is_symlink()
        or not (bundle / "data").is_dir()
    ):
        raise PreprodStorageError("Invalid manifest or data root.")
    payload = manifest_path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected_manifest_sha256:
        raise PreprodStorageError("Pinned manifest digest mismatch.")
    manifest = SnapshotManifest.model_validate_json(payload)
    _verify_tree(bundle / "data", manifest)
    return manifest


def restore_snapshot(
    bundle: Path, destination: Path, *, expected_manifest_sha256: str
) -> SnapshotManifest:
    """Stage, reverify and publish to an absent destination; never overwrite state."""
    manifest = verify_snapshot(bundle, expected_manifest_sha256=expected_manifest_sha256)
    if destination.is_symlink():
        raise PreprodStorageError("Linked restore destination refused.")
    bundle, destination = bundle.resolve(), destination.resolve()
    if bundle == destination or bundle in destination.parents or destination in bundle.parents:
        raise PreprodStorageError("Snapshot and restore must be disjoint.")
    if destination.exists():
        raise PreprodStorageError("Restore destination must not exist.")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".preprod-restore-", dir=destination.parent))
    try:
        for directory in manifest.directories:
            (stage / directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        for entry in manifest.entries:
            target = stage / entry.path
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(bundle / "data" / entry.path, target)
            target.chmod(0o600)
        _verify_tree(stage, manifest)
        os.rename(stage, destination)
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)
