"""Tests for Crossref fallback, bounded source cache, and the 12+3 curated catalog."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from ai2027_protocol.research_catalog import (
    CuratedManifestEntry,
    VerifiedResearchManifest,
    export_store_to_manifest,
    load_verified_manifest,
    run_catalog_cli,
    save_verified_manifest,
    sync_manifest_to_store,
)
from ai2027_protocol.research_contracts import (
    CeliaComponent,
    IdentifierKind,
    IntakeWave,
    PaperIdentifier,
    PeerReviewStatus,
    ResearchClassification,
    ResearchConfigurationError,
    ResearchCuration,
    ResearchInputError,
    ResearchPaper,
    ResearchSource,
    ResearchSourceNotFoundError,
    ResearchSourceUnavailableError,
)
from ai2027_protocol.research_crossref import CrossrefAdapter
from ai2027_protocol.research_sources import (
    ArxivAdapter,
    OpenAcademicGateway,
    OpenAlexAdapter,
)
from ai2027_protocol.research_store import ResearchStore

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _crossref_payload(
    *,
    doi: str = "10.1145/3715754",
    work_type: str = "journal-article",
    date_parts: list[int] | None = None,
) -> bytes:
    """Build a minimal valid Crossref /works JSON payload."""
    parts = [2024, 7, 1] if date_parts is None else date_parts
    body = {
        "status": "ok",
        "message": {
            "items": [
                {
                    "DOI": doi,
                    "type": work_type,
                    "title": ["Agentless: Demystifying LLM-based Software Engineering Agents"],
                    "abstract": "<jats:p>Simplistic three-phase localization and repair.</jats:p>",
                    "issued": {"date-parts": [parts]},
                    "container-title": ["Proceedings of the ACM on Software Engineering"],
                    "author": [{"given": "Chunqiu Steven", "family": "Xia"}],
                    "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
                }
            ]
        },
    }
    return json.dumps(body).encode("utf-8")


@pytest.mark.asyncio
async def test_crossref_adapter_resolves_doi_strips_jats_and_validates_fields() -> None:
    """Crossref strips JATS tags, maps peer-review state, and rejects malformed records."""
    adapter = CrossrefAdapter(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=_crossref_payload()))
    )
    paper = await adapter.resolve(PaperIdentifier(kind=IdentifierKind.DOI, value="10.1145/3715754"))
    assert paper.source is ResearchSource.CROSSREF
    assert paper.peer_review_status is PeerReviewStatus.PEER_REVIEWED
    assert paper.abstract == "Simplistic three-phase localization and repair."
    assert paper.venue == "Proceedings of the ACM on Software Engineering"
    assert paper.license == "https://creativecommons.org/licenses/by/4.0/"
    assert paper.authors == ("Chunqiu Steven Xia",)

    preprint = CrossrefAdapter(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=_crossref_payload(work_type="posted-content"))
        )
    )
    pre_paper = await preprint.resolve(
        PaperIdentifier(kind=IdentifierKind.DOI, value="10.1145/3715754")
    )
    assert pre_paper.peer_review_status is PeerReviewStatus.PREPRINT

    with pytest.raises(ResearchInputError):
        await adapter.resolve(PaperIdentifier(kind=IdentifierKind.ARXIV, value="2407.01489"))

    partial_date = CrossrefAdapter(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=_crossref_payload(date_parts=[2024]))
        )
    )
    with pytest.raises(ResearchSourceUnavailableError, match="complete"):
        await partial_date.resolve(
            PaperIdentifier(kind=IdentifierKind.DOI, value="10.1145/3715754")
        )

    wrong_doi = CrossrefAdapter(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=_crossref_payload(doi="10.1145/9999999"))
        )
    )
    with pytest.raises(ResearchSourceNotFoundError, match="exact DOI"):
        await wrong_doi.resolve(PaperIdentifier(kind=IdentifierKind.DOI, value="10.1145/3715754"))


@pytest.mark.asyncio
async def test_gateway_falls_back_to_crossref_and_uses_cache_and_transient_retry() -> None:
    """OpenAcademicGateway falls back from OpenAlex 404 to Crossref and caches responses."""
    openalex_empty = OpenAlexAdapter(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b'{"results": []}'))
    )
    crossref_calls: list[int] = []

    def crossref_handler(_: httpx.Request) -> httpx.Response:
        crossref_calls.append(1)
        if len(crossref_calls) == 1:
            return httpx.Response(429)
        return httpx.Response(200, content=_crossref_payload())

    crossref = CrossrefAdapter(
        transport=httpx.MockTransport(crossref_handler),
    )
    gateway = OpenAcademicGateway(
        arxiv=ArxivAdapter(
            transport=httpx.MockTransport(lambda _: httpx.Response(404)),
        ),
        openalex=openalex_empty,
        crossref=crossref,
    )
    ident = PaperIdentifier(kind=IdentifierKind.DOI, value="10.1145/3715754")
    first = await gateway.resolve(ident)
    second = await gateway.resolve(ident)
    assert first.source is ResearchSource.CROSSREF
    assert second.title == first.title
    assert crossref_calls == [1, 1]

    no_crossref = OpenAcademicGateway(
        arxiv=ArxivAdapter(transport=httpx.MockTransport(lambda _: httpx.Response(404))),
        openalex=openalex_empty,
        crossref=CrossrefAdapter(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=b'{"status":"ok","message":{"items":[]}}')
            )
        ),
    )
    with pytest.raises(ResearchSourceNotFoundError):
        await no_crossref.resolve(ident)


def test_verified_candidates_manifest_covers_all_19_papers_and_celia_components() -> None:
    """Verify the curated 12+3+4 registry matches every CELIA.SH component and safety rule."""
    manifest = load_verified_manifest(_REPO_ROOT / "research" / "verified_candidates.json")
    assert len(manifest.entries) == 19
    core = [e for e in manifest.entries if e.curation.intake_wave is IntakeWave.CORE_12]
    next_wave = [e for e in manifest.entries if e.curation.intake_wave is IntakeWave.NEXT_WAVE]
    pca_wave = [e for e in manifest.entries if e.curation.intake_wave is IntakeWave.PCA_2026]
    assert len(core) == 12
    assert len(next_wave) == 3
    assert len(pca_wave) == 4
    assert [e.curation.short_name for e in manifest.entries] == [
        "ReAct",
        "Toolformer",
        "OSWorld",
        "WebArena",
        "BrowserGym",
        "SWE-agent",
        "SWE-bench",
        "Agentless",
        "LongMemEval",
        "A-Mem",
        "AgentDojo",
        "Agent Security Bench (ASB)",
        "SemAgent",
        "Voyager",
        "PaperBench",
        "OSWorld 2.0",
        "WindowsWorld",
        "AMA-Bench",
        "AgentDyn",
    ]

    by_component: dict[CeliaComponent, set[str]] = {comp: set() for comp in CeliaComponent}
    for entry in manifest.entries:
        assert not entry.paper.source_url.endswith(".pdf")
        assert entry.paper.open_access_url is None or not entry.paper.open_access_url.endswith(
            ".pdf"
        )
        for comp in entry.curation.celia_components:
            by_component[comp].add(entry.curation.short_name)

    assert by_component[CeliaComponent.COGNITIVE_CORE] == {"ReAct", "Toolformer"}
    assert by_component[CeliaComponent.BROWSER_RUNTIME] == {"WebArena", "BrowserGym"}
    assert by_component[CeliaComponent.COMPUTER_RUNTIME] == {
        "OSWorld",
        "OSWorld 2.0",
        "WindowsWorld",
    }
    assert by_component[CeliaComponent.CODING_ENGINE] == {"SWE-agent", "Agentless", "SemAgent"}
    assert by_component[CeliaComponent.MEMORY_OS] == {"LongMemEval", "A-Mem", "AMA-Bench"}
    assert by_component[CeliaComponent.SKILL_EVOLUTION] == {"Voyager"}
    assert by_component[CeliaComponent.SECURITY_GATEWAY] == {
        "AgentDojo",
        "Agent Security Bench (ASB)",
        "AgentDyn",
    }
    assert by_component[CeliaComponent.SCIENTIFIC_INTELLIGENCE] == {"PaperBench"}
    assert by_component[CeliaComponent.EVALUATION_ENGINE] == {
        "SWE-bench",
        "OSWorld",
        "WebArena",
        "OSWorld 2.0",
        "WindowsWorld",
        "AMA-Bench",
        "AgentDyn",
    }

    by_name = {e.curation.short_name: e for e in manifest.entries}
    assert by_name["SemAgent"].paper.peer_review_status is PeerReviewStatus.PREPRINT
    assert by_name["OSWorld 2.0"].paper.peer_review_status is PeerReviewStatus.PREPRINT
    assert by_name["AgentDyn"].paper.peer_review_status is PeerReviewStatus.PREPRINT
    assert by_name["WindowsWorld"].paper.peer_review_status is PeerReviewStatus.PEER_REVIEWED
    assert by_name["AMA-Bench"].paper.peer_review_status is PeerReviewStatus.PEER_REVIEWED
    assert "by-nc-sa" in (by_name["SemAgent"].paper.license or "")
    peer_reviewed_count = sum(
        1 for e in manifest.entries if e.paper.peer_review_status is PeerReviewStatus.PEER_REVIEWED
    )
    assert peer_reviewed_count == 16
    swe_bench_eval = by_name["SWE-bench"].evaluation
    assert swe_bench_eval is not None
    assert (
        "contamination" in swe_bench_eval.engineering_assessment.assumptions_and_limitations.lower()
    )


def test_catalog_cli_sync_search_export_audit_and_validation_guards(tmp_path: Path) -> None:
    """CLI synchronizes idempotently, searches across facets, exports, and audits."""
    db_path = tmp_path / "research.sqlite3"
    manifest_path = _REPO_ROOT / "research" / "verified_candidates.json"
    topics_path = _REPO_ROOT / "research" / "topics.toml"

    sync_res = run_catalog_cli(
        [
            "sync",
            "--manifest",
            str(manifest_path),
            "--db",
            str(db_path),
            "--topics",
            str(topics_path),
        ]
    )
    assert sync_res["synced_count"] == 19
    assert sync_res["core_12_count"] == 12
    assert sync_res["next_wave_count"] == 3
    assert sync_res["pca_2026_count"] == 4
    assert sync_res["integrity_valid"] is True

    sec_res = run_catalog_cli(
        [
            "search",
            "--db",
            str(db_path),
            "--classification",
            "Security",
            "--peer-review",
            "peer_reviewed",
        ]
    )
    assert sec_res["returned_count"] == 2

    exported_path = tmp_path / "exported.json"
    export_res = run_catalog_cli(["export", "--db", str(db_path), "--manifest", str(exported_path)])
    assert export_res["entry_count"] == 19
    reloaded = load_verified_manifest(exported_path)
    assert len(reloaded.entries) == 19

    audit_res = run_catalog_cli(["audit", "--db", str(db_path), "--limit", "5"])
    assert audit_res["integrity_valid"] is True

    with pytest.raises(ResearchConfigurationError):
        load_verified_manifest(tmp_path / "missing.json")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{}", encoding="utf-8")
    with pytest.raises(ResearchConfigurationError):
        load_verified_manifest(bad_json)


def test_sync_manifest_supports_secondary_checks_and_refresh_reason(tmp_path: Path) -> None:
    """Manifest sync records independent OpenAlex cross-checks and explicit refreshes."""
    primary = ResearchPaper.from_verified_source(
        paper_key="doi:10.1145/3715754",
        source=ResearchSource.ARXIV,
        source_id="2407.01489v2",
        arxiv_id="2407.01489v2",
        doi="10.1145/3715754",
        title="Agentless: Demystifying LLM-based Software Engineering Agents",
        abstract="Initial verified abstract.",
        published_at=date(2024, 7, 1),
        categories=("cs.SE",),
        authors=("Chunqiu Steven Xia",),
        source_url="https://arxiv.org/abs/2407.01489v2",
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    secondary = ResearchPaper.from_verified_source(
        paper_key="doi:10.1145/3715754",
        source=ResearchSource.OPENALEX,
        source_id="W4411449940",
        arxiv_id=None,
        doi="10.1145/3715754",
        title="Agentless: Demystifying LLM-based Software Engineering Agents",
        abstract="Initial verified abstract.",
        published_at=date(2024, 7, 1),
        categories=(),
        authors=("Chunqiu Steven Xia",),
        source_url="https://openalex.org/W4411449940",
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    curation = ResearchCuration(
        short_name="Agentless",
        classification=ResearchClassification.ALGORITHM,
        celia_components=(CeliaComponent.CODING_ENGINE,),
        intake_wave=IntakeWave.CORE_12,
        priority_rank=1,
    )
    manifest = VerifiedResearchManifest(
        generated_on=date(2026, 11, 29),
        entries=(
            CuratedManifestEntry(
                paper=primary,
                topics=("autonomous-coding",),
                curation=curation,
                secondary_checks=(secondary,),
            ),
        ),
    )
    store = ResearchStore(tmp_path / "sync.sqlite3")
    with pytest.raises(ResearchInputError):
        sync_manifest_to_store(manifest, store, allowed_topic_ids={"agent-evaluation"})
    synced = sync_manifest_to_store(manifest, store, allowed_topic_ids={"autonomous-coding"})
    assert len(synced) == 1

    updated_primary = ResearchPaper.from_verified_source(
        paper_key="doi:10.1145/3715754",
        source=ResearchSource.ARXIV,
        source_id="2407.01489v2",
        arxiv_id="2407.01489v2",
        doi="10.1145/3715754",
        title=primary.title,
        abstract="Updated camera-ready abstract after FSE 2025 publication.",
        published_at=date(2024, 7, 1),
        categories=("cs.SE",),
        authors=("Chunqiu Steven Xia",),
        source_url="https://arxiv.org/abs/2407.01489v2",
        fetched_at=datetime(2026, 11, 29, tzinfo=UTC),
    )
    updated_manifest = VerifiedResearchManifest(
        generated_on=date(2026, 11, 29),
        entries=(
            CuratedManifestEntry(
                paper=updated_primary,
                topics=("autonomous-coding",),
                curation=curation,
            ),
        ),
    )
    save_verified_manifest(updated_manifest, tmp_path / "updated.json")
    refreshed = sync_manifest_to_store(
        updated_manifest,
        store,
        allowed_topic_ids={"autonomous-coding"},
        refresh_reason="FSE 2025 abstract revision",
    )
    assert "FSE 2025" in refreshed[0].paper.abstract
    exported = export_store_to_manifest(store, generated_on=date(2026, 11, 29))
    assert len(exported.entries) == 1
