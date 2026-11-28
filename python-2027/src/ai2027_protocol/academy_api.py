"""Stage-4 Celia Learning & Research Center FastAPI router & Studio UI endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import Field

from .academy_agent import AcademyResearchReport, CeliaAcademyResearcher
from .academy_connector import (
    ACADEMY_MCP_URL,
    AcademyConnectorError,
    AcademyItem,
    ClaudeAcademyConnector,
)
from .academy_memory import (
    ACADEMY_CURRICULUM,
    AcademyKnowledgeRecord,
    CeliaAcademyKnowledgeStore,
    CurriculumTrack,
    LearningStatus,
)
from .celia_memory import CeliaMemoryStore
from .contracts import BudgetSnapshot, StrictModel
from .router import FreeFirstRouter
from .security import SecurityValidationError

_ACADEMY_HTML_PATH = Path(__file__).resolve().parent / "static" / "academy_center.html"


class AcademySearchRequest(StrictModel):
    """Arabic or English topic search request for CELIA Academy Researcher."""

    query: str = Field(min_length=1, max_length=240)
    kind: str | None = Field(default=None, max_length=32)
    product: str | None = Field(default=None, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)


class AcademyStudyRequest(StrictModel):
    """Read and explain one Claude Academy course, tutorial, or lesson in Arabic."""

    path_or_url: str = Field(min_length=1, max_length=500)


class AcademyVerifyExperimentRequest(StrictModel):
    """Record Sandbox test evidence to promote a lesson to PRACTICED or VERIFIED."""

    source_url: str = Field(min_length=1, max_length=500)
    experiment_id: str = Field(min_length=4, max_length=64)
    sandbox_summary: str = Field(min_length=4, max_length=600)
    test_passed: bool
    evidence_sha256: str = Field(min_length=64, max_length=64)
    improvement_proposal: str = Field(default="", max_length=1000)


class AcademyAdoptRequest(StrictModel):
    """Link an approved PR/proposal reference to promote a VERIFIED record to ADOPTED."""

    source_url: str = Field(min_length=1, max_length=500)
    proposal_ref: str = Field(min_length=3, max_length=160)


class LearningCenterOverview(StrictModel):
    """Complete payload backing the Celia Learning & Research Center dashboard."""

    title: str = "Celia Learning & Research Center"
    subtitle_ar: str = "مركز سيليا للتعلّم والبحث الهندسي — مسار مجاني أولاً ($0)"
    mcp_endpoint: str = ACADEMY_MCP_URL
    auth_required: bool = False
    read_only: bool = True
    max_spend_usd: float = 0.0
    curriculum: tuple[CurriculumTrack, ...] = ACADEMY_CURRICULUM
    mastery_counts: dict[str, int]
    records: tuple[AcademyKnowledgeRecord, ...]
    verified_improvements: tuple[dict[str, str], ...]
    budget: BudgetSnapshot


def build_academy_router(
    *,
    studio_dir: Path,
    router: FreeFirstRouter,
    read_only: bool = False,
    connector: ClaudeAcademyConnector | None = None,
    rag_store: CeliaMemoryStore | None = None,
) -> APIRouter:
    """Construct the FastAPI router serving `/academy` and `/v1/academy/*`."""
    api = APIRouter(tags=["celia-academy"])
    db_file = (studio_dir / "celia_memory.sqlite3").resolve()
    store = CeliaAcademyKnowledgeStore(db_file, rag_store=rag_store)
    mcp_connector = connector or ClaudeAcademyConnector()
    researcher = CeliaAcademyResearcher(
        connector=mcp_connector, knowledge_store=store, router=router
    )

    @api.get("/academy", response_class=HTMLResponse)
    async def academy_center_page() -> HTMLResponse:
        """Serve the RTL Arabic/English Celia Learning & Research Center UI."""
        html = _ACADEMY_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(content=html)

    @api.get("/v1/academy/center", response_model=LearningCenterOverview)
    async def academy_center_overview() -> LearningCenterOverview:
        """Return curriculum, mastery counts, Arabic summaries, experiments, and budget."""
        records = await store.list_records(limit=100)
        counts = {st.value: 0 for st in LearningStatus}
        improvements: list[dict[str, str]] = []
        for rec in records:
            counts[rec.learning_status.value] = counts.get(rec.learning_status.value, 0) + 1
            if rec.experiment and rec.experiment.improvement_proposal:
                improvements.append(
                    {
                        "title": rec.title,
                        "source_url": rec.source_url,
                        "status": rec.learning_status.value,
                        "proposal": rec.experiment.improvement_proposal,
                        "evidence_sha256": rec.experiment.evidence_sha256,
                    }
                )
        return LearningCenterOverview(
            mastery_counts=counts,
            records=records,
            verified_improvements=tuple(improvements),
            budget=router.budget_snapshot(),
        )

    @api.get("/v1/academy/catalog", response_model=list[AcademyItem])
    async def academy_catalog(
        kind: str | None = Query(default=None),
        product: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> list[AcademyItem]:
        """Browse published Claude Academy catalog via read-only `list_content`."""
        try:
            items = await mcp_connector.list_content(kind=kind, product=product, limit=limit)
            return list(items)
        except SecurityValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except AcademyConnectorError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @api.post("/v1/academy/search", response_model=AcademyResearchReport)
    async def academy_search(req: AcademySearchRequest) -> AcademyResearchReport:
        """Search Claude Academy (Arabic/English) and persist DISCOVERED knowledge."""
        if read_only:
            raise HTTPException(
                status_code=403, detail="Service is running in AI2027_READ_ONLY mode."
            )
        try:
            return await researcher.research_topic(
                req.query, kind=req.kind, product=req.product, limit=req.limit
            )
        except SecurityValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.post("/v1/academy/study", response_model=AcademyResearchReport)
    async def academy_study(req: AcademyStudyRequest) -> AcademyResearchReport:
        """Read one Academy item and generate an Arabic study pack ($0 FreeFirstRouter)."""
        if read_only:
            raise HTTPException(
                status_code=403, detail="Service is running in AI2027_READ_ONLY mode."
            )
        try:
            return await researcher.study_item(req.path_or_url)
        except SecurityValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except AcademyConnectorError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @api.post("/v1/academy/verify", response_model=AcademyKnowledgeRecord)
    async def academy_verify(req: AcademyVerifyExperimentRequest) -> AcademyKnowledgeRecord:
        """Record Sandbox experiment evidence to advance a lesson to VERIFIED."""
        if read_only:
            raise HTTPException(
                status_code=403, detail="Service is running in AI2027_READ_ONLY mode."
            )
        try:
            return await store.record_experiment(
                req.source_url,
                experiment_id=req.experiment_id,
                sandbox_summary=req.sandbox_summary,
                test_passed=req.test_passed,
                evidence_sha256=req.evidence_sha256,
                improvement_proposal=req.improvement_proposal,
            )
        except (SecurityValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.post("/v1/academy/adopt", response_model=AcademyKnowledgeRecord)
    async def academy_adopt(req: AcademyAdoptRequest) -> AcademyKnowledgeRecord:
        """Attach an approved PR reference to mark VERIFIED knowledge as ADOPTED."""
        if read_only:
            raise HTTPException(
                status_code=403, detail="Service is running in AI2027_READ_ONLY mode."
            )
        try:
            return await store.mark_adopted(req.source_url, proposal_ref=req.proposal_ref)
        except SecurityValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @api.get("/v1/academy/health")
    async def academy_health() -> dict[str, Any]:
        """Return zero-cost connector & BudgetGuard configuration summary."""
        return {
            "ok": True,
            "endpoint": ACADEMY_MCP_URL,
            "auth_required": False,
            "read_only": True,
            "max_spend_usd": router.budget_snapshot().max_spend_usd,
            "spent_usd": router.budget_snapshot().spent_usd,
        }

    return api
