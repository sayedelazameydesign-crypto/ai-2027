"""Bounded, source-attributed CSIE snapshots; reported proof is not live proof."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from .contracts import StrictModel


class InventoryFile(StrictModel):
    """One enumerated non-sensitive path and the exact coverage of its analysis."""

    path: str
    component: str
    analysis: Literal["python_ast", "manifest", "metadata_only", "archive_metadata", "not_read"]
    sha256: str | None = None
    issue: str | None = None
    symbols: int = 0


class ArchitectureEdge(StrictModel):
    """A static import relationship, never a runtime call or permission grant."""

    source: str
    target: str
    evidence_path: str
    line: int = Field(ge=1)
    kind: Literal["IMPORTS"] = "IMPORTS"
    proof: Literal["STATIC_DISCOVERED"] = "STATIC_DISCOVERED"


class DiscoveredRoute(StrictModel):
    """Literal decorator route; mounting, authentication and reachability unknown."""

    path: str
    method: str
    evidence_path: str
    line: int
    proof: Literal["STATIC_DISCOVERED"] = "STATIC_DISCOVERED"
    runtime: Literal["NOT_CHECKED"] = "NOT_CHECKED"


class DeclaredDependency(StrictModel):
    """Name from a supported manifest, not an installed or vulnerability verdict."""

    name: str
    evidence_path: str
    ecosystem: Literal["python", "javascript"]
    proof: Literal["DECLARED"] = "DECLARED"


class InventoryComponent(StrictModel):
    """Discovered boundary; registry membership does not imply activation."""

    component_id: str
    path_count: int
    status: Literal["ARCHIVED", "REGISTRY_REFERENCED", "DISCOVERED_UNREGISTERED"]
    manifests: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    runtime: Literal["NOT_CHECKED"] = "NOT_CHECKED"


class ReportedCapability(StrictModel):
    """Sanitized registry projection plus a separate local artifact-integrity check."""

    capability_id: str
    component_paths: tuple[str, ...]
    reported_implementation: str
    reported_proof: str
    reported_claim: str
    reported_result: str
    reported_verified_at: str | None
    evidence_path: str | None
    artifact_integrity: Literal["MATCH", "MISMATCH", "UNAVAILABLE", "NOT_CHECKED"]
    current_runtime: Literal["NOT_CHECKED"] = "NOT_CHECKED"
    current_freshness: Literal["VALIDATOR_REQUIRED"] = "VALIDATOR_REQUIRED"
    production_approval: Literal["UNKNOWN"] = "UNKNOWN"


class SystemIdentity(StrictModel):
    """Local Git observations, not a deployed build or verified remote ownership."""

    system: Literal["AI-2027"] = "AI-2027"
    product: Literal["CELIA.SH 2027"] = "CELIA.SH 2027"
    repository_binding: Literal["OPERATOR_SELECTED_LOCAL_CHECKOUT"] = (
        "OPERATOR_SELECTED_LOCAL_CHECKOUT"
    )
    branch: str
    head_sha: str
    dirty: bool
    capture_changed: bool
    environment: Literal["local_inspection"] = "local_inspection"
    production: Literal["NOT_CHECKED"] = "NOT_CHECKED"


class SystemSnapshot(StrictModel):
    """Immutable observation at a time, with explicit non-coverage and a digest."""

    schema_version: Literal[1] = 1
    collector_version: Literal["csie-local-v1"] = "csie-local-v1"
    observed_at: str
    identity: SystemIdentity
    files: tuple[InventoryFile, ...]
    components: tuple[InventoryComponent, ...]
    edges: tuple[ArchitectureEdge, ...]
    routes: tuple[DiscoveredRoute, ...]
    dependencies: tuple[DeclaredDependency, ...]
    capabilities: tuple[ReportedCapability, ...]
    registry_source_sha256: str | None
    enumerated_paths: int
    policy_excluded_paths: int
    unknowns: tuple[str, ...]
    content_sha256: str
