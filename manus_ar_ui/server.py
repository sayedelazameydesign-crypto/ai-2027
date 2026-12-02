#!/usr/bin/env python3
"""ASGI/FastAPI server for the Arabic Manus.im + Kimi.ai AI-2027 Workspace.

Wraps the real ``ai2027_protocol.server.create_app`` backend without modifying any
watched file in ``python-2027/`` or ``first_dollar_kit/``, and exposes:
- ``GET /``, ``GET /app``, ``GET /new_chat`` -> Arabic Manus/Kimi UI tailored to AI-2027
- ``GET /classic-studio`` -> Original bilingual Studio UI (``static/studio.html``)
- ``GET /v1/print-kit/meta`` -> Frozen ``first_dollar_kit`` offer & templates metadata
- ``POST /v1/print-kit/inspect`` -> Literal, unmodified print-order inspection + 6-item table
- ``POST /v1/print-kit/bundle-zip`` -> Verified 7-file client delivery ZIP with ``verify_bundle.py``
- All existing ``/v1/studio/*``, ``/v1/security/*``, ``/v1/research/*``, ``/v1/audit``, ``/v1/budget`` routes
"""
from __future__ import annotations

import io
import pathlib
import sys
import tempfile
import zipfile
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
for extra_path in (REPO_ROOT, REPO_ROOT / "kernel-2027", REPO_ROOT / "python-2027" / "src"):
    s_path = str(extra_path)
    if s_path not in sys.path:
        sys.path.insert(0, s_path)

from ai2027_protocol.server import create_app as create_studio_backend  # noqa: E402
from first_dollar_kit.engine import (  # noqa: E402
    OFFER_SPEC,
    OUTREACH_TEMPLATES,
    PROSPECT_SLOTS_20,
    build_delivery_bundle,
    run_prototype_task,
    verify_delivery_manifest,
)
from kernel2027 import sha256_bytes  # noqa: E402

UI_HTML_PATH = pathlib.Path(__file__).resolve().parent / "ui.html"
CLASSIC_STUDIO_HTML_PATH = (
    REPO_ROOT / "python-2027" / "src" / "ai2027_protocol" / "static" / "studio.html"
)


class PrintInspectPayload(BaseModel):
    """Literal sample inspection request passed unmodified to first_dollar_kit."""

    task_type: str = Field(default="print_shop", min_length=2, max_length=32)
    raw_input: str = Field(min_length=1, max_length=12_000)


class DeliveryBundlePayload(BaseModel):
    """Client delivery ZIP generation request using frozen first_dollar_kit."""

    client_name: str = Field(default="عميل تجريبي (منقّح)", max_length=160)
    business_type: str = Field(default="مطبعة ملابس", max_length=160)
    task_type: str = Field(default="print_shop", min_length=2, max_length=32)
    sample_input: str = Field(min_length=1, max_length=12_000)
    total_price_egp: int = Field(default=400, ge=300, le=50_000)


def _build_six_item_table(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the 6-item Arabic print-shop inspection table without guessing missing fields."""
    order = result.get("structured_order") or {}
    sizes = order.get("sizes_breakdown") or {}
    sizes_total = order.get("sizes_total")
    stated_total = order.get("stated_total")
    screen_colors = order.get("screen_colors")
    garment_color = order.get("garment_color")
    ink_type = order.get("ink_type")
    dims = order.get("print_dimensions_cm")
    warnings = result.get("quality_warnings") or []
    ready = bool(result.get("ready_for_screen_exposure"))
    gate = result.get("human_approval_gate") or {}

    if sizes:
        sizes_str = " ، ".join(f"{k}: {v}" for k, v in sizes.items())
        sizes_status = "ok"
    else:
        sizes_str = "غير مستخرج (لم تُذكر مقاسات مفصّلة بالصيغة المدعومة)"
        sizes_status = "missing"

    qty_mismatch = any("تضارب كميات" in w for w in warnings)
    if sizes_total is not None and stated_total is not None:
        total_str = (
            f"مجموع المقاسات = {sizes_total} | الإجمالي المذكور = {stated_total}"
            + (" (مطابق ✓)" if sizes_total == stated_total else " (تضارب كميات ⚠)")
        )
        total_status = "warn" if qty_mismatch else "ok"
    elif sizes_total is not None:
        total_str = f"{sizes_total} قطعة (من مجموع المقاسات)"
        total_status = "ok"
    elif stated_total is not None:
        total_str = f"{stated_total} قطعة (إجمالي مذكور بدون تفصيل مقاسات)"
        total_status = "warn"
    else:
        total_str = "غير محدد في النص"
        total_status = "missing"

    if screen_colors is not None:
        colors_str = f"{screen_colors} شبلونة/ألوان" + (
            f" · لون القماش: {garment_color}" if garment_color else " · لون القماش غير محدد"
        )
        colors_status = "ok" if garment_color else "warn"
    else:
        colors_str = "غير مستخرج (ناقص قبل تصوير الشبلونة)" + (
            f" · لون القماش: {garment_color}" if garment_color else ""
        )
        colors_status = "missing"

    return [
        {
            "key": "sizes_extraction",
            "label": "استخراج المقاسات",
            "value": sizes_str,
            "status": sizes_status,
        },
        {
            "key": "pieces_total",
            "label": "مجموع القطع",
            "value": total_str,
            "status": total_status,
        },
        {
            "key": "colors",
            "label": "الألوان",
            "value": colors_str,
            "status": colors_status,
        },
        {
            "key": "ink_type",
            "label": "نوع الحبر",
            "value": ink_type or "غير محدد (ناقص قبل التصوير)",
            "status": "ok" if ink_type else "missing",
        },
        {
            "key": "print_dimensions",
            "label": "أبعاد الطباعة",
            "value": dims or "غير محدد بالسنتيمتر (ناقص قبل التصوير)",
            "status": "ok" if dims else "missing",
        },
        {
            "key": "operation_approval",
            "label": "موافقة التشغيل",
            "value": (
                f"بوابة الإنسان: {gate.get('outcome', 'PENDING')} · "
                + (
                    "جاهز للمراجعة البشرية قبل التصوير"
                    if ready
                    else "موقوف لحين استكمال النواقص/التحذيرات وموافقة الإنسان"
                )
            ),
            "status": "ok" if ready else "warn",
        },
    ]


def _check_same_origin(request: Request) -> None:
    """Reject cross-origin browser mutations when an Origin header is supplied."""
    origin = (request.headers.get("origin") or "").strip()
    if not origin:
        return
    host = (request.headers.get("host") or "").strip()
    parsed = urlparse(origin)
    if not host or parsed.netloc != host:
        raise HTTPException(
            status_code=403,
            detail="تم رفض طلب خارجي العبور (Cross-Origin Request Blocked).",
        )


def create_manus_ar_app(
    *,
    workspace_root: pathlib.Path | None = None,
    studio_dir: pathlib.Path | None = None,
    preview_iframe: bool = True,
) -> Any:
    """Create the unified Arabic Manus/Kimi UI + AI-2027 Studio ASGI application."""
    root = (workspace_root or REPO_ROOT).resolve()
    resolved_studio_dir = (
        studio_dir or pathlib.Path("/tmp/ai2027_studio_runtime")
    ).resolve()
    resolved_studio_dir.mkdir(parents=True, exist_ok=True)

    core_app: FastAPI = create_studio_backend(
        workspace_root=root,
        studio_dir=resolved_studio_dir,
        require_auth=False,
    )

    # Remove default `/` route from core_app so `/` serves our Arabic Manus/Kimi UI
    core_app.router.routes[:] = [
        r for r in core_app.router.routes if getattr(r, "path", None) != "/"
    ]

    def _serve_arabic_ui() -> HTMLResponse:
        html = UI_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(
            content=html,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    @core_app.get("/", response_class=HTMLResponse, include_in_schema=False)
    @core_app.get("/app", response_class=HTMLResponse, include_in_schema=False)
    @core_app.get("/app/{subpath:path}", response_class=HTMLResponse, include_in_schema=False)
    @core_app.get("/new_chat", response_class=HTMLResponse, include_in_schema=False)
    async def arabic_workspace_home(subpath: str = "") -> HTMLResponse:
        """Serve the 1:1 Manus.im/app replica workspace (with full EN/AR + AI-2027 integration)."""
        _ = subpath
        return _serve_arabic_ui()

    @core_app.get("/classic-studio", response_class=HTMLResponse, include_in_schema=False)
    async def classic_studio_home() -> HTMLResponse:
        """Preserve access to the classic bilingual AI-2027 Agent Studio UI."""
        html = CLASSIC_STUDIO_HTML_PATH.read_text(encoding="utf-8")
        return HTMLResponse(
            content=html,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @core_app.get("/v1/print-kit/meta")
    async def print_kit_meta() -> dict[str, Any]:
        """Return frozen First-Dollar print-shop offer specification and outreach templates."""
        return {
            "offer": OFFER_SPEC,
            "templates": OUTREACH_TEMPLATES,
            "slots_20": PROSPECT_SLOTS_20,
            "frozen_engine_ref": "f1cac38",
            "execution_mode": "deterministic_rules_kernel2027",
        }

    @core_app.post("/v1/print-kit/inspect")
    async def print_kit_inspect(
        payload: PrintInspectPayload, request: Request
    ) -> dict[str, Any]:
        """Execute literal, unmodified sample inspection via first_dollar_kit.engine."""
        _check_same_origin(request)
        try:
            # Pass raw_input 100% unmodified — never rewrite or normalize to help regexes.
            res = run_prototype_task(payload.task_type, payload.raw_input)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        six_items = (
            _build_six_item_table(res) if payload.task_type == "print_shop" else []
        )
        return {
            **res,
            "execution_proof": {
                "executed_in_runtime": True,
                "engine": "first_dollar_kit.engine.run_prototype_task",
                "llm_used": False,
                "input_modified": False,
            },
            "inspection_6_items": six_items,
        }

    @core_app.post("/v1/print-kit/bundle-zip")
    async def print_kit_bundle_zip(
        payload: DeliveryBundlePayload, request: Request
    ) -> Response:
        """Generate and verify a 7-file client delivery ZIP bundle with verify_bundle.py."""
        _check_same_origin(request)
        try:
            with tempfile.TemporaryDirectory(prefix="ai2027_delivery_") as tmp_dir:
                out_path = pathlib.Path(tmp_dir) / "bundle"
                bundle_meta = build_delivery_bundle(
                    out_path,
                    client_name=payload.client_name,
                    business_type=payload.business_type,
                    task_type=payload.task_type,
                    sample_input=payload.sample_input,
                    total_price_egp=payload.total_price_egp,
                )
                ver = verify_delivery_manifest(out_path)
                if not ver.get("ok"):
                    raise HTTPException(
                        status_code=500,
                        detail=f"فشل التحقق من سلامة الحزمة: {ver.get('errors')}",
                    )
                mem_zip = io.BytesIO()
                with zipfile.ZipFile(
                    mem_zip, mode="w", compression=zipfile.ZIP_DEFLATED
                ) as zf:
                    for fp in sorted(out_path.iterdir(), key=lambda p: p.name):
                        if fp.is_file():
                            zf.write(fp, arcname=fp.name)
                zip_bytes = mem_zip.getvalue()
                zip_sha = sha256_bytes(zip_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="ai2027-client-delivery-bundle.zip"',
                "X-Bundle-Sha256": zip_sha,
                "X-Manifest-Sha256": str(bundle_meta.get("manifest_canonical_sha256", "")),
            },
        )

    async def unified_asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await core_app(scope, receive, send)
            return

        if scope.get("path") == "/" and scope.get("method") in {"GET", "HEAD"}:
            scope = {**scope, "path": "/app"}

        if not preview_iframe:
            await core_app(scope, receive, send)
            return

        async def wrapped_send(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = message.get("headers") or []
                filtered = [
                    (k, v)
                    for (k, v) in raw_headers
                    if k.lower() != b"x-frame-options"
                ]
                message = {**message, "headers": filtered}
            await send(message)

        await core_app(scope, receive, wrapped_send)

    return unified_asgi
