"""Versioned JSON manifest loader and idempotent synchronizer for verified papers."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .contracts import StrictModel
from .research_contracts import (
    CeliaComponent,
    IntakeWave,
    PeerReviewStatus,
    ResearchClassification,
    ResearchConfigurationError,
    ResearchCuration,
    ResearchEvaluation,
    ResearchInputError,
    ResearchPaper,
    ResearchRecord,
    load_research_topics,
)
from .research_store import ResearchStore
from .research_store_errors import ResearchConflictError, ResearchIntegrityError
from .research_store_query import normalized_text

DEFAULT_POLICY_NOTE = (
    "Metadata and abstracts only from free official academic sources ($0 spend, zero PDFs). "
    "Papers are knowledge, architecture, algorithm, and benchmark inputs for isolated sandbox "
    "experiments — never automatic production modifications."
)


class CuratedManifestEntry(StrictModel):
    """One verified paper with CELIA.SH subsystem curation and optional cross-checks."""

    paper: ResearchPaper
    topics: tuple[str, ...] = Field(min_length=1, max_length=12)
    curation: ResearchCuration
    secondary_checks: tuple[ResearchPaper, ...] = Field(default=(), max_length=4)
    evaluation: ResearchEvaluation | None = None

    @model_validator(mode="after")
    def validate_entry_quotes_and_checks(self) -> CuratedManifestEntry:
        """Verify secondary checks match title/date and evaluation quotes occur verbatim."""
        for check in self.secondary_checks:
            if (
                normalized_text(check.title) != normalized_text(self.paper.title)
                or check.published_at != self.paper.published_at
            ):
                raise ValueError(
                    f"Secondary check for {self.paper.paper_key} conflicts in title or date."
                )
        if self.evaluation is not None:
            for quote in self.evaluation.source_evidence:
                haystack = self.paper.title if quote.field == "title" else self.paper.abstract
                if normalized_text(quote.quote) not in normalized_text(haystack):
                    raise ValueError(
                        f"Evaluation quote does not occur in {self.paper.paper_key} {quote.field}."
                    )
        return self


class VerifiedResearchManifest(StrictModel):
    """Reviewable JSON catalog of source-verified Research Radar papers."""

    manifest_version: Literal[2] = 2
    generated_on: date
    policy_note: str = Field(default=DEFAULT_POLICY_NOTE, min_length=16, max_length=1000)
    entries: tuple[CuratedManifestEntry, ...] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_unique_keys_and_ranks(self) -> VerifiedResearchManifest:
        """Reject duplicate paper keys or colliding priority ranks in the curated manifest."""
        seen_keys: set[str] = set()
        seen_ranks: set[int] = set()
        for entry in self.entries:
            if entry.paper.paper_key in seen_keys:
                raise ValueError(f"Duplicate manifest paper_key: {entry.paper.paper_key}")
            seen_keys.add(entry.paper.paper_key)
            rank = entry.curation.priority_rank
            if rank is not None:
                if rank in seen_ranks:
                    raise ValueError(f"Duplicate manifest priority_rank: {rank}")
                seen_ranks.add(rank)
        return self


def load_verified_manifest(path: Path) -> VerifiedResearchManifest:
    """Load and validate a curated JSON manifest from disk."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ResearchConfigurationError(
            f"Verified research manifest is unreadable: {path}"
        ) from exc
    try:
        return VerifiedResearchManifest.model_validate_json(raw)
    except ValueError as exc:
        raise ResearchConfigurationError(
            "Verified research manifest failed schema validation."
        ) from exc


def save_verified_manifest(manifest: VerifiedResearchManifest, path: Path) -> None:
    """Write a validated manifest deterministically as UTF-8 JSON with a trailing newline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = manifest.model_dump(mode="json")
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    path.write_text(serialized, encoding="utf-8")


def sync_manifest_to_store(
    manifest: VerifiedResearchManifest,
    store: ResearchStore,
    *,
    allowed_topic_ids: set[str] | None = None,
    refresh_reason: str | None = None,
    actor: str = "agent",
) -> tuple[ResearchRecord, ...]:
    """Synchronize verified manifest entries into SQLite idempotently with full audit trail."""
    synced: list[ResearchRecord] = []
    ordered_entries = sorted(
        manifest.entries,
        key=lambda item: (
            item.curation.priority_rank if item.curation.priority_rank is not None else 10_000,
            item.paper.paper_key,
        ),
    )
    for entry in ordered_entries:
        if allowed_topic_ids is not None:
            unknown = set(entry.topics) - allowed_topic_ids
            if unknown:
                raise ResearchInputError(
                    f"Manifest entry {entry.paper.paper_key} uses unconfigured topics: "
                    f"{sorted(unknown)}"
                )
        primary_topic = entry.topics[0]
        try:
            record = store.add_candidate(
                entry.paper,
                topic_id=primary_topic,
                curation=entry.curation,
                actor=actor,
            )
        except ResearchConflictError:
            if refresh_reason is None:
                raise
            record = store.refresh_candidate(
                entry.paper,
                reason=refresh_reason,
                topic_id=primary_topic,
                curation=entry.curation,
                actor="human" if actor == "human" else "system",
            )
        for extra_topic in entry.topics[1:]:
            record = store.add_candidate(
                entry.paper,
                topic_id=extra_topic,
                curation=entry.curation,
                actor=actor,
            )
        for check in entry.secondary_checks:
            record = store.add_candidate(
                check,
                topic_id=primary_topic,
                curation=entry.curation,
                actor=actor,
            )
        if entry.evaluation is not None and record.evaluation != entry.evaluation:
            record = store.save_evaluation(
                entry.paper.identifiers[0].key,
                entry.evaluation,
                actor=actor,
            )
        synced.append(store.get_by_key(record.paper.paper_key))
    return tuple(synced)


def export_store_to_manifest(
    store: ResearchStore,
    *,
    generated_on: date,
    policy_note: str = DEFAULT_POLICY_NOTE,
) -> VerifiedResearchManifest:
    """Export curated records from a verified ResearchStore into a reviewable manifest."""
    records = store.query_records(limit=200)
    built_entries: list[CuratedManifestEntry] = []
    for rec in records:
        if rec.curation is not None:
            built_entries.append(
                CuratedManifestEntry(
                    paper=rec.paper,
                    topics=rec.topics,
                    curation=rec.curation,
                    evaluation=rec.evaluation,
                )
            )
    if not built_entries:
        raise ResearchIntegrityError("No curated research records exist to export.")
    return VerifiedResearchManifest(
        generated_on=generated_on,
        policy_note=policy_note,
        entries=tuple(built_entries),
    )


def run_catalog_cli(argv: Sequence[str] | None = None) -> dict[str, object]:
    """Execute sync, search, export, or audit operations against the local registry."""
    parser = argparse.ArgumentParser(prog="python -m ai2027_protocol.research_catalog")
    parser.add_argument(
        "command",
        choices=("sync", "search", "audit", "export"),
        help="Registry maintenance command.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("research/verified_candidates.json"),
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".ai2027_studio/research.sqlite3"),
    )
    parser.add_argument(
        "--topics",
        type=Path,
        default=Path("research/topics.toml"),
    )
    parser.add_argument("--query", default=None)
    parser.add_argument("--component", default=None)
    parser.add_argument("--classification", default=None)
    parser.add_argument("--wave", default=None)
    parser.add_argument("--peer-review", default=None)
    parser.add_argument("--topic", default=None)
    parser.add_argument("--refresh-reason", default=None)
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(list(argv) if argv is not None else None)
    store = ResearchStore(args.db)

    if args.command == "sync":
        topics = load_research_topics(args.topics)
        manifest = load_verified_manifest(args.manifest)
        synced = sync_manifest_to_store(
            manifest,
            store,
            allowed_topic_ids={item.id for item in topics},
            refresh_reason=args.refresh_reason,
            actor="agent",
        )
        audit = store.audit_report(limit=10)
        return {
            "command": "sync",
            "synced_count": len(synced),
            "core_12_count": sum(
                1
                for rec in synced
                if rec.curation is not None and rec.curation.intake_wave is IntakeWave.CORE_12
            ),
            "next_wave_count": sum(
                1
                for rec in synced
                if rec.curation is not None and rec.curation.intake_wave is IntakeWave.NEXT_WAVE
            ),
            "pca_2026_count": sum(
                1
                for rec in synced
                if rec.curation is not None and rec.curation.intake_wave is IntakeWave.PCA_2026
            ),
            "integrity_valid": audit["integrity_valid"],
            "event_count": audit["event_count"],
            "head_hash": audit["head_hash"],
        }
    if args.command == "search":
        matches = store.query_records(
            query=args.query,
            component=CeliaComponent(args.component) if args.component else None,
            classification=(
                ResearchClassification(args.classification) if args.classification else None
            ),
            intake_wave=IntakeWave(args.wave) if args.wave else None,
            peer_review_status=(PeerReviewStatus(args.peer_review) if args.peer_review else None),
            topic_id=args.topic,
            limit=args.limit,
        )
        return {
            "command": "search",
            "returned_count": len(matches),
            "papers": [
                {
                    "rank": rec.curation.priority_rank if rec.curation else None,
                    "short_name": rec.curation.short_name if rec.curation else None,
                    "paper_key": rec.paper.paper_key,
                    "title": rec.paper.title,
                    "peer_review_status": rec.paper.peer_review_status.value,
                    "classification": rec.curation.classification.value if rec.curation else None,
                    "components": (
                        [comp.value for comp in rec.curation.celia_components]
                        if rec.curation
                        else []
                    ),
                }
                for rec in matches
            ],
        }
    if args.command == "export":
        exported = export_store_to_manifest(store, generated_on=date.today())
        save_verified_manifest(exported, args.manifest)
        return {"command": "export", "entry_count": len(exported.entries)}
    return dict(store.audit_report(limit=args.limit))


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(run_catalog_cli(), ensure_ascii=False, indent=2))
