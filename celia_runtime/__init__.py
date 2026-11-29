"""CELIA Multi-Environment Runtime (ADR 0008).

Unified, kernel-backed execution runtime across Browser, Linux, Windows,
PowerShell, and Python with 4-tier fail-closed permissions, 4 GB RAM on-demand
leases, independent artifact verification, and hash-chained evidence ledgers.
"""

from __future__ import annotations

from .adapters import (
    BrowserEnvironmentAdapter,
    LinuxEnvironmentAdapter,
    PowerShellEnvironmentAdapter,
    PythonEnvironmentAdapter,
    WindowsEnvironmentAdapter,
    register_default_adapters,
)
from .contracts import (
    AdapterOutcome,
    EnvironmentAdapter,
    EnvironmentCapabilities,
    EnvironmentKind,
    ExecutionReceipt,
    ExecutionTarget,
    MemoryProfile,
    PermissionLevel,
    SandboxPathError,
    StepStatus,
    TaskStep,
    resolve_confined_path,
)
from .ledger import EvidenceLedger, IndependentVerifier, VerificationReport
from .manager import (
    EnvironmentLease,
    EnvironmentManager,
    ResourceBudgetError,
    build_default_memory_profile,
    detect_host_ram_mb,
)
from .orchestrator import TaskContext, TaskOrchestrator, TaskPlan, TaskRunReport
from .permissions import OperatorGrant, PermissionGateway, PrivilegedGrant

__all__ = [
    "AdapterOutcome",
    "BrowserEnvironmentAdapter",
    "EnvironmentAdapter",
    "EnvironmentCapabilities",
    "EnvironmentKind",
    "EnvironmentLease",
    "EnvironmentManager",
    "EvidenceLedger",
    "ExecutionReceipt",
    "ExecutionTarget",
    "IndependentVerifier",
    "LinuxEnvironmentAdapter",
    "MemoryProfile",
    "OperatorGrant",
    "PermissionGateway",
    "PermissionLevel",
    "PowerShellEnvironmentAdapter",
    "PrivilegedGrant",
    "PythonEnvironmentAdapter",
    "ResourceBudgetError",
    "SandboxPathError",
    "StepStatus",
    "TaskContext",
    "TaskOrchestrator",
    "TaskPlan",
    "TaskRunReport",
    "TaskStep",
    "VerificationReport",
    "WindowsEnvironmentAdapter",
    "build_default_memory_profile",
    "detect_host_ram_mb",
    "register_default_adapters",
    "resolve_confined_path",
]
