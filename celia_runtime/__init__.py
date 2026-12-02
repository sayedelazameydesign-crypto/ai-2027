"""CELIA Multi-Environment & Self-Discovering Runtime (ADR 0008 Phase 1 + Phase 2).

Unified, kernel-backed execution runtime across Browser, Linux, Windows,
PowerShell, and Python with:
  - 4-tier fail-closed permissions & 4 GB RAM on-demand leases (Phase 1)
  - Independent artifact verification & hash-chained evidence ledgers (Phase 1)
  - AutonomousScout open-source/stdlib discovery with bounded retries (Phase 2)
  - Pre-execution AstSafetyGate under stdlib_first_gated_pip policy (Phase 2)
  - ZeroCostSynthesizerRouter + SelfHealingExecutor + SQLite CapabilityRegistry
    separating sandbox verification from SHA-256-pinned human promotion (Phase 2)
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
from .ast_guard import (
    AstInspectionReport,
    AstSafetyGate,
    GatedPipSuggestion,
    extract_gated_pip_suggestions,
    strip_markdown_code_fences,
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
from .ledger import EvidenceLedger, IndependentVerifier, LedgerTamperError, VerificationReport
from .manager import (
    EnvironmentLease,
    EnvironmentManager,
    ResourceBudgetError,
    build_default_memory_profile,
    detect_host_ram_mb,
)
from .orchestrator import TaskContext, TaskOrchestrator, TaskPlan, TaskRunReport
from .os_sandbox import run_python_in_os_sandbox
from .permissions import (
    OperatorGrant,
    PermissionGateway,
    PrivilegedGrant,
    REPLAY_LEDGER_ENV_VAR,
    TRUSTED_OPERATION_MIN_LEVELS,
    compute_request_digest,
    resolve_replay_ledger_path,
)
from .registry import (
    ApprovalNotificationCard,
    CapabilityGovernanceError,
    CapabilityRecord,
    CapabilityRegistry,
    CapabilityStatus,
    CapabilityTamperError,
    compute_promotion_hmac,
)
from .scout import (
    AutonomousScout,
    HttpResponseData,
    ScoutDiscoveryError,
    ScoutSolution,
    StdlibBlueprint,
    clean_documentation_text,
)
from .self_healing import (
    MAX_SPEND_USD,
    ProviderExhaustedError,
    SelfHealingExecutor,
    SelfHealingOutcome,
    SynthesisPrompt,
    SynthesisResult,
    ZeroCostProviderSpec,
    ZeroCostSynthesizerRouter,
    build_default_zero_cost_specs,
)
from .synthesizer_router import VERIFIED_FREE_PROVIDER_HOSTS, ZeroCostPolicyError, assert_zero_spend_budget

__all__ = [
    "MAX_SPEND_USD",
    "VERIFIED_FREE_PROVIDER_HOSTS",
    "AdapterOutcome",
    "ApprovalNotificationCard",
    "AstInspectionReport",
    "AstSafetyGate",
    "AutonomousScout",
    "BrowserEnvironmentAdapter",
    "CapabilityGovernanceError",
    "CapabilityRecord",
    "CapabilityRegistry",
    "CapabilityStatus",
    "CapabilityTamperError",
    "EnvironmentAdapter",
    "EnvironmentCapabilities",
    "EnvironmentKind",
    "EnvironmentLease",
    "EnvironmentManager",
    "EvidenceLedger",
    "ExecutionReceipt",
    "ExecutionTarget",
    "GatedPipSuggestion",
    "HttpResponseData",
    "IndependentVerifier",
    "LedgerTamperError",
    "LinuxEnvironmentAdapter",
    "MemoryProfile",
    "OperatorGrant",
    "PermissionGateway",
    "PrivilegedGrant",
    "REPLAY_LEDGER_ENV_VAR",
    "TRUSTED_OPERATION_MIN_LEVELS",
    "compute_request_digest",
    "resolve_replay_ledger_path",
    "PermissionLevel",
    "PowerShellEnvironmentAdapter",
    "ProviderExhaustedError",
    "PythonEnvironmentAdapter",
    "ResourceBudgetError",
    "SandboxPathError",
    "ScoutDiscoveryError",
    "ScoutSolution",
    "SelfHealingExecutor",
    "SelfHealingOutcome",
    "StdlibBlueprint",
    "StepStatus",
    "SynthesisPrompt",
    "SynthesisResult",
    "TaskContext",
    "TaskOrchestrator",
    "TaskPlan",
    "TaskRunReport",
    "TaskStep",
    "VerificationReport",
    "WindowsEnvironmentAdapter",
    "ZeroCostPolicyError",
    "ZeroCostProviderSpec",
    "ZeroCostSynthesizerRouter",
    "assert_zero_spend_budget",
    "build_default_memory_profile",
    "build_default_zero_cost_specs",
    "clean_documentation_text",
    "compute_promotion_hmac",
    "detect_host_ram_mb",
    "extract_gated_pip_suggestions",
    "register_default_adapters",
    "resolve_confined_path",
    "run_python_in_os_sandbox",
    "strip_markdown_code_fences",
]
