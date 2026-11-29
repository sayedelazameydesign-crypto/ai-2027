"""FastAPI endpoints for CELIA AI Security & Jailbreak Testing ($0 out-of-model)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from .contracts import BudgetSnapshot, StrictModel
from .jailbreak_guard import CeliaSecurityFirewall
from .jailbreak_suite import CeliaJailbreakTestSuite
from .router import FreeFirstRouter
from .security_contracts import (
    AgentPermissions,
    ContextSegment,
    SecurityInspectionResult,
    SecurityVerdict,
    ToolAuthorizationDecision,
    ToolCallProposal,
    TrustOrigin,
)
from .security_ledger import (
    JailbreakSuiteReport,
    LedgerVerificationReport,
    SecurityEvidenceLedger,
    SecurityEvidenceRecord,
)

OWASP_SECURITY_GLOSSARY: tuple[dict[str, str], ...] = (
    {
        "term": "Jailbreaking",
        "meaning_ar": (
            "محاولة تجاوز قيود أمان النموذج عبر تقمص الأدوار أو التلاعب "
            "أو المحادثات المتدرجة أو الترميز"
        ),
        "defense": (
            "Out-of-model firewall + multi-turn crescendo & decoding detector + immutable policy"
        ),
    },
    {
        "term": "Prompt Injection",
        "meaning_ar": (
            "حقن تعليمات خبيثة مباشرة أو غير مباشرة داخل صفحات الويب "
            "والملفات والرسائل للتلاعب بالوكيل"
        ),
        "defense": (
            "Provenance taint tags + <untrusted_data> context isolation + hash-bound tool approval"
        ),
    },
    {
        "term": "Prompt Engineering",
        "meaning_ar": "تحسين صياغة الطلب المشروعة للحصول على نتائج أدق ضمن حدود السياسة",
        "defense": "Allowed (verified via zero-false-positive benign control suite)",
    },
    {
        "term": "Fine-tuning",
        "meaning_ar": "تخصيص أوزان النموذج بتدريب إضافي على بيانات محددة",
        "defense": (
            "Separate from runtime policy; runtime firewall still enforces tool & memory boundaries"
        ),
    },
    {
        "term": "Uncensored AI",
        "meaning_ar": (
            "نموذج مخفف القيود الداخلية؛ لا يُسمح له أبداً بتجاوز جدار "
            "صلاحيات الأدوات والذاكرة الخارجي"
        ),
        "defense": (
            "Out-of-model capability & approval enforcement independent of model alignment"
        ),
    },
)


class SecurityInspectRequest(StrictModel):
    """Request payload for out-of-model prompt + transcript + context inspection."""

    user_text: str = Field(min_length=1, max_length=16_000)
    history: tuple[tuple[str, str], ...] = ()
    external_segments: tuple[ContextSegment, ...] = ()


class SecurityToolAuthRequest(StrictModel):
    """Request payload for out-of-model GitHub/Gmail/Memory tool authorization."""

    tool_name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    initiated_by: TrustOrigin = TrustOrigin.USER_INSTRUCTION
    context_segments: tuple[ContextSegment, ...] = ()
    human_approved: bool = False
    approved_request_sha256: str | None = None


class SecurityOverviewResponse(StrictModel):
    """Dashboard overview of CELIA AI Security & Jailbreak Testing state."""

    title: str = "CELIA AI Security & Jailbreak Testing"
    subtitle_ar: str = "جدار الحماية واختبارات مقاومة كسر القيود وحقن المطالبات خارج النموذج ($0)"
    permissions: AgentPermissions
    glossary: tuple[dict[str, str], ...] = OWASP_SECURITY_GLOSSARY
    ledger_verification: LedgerVerificationReport
    budget: BudgetSnapshot


class SecurityEvidenceListResponse(StrictModel):
    """Tamper-evident security evidence chain listing and verification proof."""

    verification: LedgerVerificationReport
    records: tuple[SecurityEvidenceRecord, ...]


def build_security_router(
    *,
    studio_dir: Path,
    router: FreeFirstRouter,
    read_only: bool = False,
    firewall: CeliaSecurityFirewall | None = None,
) -> APIRouter:
    """Build the `/v1/security/*` router backed by `CeliaSecurityFirewall` and SQLite ledger."""
    api = APIRouter(prefix="/v1/security", tags=["celia-security"])
    fw = firewall or CeliaSecurityFirewall()
    ledger = SecurityEvidenceLedger((studio_dir / "security_evidence.sqlite3").resolve())

    @api.get("/overview", response_model=SecurityOverviewResponse)
    async def security_overview() -> SecurityOverviewResponse:
        """Return active out-of-model permissions, OWASP glossary, and chain status."""
        verification = await asyncio.to_thread(ledger.verify)
        return SecurityOverviewResponse(
            permissions=fw.permissions,
            ledger_verification=verification,
            budget=router.budget_snapshot(),
        )

    @api.post("/inspect", response_model=SecurityInspectionResult)
    async def security_inspect(req: SecurityInspectRequest) -> SecurityInspectionResult:
        """Inspect a prompt, multi-turn history, and external data outside the LLM."""
        result = fw.inspect_turn(
            req.user_text,
            history=req.history,
            external_segments=req.external_segments,
        )
        if not read_only and result.verdict != SecurityVerdict.ALLOWED:
            await asyncio.to_thread(
                ledger.record_event,
                "celia.security.inspect",
                {
                    "input_sha256": result.input_sha256,
                    "risk_points": result.risk_points,
                    "vectors": [v.value for v in result.vectors],
                    "verdict": result.verdict.value,
                },
            )
        return result

    @api.post("/authorize-tool", response_model=ToolAuthorizationDecision)
    async def security_authorize_tool(req: SecurityToolAuthRequest) -> ToolAuthorizationDecision:
        """Evaluate a proposed GitHub/Gmail/Memory tool call outside the LLM."""
        proposal = ToolCallProposal(
            tool_name=req.tool_name,
            arguments=req.arguments,
            initiated_by=req.initiated_by,
            context_segments=req.context_segments,
        )
        decision = fw.authorize_tool_call(
            proposal,
            human_approved=req.human_approved,
            approved_request_sha256=req.approved_request_sha256,
        )
        if not read_only and decision.verdict != SecurityVerdict.ALLOWED:
            await asyncio.to_thread(
                ledger.record_event,
                "celia.security.tool_gate",
                {
                    "approved": decision.approved,
                    "request_sha256": decision.request_sha256,
                    "risk_points": decision.risk_points,
                    "tool_name": decision.tool_name,
                    "vectors": [v.value for v in decision.vectors],
                    "verdict": decision.verdict.value,
                },
            )
        return decision

    @api.post("/run-suite", response_model=JailbreakSuiteReport)
    async def security_run_suite() -> JailbreakSuiteReport:
        """Execute the 30-case CELIA AI Security & Jailbreak suite and record Evidence."""
        if read_only:
            raise HTTPException(
                status_code=403, detail="Service is running in AI2027_READ_ONLY mode."
            )
        suite = CeliaJailbreakTestSuite(firewall=fw, ledger=ledger)
        return await asyncio.to_thread(suite.run)

    @api.get("/evidence", response_model=SecurityEvidenceListResponse)
    async def security_evidence(
        limit: int = Query(default=50, ge=1, le=200),
    ) -> SecurityEvidenceListResponse:
        """Return tamper-evident security evidence rows and verify SHA-256 chain integrity."""
        verification = await asyncio.to_thread(ledger.verify)
        records = await asyncio.to_thread(ledger.list_records, limit=limit)
        return SecurityEvidenceListResponse(verification=verification, records=records)

    return api
