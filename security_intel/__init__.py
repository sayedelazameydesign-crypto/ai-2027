"""AI-2027 Security Intelligence (P0/P1) — read-only heuristic scanning + evidence.

What exists today (and what does not):
  * Local, read-only heuristic scanners. Every result is a CANDIDATE, never a
    verified vulnerability. Moving a finding to CONFIRMED / REJECTED /
    REMEDIATED needs a structured VerificationRecord (test node id, CI run,
    PR review or commit URL in this repository) — free text is refused.
  * Known test fixtures are tagged by exact per-line fingerprint and keep
    CANDIDATE status; they are never auto-rejected.
  * Secret VALUES are never stored or printed: secret findings carry only the
    authoritative engine's masked form; dangerous-construct findings carry no
    source excerpt at all.
  * ``LocalSecurityCoordinator`` is a local in-process coordinator. It is NOT a
    Hermes integration — no Hermes service/CLI exists in this package.
  * ``LocalExecutorRouter`` maps task types to local scanner classes. It is NOT
    LLM/model routing. Zero cost: AI2027_MAX_SPEND_USD must be 0.
  * ``RemediationGate`` is a write gate, not a production remediation
    workflow. It only writes with a passkey-signed approval assertion from the
    existing ADR-0006 path, consumed single-use in the existing
    PermissionGateway ledger — no parallel approval store. Without a
    configured approval key it denies every write.
  * Production publishing rides the existing free GitHub Pages workflow only
    after explicit human merge approval; this package never deploys by itself.
"""

from .findings import (
    Finding,
    FindingStatus,
    FindingsBundle,
    Severity,
    VerificationKind,
    VerificationRecord,
    redact_match,
)
from .executor_routing import (
    LocalExecutorRouter,
    RouteDecision,
    SecurityTaskType,
)
from .scanners import (
    DangerousPatternScanner,
    SecretPatternScanner,
    WorkflowPermissionScanner,
    run_full_scan,
)
from .local_coordinator import LocalSecurityCoordinator, SecurityTask
from .remediation import REMEDIATION_ACTION, ProposedFix, RemediationDenied, RemediationGate
from .dashboard import render_dashboard

__all__ = [
    "DangerousPatternScanner",
    "Finding",
    "FindingStatus",
    "FindingsBundle",
    "LocalExecutorRouter",
    "LocalSecurityCoordinator",
    "ProposedFix",
    "REMEDIATION_ACTION",
    "RemediationDenied",
    "RemediationGate",
    "RouteDecision",
    "SecurityTask",
    "SecurityTaskType",
    "SecretPatternScanner",
    "Severity",
    "VerificationKind",
    "VerificationRecord",
    "WorkflowPermissionScanner",
    "redact_match",
    "render_dashboard",
    "run_full_scan",
]
