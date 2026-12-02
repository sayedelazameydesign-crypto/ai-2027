"""AI-2027 Security Intelligence (P0/P1) — read-only scanning + evidence + approval gates.

Design contract (from the Security Intelligence 2027 plan):
  * Hermes is an EXTERNAL ADAPTER boundary only — it never replaces kernel2027
    and never becomes a control center.
  * Every scanner result is a CANDIDATE. Nothing becomes CONFIRMED without an
    explicit independent verification reference (test id / human review).
  * Secret VALUES are never stored or printed: matched spans are redacted at
    construction time.
  * Zero cost: routing is local-heuristic-only; any paid or network provider
    decision is refused; AI2027_MAX_SPEND_USD must be 0.
  * Any write (remediation) or privileged action goes through the EXISTING
    celia_runtime.PermissionGateway with full-spec digest binding — no
    parallel permission engine, no duplicate approval store.
  * Production publishing rides the existing free GitHub Pages workflow only
    after explicit human merge approval; this package never deploys by itself.
"""

from .findings import (
    Finding,
    FindingStatus,
    FindingsBundle,
    Severity,
    redact_match,
)
from .model_routing import (
    RouteDecision,
    SecurityTaskType,
    ZeroCostModelRouter,
)
from .scanners import (
    DangerousPatternScanner,
    SecretPatternScanner,
    WorkflowPermissionScanner,
    run_full_scan,
)
from .hermes_adapter import HermesSecurityAdapter, SecurityTask
from .remediation import ProposedFix, RemediationGate
from .dashboard import render_dashboard

__all__ = [
    "DangerousPatternScanner",
    "Finding",
    "FindingStatus",
    "FindingsBundle",
    "HermesSecurityAdapter",
    "ProposedFix",
    "RemediationGate",
    "RouteDecision",
    "SecurityTask",
    "SecurityTaskType",
    "SecretPatternScanner",
    "Severity",
    "WorkflowPermissionScanner",
    "redact_match",
    "render_dashboard",
    "run_full_scan",
]
