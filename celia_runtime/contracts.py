"""Core contracts for CELIA Multi-Environment Runtime (ADR 0008).

All reliability primitives (canonical JSON, SHA-256 digests, safe identifiers,
UTC timestamps) come directly from ``kernel2027`` — never re-implemented here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import canonical_json, require_safe_id, sha256_text, utc_now


class EnvironmentKind(str, Enum):
    """The five supported execution environments in CELIA.SH 2027."""

    BROWSER = "browser"
    LINUX = "linux"
    WINDOWS = "windows"
    POWERSHELL = "powershell"
    PYTHON = "python"


class ExecutionTarget(str, Enum):
    """Hybrid execution placement modes (ADR 0008)."""

    LOCAL_ON_DEMAND = "local_on_demand"
    ISOLATED_SANDBOX = "isolated_sandbox"
    REMOTE_FREE_WORKER = "remote_free_worker"


class PermissionLevel(IntEnum):
    """Four-tier permission model mapped 1-to-1 onto kernel2027 risk levels."""

    READ_ONLY = 1
    SANDBOX_EXEC = 2
    APPROVED_WRITE = 3
    PRIVILEGED_OPS = 4

    @property
    def kernel_risk(self) -> str:
        mapping = {
            PermissionLevel.READ_ONLY: "low",
            PermissionLevel.SANDBOX_EXEC: "medium",
            PermissionLevel.APPROVED_WRITE: "high",
            PermissionLevel.PRIVILEGED_OPS: "critical",
        }
        return mapping[self]


class StepStatus(str, Enum):
    """Honest step states — unavailable tools never masquerade as VERIFIED."""

    VERIFIED = "verified"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


class SandboxPathError(ValueError):
    """Raised when a relative path attempts to escape the confined sandbox."""


_WINDOWS_RESERVED = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def resolve_confined_path(root: Path, relative_path: str) -> Path:
    """Resolve ``relative_path`` strictly inside ``root`` across POSIX and Windows."""
    raw = relative_path.strip()
    if not raw or "\x00" in raw:
        raise SandboxPathError("Artifact path must be non-empty and free of NUL bytes")
    lowered = raw.lower()
    if "%2e" in lowered or "%2f" in lowered or "%5c" in lowered:
        raise SandboxPathError(f"URL-encoded traversal refused: {relative_path!r}")
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized:
        raise SandboxPathError(f"Absolute or stream path escapes sandbox: {relative_path!r}")
    parts = [part for part in normalized.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        raise SandboxPathError(f"Dot-segment path escapes sandbox: {relative_path!r}")
    for part in parts:
        stem = part.split(".", 1)[0].rstrip(" .").upper()
        if stem in _WINDOWS_RESERVED or part.endswith(".") or part.endswith(" "):
            raise SandboxPathError(f"Windows-unsafe path segment refused: {part!r}")

    resolved_root = root.resolve()
    candidate = (resolved_root / Path(*parts)).resolve()
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise SandboxPathError(f"Path {relative_path!r} escapes sandbox root") from exc
    return candidate


@dataclass(frozen=True)
class MemoryProfile:
    """Host memory envelope governing concurrent on-demand environments."""

    host_ram_mb: int = 4096
    reserve_os_mb: int = 1024
    max_heavy_concurrent: int = 1

    @property
    def available_budget_mb(self) -> int:
        return max(256, self.host_ram_mb - self.reserve_os_mb)


@dataclass(frozen=True)
class EnvironmentCapabilities:
    """Live readiness probe result for a single environment adapter."""

    environment: EnvironmentKind
    available: bool
    supported_targets: tuple[ExecutionTarget, ...]
    estimated_ram_mb: int
    heavy: bool
    summary: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "environment": self.environment.value,
            "available": self.available,
            "supported_targets": [t.value for t in self.supported_targets],
            "estimated_ram_mb": self.estimated_ram_mb,
            "heavy": self.heavy,
            "summary": self.summary,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class TaskStep:
    """One declarative unit of work targeting a specific environment."""

    step_id: str
    environment: EnvironmentKind
    operation: str
    params: Mapping[str, Any] = field(default_factory=dict)
    required_level: PermissionLevel = PermissionLevel.READ_ONLY
    preferred_target: ExecutionTarget = ExecutionTarget.LOCAL_ON_DEMAND
    expected_artifacts: tuple[str, ...] = ()
    timeout_s: float = 15.0
    continue_on_unavailable: bool = False

    def __post_init__(self) -> None:
        require_safe_id(self.step_id, where="TaskStep.step_id")
        require_safe_id(self.operation, where="TaskStep.operation")
        if self.timeout_s <= 0 or self.timeout_s > 300:
            raise ValueError("timeout_s must be in (0, 300]")

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "environment": self.environment.value,
            "operation": self.operation,
            "params": dict(self.params),
            "required_level": int(self.required_level),
            "preferred_target": self.preferred_target.value,
            "expected_artifacts": list(self.expected_artifacts),
            "timeout_s": self.timeout_s,
            "continue_on_unavailable": self.continue_on_unavailable,
        }


@dataclass(frozen=True)
class AdapterOutcome:
    """Unverified raw execution output returned by an EnvironmentAdapter."""

    ok: bool
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    structured: Mapping[str, Any] = field(default_factory=dict)
    unavailable_reason: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class ExecutionReceipt:
    """Redacted, independently verified step receipt recorded in EvidenceLedger."""

    step_id: str
    environment: EnvironmentKind
    operation: str
    target: ExecutionTarget
    permission_level: PermissionLevel
    status: StepStatus
    exit_code: int
    stdout: str
    stderr: str
    structured: Mapping[str, Any]
    verified_artifacts: Mapping[str, str]
    started_at: str
    finished_at: str
    error: str | None = None
    receipt_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.receipt_sha256:
            digest = sha256_text(
                canonical_json(
                    {
                        "step_id": self.step_id,
                        "environment": self.environment.value,
                        "operation": self.operation,
                        "target": self.target.value,
                        "permission_level": int(self.permission_level),
                        "status": self.status.value,
                        "exit_code": self.exit_code,
                        "stdout": self.stdout,
                        "stderr": self.stderr,
                        "structured": dict(self.structured),
                        "verified_artifacts": dict(self.verified_artifacts),
                        "started_at": self.started_at,
                        "finished_at": self.finished_at,
                        "error": self.error,
                    }
                )
            )
            object.__setattr__(self, "receipt_sha256", digest)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "environment": self.environment.value,
            "operation": self.operation,
            "target": self.target.value,
            "permission_level": int(self.permission_level),
            "status": self.status.value,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "structured": dict(self.structured),
            "verified_artifacts": dict(self.verified_artifacts),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "receipt_sha256": self.receipt_sha256,
        }


def make_timestamp() -> str:
    """UTC timestamp helper delegating to kernel2027.utc_now."""
    return utc_now()


@runtime_checkable
class EnvironmentAdapter(Protocol):
    """Decoupled environment contract — adapters never depend on kernel policy."""

    @property
    def kind(self) -> EnvironmentKind:
        ...

    def probe(self) -> EnvironmentCapabilities:
        ...

    def execute(
        self,
        step: TaskStep,
        workspace_dir: Path,
        context_snapshot: Mapping[str, Any],
    ) -> AdapterOutcome:
        ...
