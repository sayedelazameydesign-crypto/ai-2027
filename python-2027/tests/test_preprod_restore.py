"""Hermetic local fixtures prove restore/refusal, never live R2 or OAuth access."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from ai2027_protocol import preprod_snapshot
from ai2027_protocol.preprod_drill import main, run_local_drill
from ai2027_protocol.preprod_restore import restore_snapshot, verify_snapshot
from ai2027_protocol.preprod_snapshot import snapshot_offline_fixture
from ai2027_protocol.preprod_storage import (
    FIXTURE_MARKER,
    FIXTURE_MARKER_NAME,
    DisabledS3ObjectStore,
    LocalObjectStore,
    ObjectStore,
    PreprodStorageError,
    validate_object_key,
)


@pytest.fixture(autouse=True)
def offline_preprod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI2027_PREPROD_STORAGE", "1")

    def deny_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("No network is permitted in local restore tests.")

    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)


def _source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    (source / FIXTURE_MARKER_NAME).write_bytes(FIXTURE_MARKER)
    (source / "nested").mkdir()
    (source / "nested" / "artifact.txt").write_text("العربية — fixture", encoding="utf-8")
    (source / "empty").mkdir()
    return source


def _bundle(tmp_path: Path) -> tuple[Path, str]:
    bundle = tmp_path / "bundle"
    receipt = snapshot_offline_fixture(_source(tmp_path), bundle)
    return bundle, receipt.manifest_sha256


def _amend(bundle: Path, change: Any) -> str:
    path = bundle / "manifest.json"
    data = json.loads(path.read_text())
    change(data)
    payload = json.dumps(data).encode()
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def test_storage_is_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI2027_PREPROD_STORAGE")
    with pytest.raises(PreprodStorageError, match="AI2027_PREPROD_STORAGE"):
        LocalObjectStore(tmp_path / "not-created")
    assert not (tmp_path / "not-created").exists()
    monkeypatch.setenv("AI2027_PREPROD_STORAGE", "true")
    with pytest.raises(PreprodStorageError):
        run_local_drill()


@pytest.mark.parametrize(
    "key", ["", ".", "../x", "/x", "a//b", "a/./b", "x/", "C:x", "a\\b", "x\n"]
)
def test_unsafe_keys_are_refused(key: str) -> None:
    with pytest.raises(PreprodStorageError):
        validate_object_key(key)


def test_local_object_contract_and_revoked_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: ObjectStore = LocalObjectStore(tmp_path / "objects")
    store.put("nested/notes.txt", b"first")
    store.put("nested/notes.txt", b"second")
    assert store.get("nested/notes.txt") == b"second"
    assert (tmp_path / "objects" / "nested" / "notes.txt").stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("AI2027_PREPROD_STORAGE", "0")
    with pytest.raises(PreprodStorageError):
        store.get("nested/notes.txt")


@pytest.mark.parametrize("operation", ["read", "write"])
def test_s3_branch_is_unconditionally_blocked(
    operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("R2_ACCESS_KEY_ID", "dummy-unused")
    monkeypatch.setenv("AI2027_ALLOW_CLOUD_STORAGE", "1")
    cloud: ObjectStore = DisabledS3ObjectStore()
    with pytest.raises(PreprodStorageError, match="BLOCKED"):
        if operation == "write":
            cloud.put("fixture", b"must never leave this process")
        else:
            cloud.get("fixture")


@pytest.mark.parametrize("linked", ["root", "file", "directory", "hardlink"])
def test_linked_object_storage_is_refused(tmp_path: Path, linked: str) -> None:
    root = tmp_path / "objects"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "file").write_bytes(b"fixture")
    if linked == "root":
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        with pytest.raises(PreprodStorageError):
            LocalObjectStore(alias)
        return
    if linked == "file":
        (root / "key").symlink_to(other / "file")
    elif linked == "directory":
        (root / "key").symlink_to(other, target_is_directory=True)
    else:
        os.link(other / "file", root / "key")
    store = LocalObjectStore(root)
    with pytest.raises(ValueError):
        store.get("key")


def test_roundtrip_preserves_empty_directories_and_hashes(tmp_path: Path) -> None:
    bundle, digest = _bundle(tmp_path)
    manifest = verify_snapshot(bundle, expected_manifest_sha256=digest)
    assert len(manifest.entries) == 2
    target = tmp_path / "restored"
    restore_snapshot(bundle, target, expected_manifest_sha256=digest)
    assert (target / "nested" / "artifact.txt").read_text() == "العربية — fixture"
    assert (target / "empty").is_dir()
    for entry in manifest.entries:
        assert hashlib.sha256((target / entry.path).read_bytes()).hexdigest() == entry.sha256


@pytest.mark.parametrize(
    "change", ["modify", "missing", "extra", "symlink", "hardlink", "manifest"]
)
def test_corruption_never_publishes_a_restore(tmp_path: Path, change: str) -> None:
    bundle, digest = _bundle(tmp_path)
    path = bundle / "data" / "nested" / "artifact.txt"
    if change == "modify":
        path.write_bytes(b"unexpected")
    elif change == "missing":
        path.unlink()
    elif change == "extra":
        (bundle / "data" / "unlisted").write_bytes(b"fixture")
    elif change == "symlink":
        path.unlink()
        path.symlink_to(bundle / "manifest.json")
    elif change == "hardlink":
        os.link(path, tmp_path / "alias")
    else:
        (bundle / "manifest.json").write_bytes(b"{}")
    target = tmp_path / "restored"
    with pytest.raises(ValueError):
        restore_snapshot(bundle, target, expected_manifest_sha256=digest)
    assert not target.exists()
    assert not list(tmp_path.glob(".preprod-restore-*"))


@pytest.mark.parametrize("bad_path", ["../escaped", "/absolute", "a\\b", "a/../b", ".", "a//b"])
def test_forged_manifest_paths_are_refused(tmp_path: Path, bad_path: str) -> None:
    bundle, _ = _bundle(tmp_path)
    digest = _amend(bundle, lambda data: data["entries"][0].update(path=bad_path))
    with pytest.raises(PreprodStorageError):
        restore_snapshot(bundle, tmp_path / "restored", expected_manifest_sha256=digest)
    assert not (tmp_path / "escaped").exists()


@pytest.mark.parametrize("duplicate", ["file", "directory"])
def test_duplicate_manifest_members_are_refused(tmp_path: Path, duplicate: str) -> None:
    bundle, _ = _bundle(tmp_path)

    def change(data: dict[str, Any]) -> None:
        field = "entries" if duplicate == "file" else "directories"
        data[field].append(data[field][0])

    digest = _amend(bundle, change)
    with pytest.raises(PreprodStorageError, match="Duplicate"):
        verify_snapshot(bundle, expected_manifest_sha256=digest)


def test_root_extras_and_missing_empty_directory_are_refused(tmp_path: Path) -> None:
    bundle, digest = _bundle(tmp_path)
    (bundle / "unexpected").write_bytes(b"fixture")
    with pytest.raises(PreprodStorageError, match="root contents"):
        verify_snapshot(bundle, expected_manifest_sha256=digest)
    (bundle / "unexpected").unlink()
    (bundle / "data" / "empty").rmdir()
    with pytest.raises(PreprodStorageError, match="membership"):
        verify_snapshot(bundle, expected_manifest_sha256=digest)


def test_existing_destination_is_preserved(tmp_path: Path) -> None:
    bundle, digest = _bundle(tmp_path)
    target = tmp_path / "existing"
    target.mkdir()
    (target / "keep").write_bytes(b"must survive")
    with pytest.raises(PreprodStorageError, match="must not exist"):
        restore_snapshot(bundle, target, expected_manifest_sha256=digest)
    assert (target / "keep").read_bytes() == b"must survive"


def test_invalid_sqlite_is_refused_even_with_a_matching_digest(tmp_path: Path) -> None:
    bundle, _ = _bundle(tmp_path)
    digest = _amend(bundle, lambda data: data["entries"][0].update(kind="sqlite"))
    with pytest.raises(PreprodStorageError, match="SQLite"):
        verify_snapshot(bundle, expected_manifest_sha256=digest)


@pytest.mark.parametrize(
    "invalid", ["unmarked", "bad-marker", "linked-file", "orphan-wal", "bad-db"]
)
def test_unsafe_sources_are_refused(tmp_path: Path, invalid: str) -> None:
    source = _source(tmp_path)
    if invalid == "unmarked":
        (source / FIXTURE_MARKER_NAME).unlink()
    elif invalid == "bad-marker":
        (source / FIXTURE_MARKER_NAME).write_bytes(b"not a fixture")
    elif invalid == "linked-file":
        (source / "linked").symlink_to(source / FIXTURE_MARKER_NAME)
    elif invalid == "orphan-wal":
        (source / "orphan-wal").write_bytes(b"unpaired")
    else:
        (source / "corrupt.db").write_bytes(b"not sqlite")
    with pytest.raises((ValueError, OSError)):
        snapshot_offline_fixture(source, tmp_path / "bundle")
    assert not (tmp_path / "bundle").exists()
    assert not list(tmp_path.glob(".preprod-snapshot-*"))


def test_snapshot_refuses_missing_or_overlapping_sources(tmp_path: Path) -> None:
    with pytest.raises(PreprodStorageError):
        snapshot_offline_fixture(tmp_path / "missing", tmp_path / "bundle")
    assert not (tmp_path / "missing").exists()
    source = _source(tmp_path)
    with pytest.raises(PreprodStorageError, match="disjoint"):
        snapshot_offline_fixture(source, source / "bundle")


def test_limits_refuse_oversized_objects_and_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ai2027_protocol.preprod_storage.MAX_OBJECT_BYTES", 2)
    store = LocalObjectStore(tmp_path / "objects")
    with pytest.raises(PreprodStorageError, match="size"):
        store.put("large", b"123")
    (tmp_path / "objects" / "large").write_bytes(b"123")
    with pytest.raises(PreprodStorageError, match="oversized"):
        store.get("large")
    monkeypatch.setattr("ai2027_protocol.preprod_storage.MAX_OBJECT_BYTES", 16 * 1024 * 1024)
    monkeypatch.setattr(preprod_snapshot, "MAX_SNAPSHOT_BYTES", 1)
    with pytest.raises(PreprodStorageError, match="total size"):
        snapshot_offline_fixture(_source(tmp_path), tmp_path / "bundle")
    assert not (tmp_path / "bundle").exists()


def test_restore_cleans_up_after_copy_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle, digest = _bundle(tmp_path)

    def broken_copy(*args: Any, **kwargs: Any) -> None:
        raise OSError("injected local disk failure")

    monkeypatch.setattr("ai2027_protocol.preprod_restore.shutil.copyfile", broken_copy)
    with pytest.raises(OSError):
        restore_snapshot(bundle, tmp_path / "restored", expected_manifest_sha256=digest)
    assert not (tmp_path / "restored").exists()
    assert not list(tmp_path.glob(".preprod-restore-*"))


def test_sqlite_backup_timeout_refuses_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path)
    connection = sqlite3.connect(source / "probe.db")
    connection.execute("CREATE TABLE test (id INTEGER)")
    connection.close()
    clock = iter([0.0, 6.0, 6.0])
    monkeypatch.setattr("ai2027_protocol.preprod_snapshot.time.monotonic", lambda: next(clock))
    with pytest.raises(PreprodStorageError, match="timed out"):
        snapshot_offline_fixture(source, tmp_path / "bundle")
    assert not (tmp_path / "bundle").exists()


def test_real_kernel_and_crashed_wal_fixture_restore_without_network() -> None:
    report = run_local_drill()
    assert report["verdict"] == "PASS"
    assert all(report["checks"].values())
    assert report["sqlite_rows"] == 100
    assert report["snapshot"]["sqlite_databases"] == 1
    assert report["snapshot"]["files"] >= 7


def test_cli_report_and_fail_closed_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["preprod-drill", "--report", str(target)])
    assert main() == 0
    assert json.loads(target.read_text())["verdict"] == "PASS"
    monkeypatch.delenv("AI2027_PREPROD_STORAGE")
    assert main() == 2
