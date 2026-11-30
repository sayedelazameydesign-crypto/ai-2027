"""Run a local, destructive-to-fixtures-only restore drill without cloud accounts.

A child process commits SQLite WAL transactions and exits without clean database
shutdown. It has exited before snapshotting. After publication the entire source
fixture is deleted, then a fresh store, file hashes, ledger and SQL rows are read
from the restored copy. This does not prove remote durability or online backups.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from .bridges import KernelSandboxBridge
from .preprod_restore import restore_snapshot, verify_snapshot
from .preprod_snapshot import snapshot_offline_fixture
from .preprod_storage import (
    FIXTURE_MARKER,
    FIXTURE_MARKER_NAME,
    DisabledS3ObjectStore,
    PreprodStorageError,
    require_preprod_storage,
)
from .session_state import ArtifactRecord
from .session_store import SessionStore

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
_WAL_CHILD = """
import os, sqlite3, sys
connection = sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA journal_mode=WAL')
connection.execute('PRAGMA wal_autocheckpoint=0')
connection.execute('CREATE TABLE restore_probe (id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
connection.executemany(
    'INSERT INTO restore_probe VALUES (?, ?)',
    [(i, 'fixture-' + str(i)) for i in range(100)],
)
connection.commit()
os._exit(0)
"""

_RELOAD_CHILD = """
import json, sys
from pathlib import Path
from ai2027_protocol.session_store import SessionStore
state = SessionStore(Path(sys.argv[1]), lease_mode='off').load_sync(sys.argv[2])
print(json.dumps({'status': state.status, 'artifacts': len(state.artifacts)}))
"""


def _seed_fixture(source: Path) -> str:
    source.mkdir(mode=0o700)
    (source / FIXTURE_MARKER_NAME).write_bytes(FIXTURE_MARKER)
    store = SessionStore(source, lease_mode="off")
    state = store.create_session(title="Synthetic pre-prod restore fixture")
    bridge = KernelSandboxBridge(REPOSITORY_ROOT)
    artifacts: list[ArtifactRecord] = []
    for name, content in (
        ("deliverable.html", "<!doctype html><html lang='ar'><p>اختبار استعادة محلي</p></html>"),
        ("notes.txt", "Synthetic fixture. No model, provider or customer data.\n"),
    ):
        result, _ = bridge.write_verified_file_sync(
            sandbox_dir=store.session_dir(state.session_id) / "sandbox",
            ledger_path=store.session_dir(state.session_id) / "ledger.jsonl",
            rel_path=name,
            content=content,
        )
        if result.status != "VERIFIED" or not result.sha256:
            raise PreprodStorageError("Fixture kernel write was not verified.")
        artifacts.append(
            ArtifactRecord(
                path=name,
                kind="html" if name.endswith(".html") else "text",
                sha256=result.sha256,
                byte_size=result.byte_size,
                verified=True,
                preview_url="/fixture-only",
            )
        )
    store.save_sync(state.model_copy(update={"artifacts": tuple(artifacts), "status": "completed"}))
    (source / "empty-directory").mkdir()
    # Fixed program and executable; the only argument is our fresh fixture path.
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", _WAL_CHILD, str(source / "restore_probe.sqlite3")],
        check=True,
        timeout=10,
        capture_output=True,
    )
    if not (source / "restore_probe.sqlite3-wal").is_file():
        raise PreprodStorageError("Crash fixture did not leave a WAL to exercise.")
    return state.session_id


def run_local_drill() -> dict[str, Any]:
    """Destroy and recover generated state, checking positive and negative paths."""
    require_preprod_storage()
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ai2027-preprod-drill-") as name:
        work = Path(name)
        source, bundle, restored = work / "source", work / "bundle", work / "restored"
        session_id = _seed_fixture(source)
        snapshot_started = time.perf_counter()
        receipt = snapshot_offline_fixture(source, bundle)
        snapshot_seconds = time.perf_counter() - snapshot_started
        manifest = verify_snapshot(bundle, expected_manifest_sha256=receipt.manifest_sha256)
        shutil.rmtree(source)
        source_deleted = not source.exists()
        restore_started = time.perf_counter()
        restore_snapshot(bundle, restored, expected_manifest_sha256=receipt.manifest_sha256)
        restore_seconds = time.perf_counter() - restore_started
        # A separate interpreter reconstructs the store after source loss.
        reload_process = subprocess.run(  # noqa: S603
            [sys.executable, "-c", _RELOAD_CHILD, str(restored), session_id],
            check=True,
            timeout=10,
            capture_output=True,
            text=True,
        )
        reloaded = json.loads(reload_process.stdout)
        state = SessionStore(restored, lease_mode="off").load_sync(session_id)
        artifacts_ok = len(state.artifacts) == 2 and all(
            hashlib.sha256(
                (restored / "sessions" / session_id / "sandbox" / item.path).read_bytes()
            ).hexdigest()
            == item.sha256
            for item in state.artifacts
        )
        ledger = KernelSandboxBridge(REPOSITORY_ROOT).fsck_ledger_sync(
            restored / "sessions" / session_id / "ledger.jsonl"
        )
        with closing(sqlite3.connect(restored / "restore_probe.sqlite3")) as connection:
            rows = connection.execute("SELECT id, value FROM restore_probe ORDER BY id").fetchall()
        sqlite_rows_ok = rows == [(i, f"fixture-{i}") for i in range(100)]
        corrupt = work / "corrupt"
        shutil.copytree(bundle, corrupt)
        artifact_name = next(e.path for e in manifest.entries if e.path.endswith("notes.txt"))
        (corrupt / "data" / artifact_name).write_bytes(b"tampered")
        corrupt_refused = False
        try:
            restore_snapshot(
                corrupt, work / "must-not-exist", expected_manifest_sha256=receipt.manifest_sha256
            )
        except PreprodStorageError:
            corrupt_refused = not (work / "must-not-exist").exists()
        (corrupt / "manifest.json").write_bytes((bundle / "manifest.json").read_bytes() + b"\n")
        manifest_refused = False
        try:
            verify_snapshot(corrupt, expected_manifest_sha256=receipt.manifest_sha256)
        except PreprodStorageError:
            manifest_refused = True
        overwrite_refused = False
        try:
            restore_snapshot(bundle, restored, expected_manifest_sha256=receipt.manifest_sha256)
        except PreprodStorageError:
            overwrite_refused = True
        cloud_refused = False
        try:
            DisabledS3ObjectStore().put("fixture", b"never uploaded")
        except PreprodStorageError:
            cloud_refused = True
        checks = {
            "source_deleted_before_restore": source_deleted,
            "fresh_session_store_loaded": state.status == "completed",
            "cold_process_reload_passed": reloaded == {"status": "completed", "artifacts": 2},
            "artifact_hashes_match": artifacts_ok,
            "ledger_chain_valid": bool(ledger and ledger.get("chain_valid")),
            "sqlite_committed_wal_rows_restored": sqlite_rows_ok,
            "empty_directory_restored": (restored / "empty-directory").is_dir(),
            "corrupt_data_refused_without_publish": corrupt_refused,
            "replaced_manifest_refused": manifest_refused,
            "existing_destination_not_overwritten": overwrite_refused,
            "cloud_storage_blocked": cloud_refused,
        }
        return {
            "scope": "offline-preprod-fixture",
            "verdict": "PASS" if all(checks.values()) else "FAIL",
            "checks": checks,
            "snapshot": receipt.model_dump(),
            "sqlite_rows": len(rows),
            "snapshot_seconds": round(snapshot_seconds, 6),
            "restore_seconds": round(restore_seconds, 6),
            "total_seconds": round(time.perf_counter() - started, 6),
            "limits": [
                "Synthetic local data only; no customer data or cloud requests.",
                "All fixture writers exited before snapshot; not an online backup.",
                "Local restore duration is not a cloud RTO or an RPO guarantee.",
                "No OAuth login, hosting durability or power-loss fsync guarantee proven.",
                "S3/R2/B2 adapter remains blocked, not a tested live SDK integration.",
            ],
        }


def main() -> int:
    """Print the drill result and optionally save its small, synthetic-only report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        report = run_local_drill()
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
        print(
            json.dumps({"verdict": "BLOCKED", "reason": "Local fixture drill could not complete."})
        )
        return 2
    payload = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.report is not None:
        # No credentials or real data are included; do not overwrite an existing report.
        fd = os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
    print(payload, end="")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
