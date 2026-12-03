"""Opt-in, owner-authenticated static self-knowledge API; not mounted in Studio yet."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import Field

from .contracts import StrictModel
from .http_boundary import install_http_boundary
from .system_intelligence_models import SystemSnapshot
from .system_intelligence_query import (
    answer_system_question,
    check_snapshot_integrity,
    snapshot_consistency_findings,
    static_change_impact,
)


class ImpactQuery(StrictModel):
    """A snapshot component reference, not a path or command to execute."""

    component: str = Field(min_length=1, max_length=160)


class SelfVerificationQuery(StrictModel):
    """Select a reported capability for local evidence-file integrity observations."""

    capability_id: str = Field(min_length=1, max_length=160)


def create_self_knowledge_app(snapshot: SystemSnapshot, *, owner_token: str) -> FastAPI:
    """Serve a trusted bootstrap snapshot; all introspection requires the existing boundary.

    Single owner only. No public production posture, browser token distribution,
    per-agent authorization, runtime probes, writes or automatic refresh implied.
    """
    if not 32 <= len(owner_token) <= 512 or any(not 0x21 <= ord(c) <= 0x7E for c in owner_token):
        raise ValueError("A server-only visible-ASCII owner token of length 32-512 is required.")
    check_snapshot_integrity(snapshot)
    app = FastAPI(title="CELIA System Intelligence — static local snapshot", version="0.1.0")
    install_http_boundary(app, token=owner_token)
    prefix = "/v1/system/self"

    @app.get(prefix + "/identity")
    async def identity() -> dict[str, Any]:
        return answer_system_question(snapshot, 1)

    @app.get(prefix + "/architecture")
    @app.get(prefix + "/dependencies")
    async def architecture(
        offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=500)
    ) -> dict[str, Any]:
        return {
            "snapshot_sha256": snapshot.content_sha256,
            "observed_at": snapshot.observed_at,
            "imports": [e.model_dump() for e in snapshot.edges[offset : offset + limit]],
            "imports_total": len(snapshot.edges),
            "declared_dependencies": [
                d.model_dump() for d in snapshot.dependencies[offset : offset + limit]
            ],
            "literal_routes": [r.model_dump() for r in snapshot.routes[offset : offset + limit]],
            "runtime": "NOT_CHECKED",
            "offset": offset,
            "limit": limit,
        }

    @app.get(prefix + "/components")
    async def components() -> dict[str, Any]:
        return answer_system_question(snapshot, 2)

    @app.get(prefix + "/capabilities")
    @app.get(prefix + "/evidence")
    async def capabilities() -> dict[str, Any]:
        return {
            "snapshot_sha256": snapshot.content_sha256,
            "observed_at": snapshot.observed_at,
            "reported_capabilities": [c.model_dump() for c in snapshot.capabilities],
            "limitation": "Artifact hash checks do not reexecute tests or prove current freshness.",
        }

    @app.get(prefix + "/runtime")
    async def runtime() -> dict[str, Any]:
        return answer_system_question(snapshot, 7)

    @app.get(prefix + "/limitations")
    @app.get(prefix + "/unknowns")
    async def limitations() -> dict[str, Any]:
        return answer_system_question(snapshot, 19)

    @app.get(prefix + "/risks")
    async def risks() -> dict[str, Any]:
        return {
            "snapshot_sha256": snapshot.content_sha256,
            "observed_at": snapshot.observed_at,
            "static_consistency_findings": snapshot_consistency_findings(snapshot),
            "security_audit": "NOT_CHECKED",
        }

    @app.get(prefix + "/memory")
    async def historical_scope() -> dict[str, Any]:
        return {
            "snapshot_sha256": snapshot.content_sha256,
            "observed_at": snapshot.observed_at,
            "status": "NOT_CHECKED",
            "limitation": "No incident/history/risk database inspected.",
        }

    @app.get(prefix + "/questions")
    async def question(number: int = Query(ge=1, le=20)) -> dict[str, Any]:
        return answer_system_question(snapshot, number)

    @app.post(prefix + "/change-impact")
    async def impact(payload: ImpactQuery) -> dict[str, Any]:
        try:
            return static_change_impact(snapshot, payload.component)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Component not observed.") from exc

    @app.post(prefix + "/diagnose")
    async def diagnose(payload: ImpactQuery) -> dict[str, Any]:
        if payload.component not in {c.component_id for c in snapshot.components}:
            raise HTTPException(status_code=404, detail="Component not observed.")
        return {
            "component": payload.component,
            "root_cause": "UNKNOWN",
            "snapshot_sha256": snapshot.content_sha256,
            "limitation": "Static discovery cannot diagnose a runtime incident.",
        }

    @app.post(prefix + "/verify")
    async def verify(payload: SelfVerificationQuery) -> dict[str, Any]:
        for capability in snapshot.capabilities:
            if capability.capability_id == payload.capability_id:
                return {
                    "observation": capability.model_dump(),
                    "observed_at": snapshot.observed_at,
                    "snapshot_sha256": snapshot.content_sha256,
                    "limitation": "Saved integrity observation; no live recheck or tool dispatch.",
                }
        raise HTTPException(status_code=404, detail="Capability not observed.")

    return app
