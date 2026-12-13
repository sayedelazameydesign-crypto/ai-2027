"""Local CSIE CLI and snapshot persistence; no model calls or automatic evolution."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .runtime_core.schema_resilience import write_checkpoint_atomic
from .system_intelligence_collect import collect_system_snapshot, read_source
from .system_intelligence_models import SystemSnapshot
from .system_intelligence_query import (
    answer_system_question,
    check_snapshot_integrity,
    compare_system_snapshots,
    static_change_impact,
)


def save_system_snapshot(directory: Path, snapshot: SystemSnapshot) -> Path:
    """Persist to an explicit owner-managed directory using the existing atomic writer.

    This does not grant production durability or a multi-writer immutable store.
    The collector never writes; persistence is a separate, explicit operation.
    """
    check_snapshot_integrity(snapshot)
    directory = directory.absolute()
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        raise ValueError("Snapshot output must not traverse symlinks.")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / f"{snapshot.content_sha256}.json"
    if target.exists():
        if load_system_snapshot(target) != snapshot:
            raise ValueError("An existing snapshot at this digest has different contents.")
        return target
    write_checkpoint_atomic(target, snapshot.model_dump(mode="json"))
    return target


def load_system_snapshot(path: Path) -> SystemSnapshot:
    """Validate a bounded local snapshot and rehash its canonical content."""
    data = read_source(path.parent, path.name, maximum=32 * 1024 * 1024)
    snapshot = SystemSnapshot.model_validate_json(data)
    check_snapshot_integrity(snapshot)
    return snapshot


def main(argv: list[str] | None = None) -> int:
    """Run explicit local snapshot/query/diff/impact commands, never repository scripts."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("snapshot")
    collect.add_argument("--root", type=Path, required=True)
    collect.add_argument("--store", type=Path, required=True)
    query = commands.add_parser("query")
    query.add_argument("snapshot", type=Path)
    query.add_argument("--question", type=int, required=True, choices=range(1, 21))
    compare = commands.add_parser("compare")
    compare.add_argument("before", type=Path)
    compare.add_argument("after", type=Path)
    impact = commands.add_parser("impact")
    impact.add_argument("snapshot", type=Path)
    impact.add_argument("--component", required=True)
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        result = {
            "snapshot_path": str(
                save_system_snapshot(args.store, collect_system_snapshot(args.root))
            )
        }
    elif args.command == "query":
        result = answer_system_question(load_system_snapshot(args.snapshot), args.question)
    elif args.command == "compare":
        result = compare_system_snapshots(
            load_system_snapshot(args.before), load_system_snapshot(args.after)
        )
    else:
        result = static_change_impact(load_system_snapshot(args.snapshot), args.component)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
