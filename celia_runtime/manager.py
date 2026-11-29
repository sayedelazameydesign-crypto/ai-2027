"""Environment Manager: on-demand leases, 4 GB RAM governor & hybrid placement."""

from __future__ import annotations

import ctypes
import os
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from . import _kernel_path as _bootstrap_kernel  # noqa: F401
from kernel2027 import validate_endpoint

from .contracts import (
    EnvironmentAdapter,
    EnvironmentCapabilities,
    EnvironmentKind,
    ExecutionTarget,
    MemoryProfile,
    PermissionLevel,
    TaskStep,
)


class ResourceBudgetError(RuntimeError):
    """Raised when concurrent environment activation exceeds the RAM budget."""


def detect_host_ram_mb() -> int:
    """Measure total physical RAM in MiB on Linux or Windows (conservative 4096 fallback)."""
    if os.name == "posix":
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            try:
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemTotal:"):
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].isdigit():
                            return max(512, int(parts[1]) // 1024)
            except OSError:
                pass
    elif os.name == "nt":
        try:
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return max(512, int(stat.ullTotalPhys // (1024 * 1024)))
        except (AttributeError, OSError):
            pass
    return 4096


def build_default_memory_profile(host_ram_mb: int | None = None) -> MemoryProfile:
    """Create a MemoryProfile tuned for 4 GB hosts when RAM <= 6 GiB."""
    measured = host_ram_mb if host_ram_mb is not None else detect_host_ram_mb()
    max_heavy = 1 if measured <= 6144 else 2
    reserve = 1024 if measured <= 6144 else 2048
    return MemoryProfile(
        host_ram_mb=measured,
        reserve_os_mb=reserve,
        max_heavy_concurrent=max_heavy,
    )


@dataclass(frozen=True)
class EnvironmentLease:
    """Active on-demand environment lease tracked by EnvironmentManager."""

    environment: EnvironmentKind
    target: ExecutionTarget
    estimated_ram_mb: int
    heavy: bool


class EnvironmentManager:
    """Manages the five environment adapters, RAM leases, and hybrid routing."""

    def __init__(
        self,
        *,
        memory_profile: MemoryProfile | None = None,
    ) -> None:
        self._memory_profile = memory_profile or build_default_memory_profile()
        self._adapters: dict[EnvironmentKind, EnvironmentAdapter] = {}
        self._remote_workers: dict[EnvironmentKind, str] = {}
        self._in_flight: dict[EnvironmentKind, EnvironmentLease] = {}
        self._warm_environment: EnvironmentKind | None = None
        self._evictions: int = 0

    @property
    def memory_profile(self) -> MemoryProfile:
        return self._memory_profile

    @property
    def warm_environment(self) -> EnvironmentKind | None:
        return self._warm_environment

    @property
    def eviction_count(self) -> int:
        return self._evictions

    def register_adapter(self, adapter: EnvironmentAdapter) -> None:
        """Register an EnvironmentAdapter explicitly (no import side effects)."""
        self._adapters[adapter.kind] = adapter

    def register_free_remote_worker(self, kind: EnvironmentKind, endpoint_url: str) -> str:
        """Register a verified zero-cost/self-hosted worker URL via kernel2027.validate_endpoint."""
        clean_url = validate_endpoint(endpoint_url, allow_loopback_http=True)
        self._remote_workers[kind] = clean_url
        return clean_url

    def get_adapter(self, kind: EnvironmentKind) -> EnvironmentAdapter:
        if kind not in self._adapters:
            raise KeyError(f"No adapter registered for environment {kind.value!r}")
        return self._adapters[kind]

    def discover_all(self) -> dict[EnvironmentKind, EnvironmentCapabilities]:
        """Run passive readiness probes across all registered adapters."""
        return {kind: adapter.probe() for kind, adapter in self._adapters.items()}

    def resolve_target(
        self,
        step: TaskStep,
        capabilities: EnvironmentCapabilities,
    ) -> tuple[ExecutionTarget | None, str | None]:
        """Choose hybrid ExecutionTarget without silently spending or faking support."""
        if step.preferred_target == ExecutionTarget.REMOTE_FREE_WORKER:
            if step.environment in self._remote_workers:
                return ExecutionTarget.REMOTE_FREE_WORKER, None
            return None, (
                f"No zero-cost remote worker registered for {step.environment.value} "
                "(MAX_SPEND_USD=0 refuses unverified cloud execution)"
            )

        if not capabilities.available:
            if step.environment in self._remote_workers:
                return ExecutionTarget.REMOTE_FREE_WORKER, None
            return None, capabilities.summary

        if step.required_level >= PermissionLevel.SANDBOX_EXEC:
            if ExecutionTarget.ISOLATED_SANDBOX in capabilities.supported_targets:
                return ExecutionTarget.ISOLATED_SANDBOX, None

        if step.preferred_target in capabilities.supported_targets:
            return step.preferred_target, None
        if capabilities.supported_targets:
            return capabilities.supported_targets[0], None
        return None, f"Environment {step.environment.value} has no supported execution target"

    @contextmanager
    def acquire_lease(
        self,
        *,
        capabilities: EnvironmentCapabilities,
        target: ExecutionTarget,
    ) -> Iterator[EnvironmentLease]:
        """Acquire an on-demand lease enforcing RAM and heavy-concurrency ceilings."""
        kind = capabilities.environment
        if kind in self._in_flight:
            raise ResourceBudgetError(f"Environment {kind.value!r} already has an in-flight lease")

        active_ram = sum(item.estimated_ram_mb for item in self._in_flight.values())
        active_heavy = sum(1 for item in self._in_flight.values() if item.heavy)

        if capabilities.heavy and active_heavy >= self._memory_profile.max_heavy_concurrent:
            raise ResourceBudgetError(
                f"Cannot run heavy environment {kind.value!r} concurrently under "
                f"max_heavy_concurrent={self._memory_profile.max_heavy_concurrent}"
            )
        if active_ram + capabilities.estimated_ram_mb > self._memory_profile.available_budget_mb:
            raise ResourceBudgetError(
                f"Environment {kind.value!r} ({capabilities.estimated_ram_mb} MiB) exceeds "
                f"available RAM budget ({self._memory_profile.available_budget_mb - active_ram} MiB free)"
            )

        # Evict any previously warm heavy environment when switching contexts on a 4 GB host.
        if (
            self._warm_environment is not None
            and self._warm_environment != kind
            and self._memory_profile.max_heavy_concurrent == 1
        ):
            self._evictions += 1
            self._warm_environment = None

        lease = EnvironmentLease(
            environment=kind,
            target=target,
            estimated_ram_mb=capabilities.estimated_ram_mb,
            heavy=capabilities.heavy,
        )
        self._in_flight[kind] = lease
        try:
            yield lease
        finally:
            self._in_flight.pop(kind, None)
            self._warm_environment = kind

    def snapshot_status(self) -> dict[str, Any]:
        """Return a JSON-serializable readiness and memory budget summary."""
        discovered = self.discover_all()
        return {
            "memory_profile": {
                "host_ram_mb": self._memory_profile.host_ram_mb,
                "available_budget_mb": self._memory_profile.available_budget_mb,
                "max_heavy_concurrent": self._memory_profile.max_heavy_concurrent,
            },
            "warm_environment": self._warm_environment.value if self._warm_environment else None,
            "evictions": self._evictions,
            "remote_workers": {k.value: v for k, v in self._remote_workers.items()},
            "environments": {k.value: v.to_dict() for k, v in discovered.items()},
        }
