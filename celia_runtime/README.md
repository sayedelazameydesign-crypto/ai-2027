# CELIA Multi-Environment Runtime (`celia_runtime`)

Stdlib-only, `kernel-2027`-backed execution runtime implementing
[ADR 0008](../docs/adr/0008-celia-multi-environment-runtime.md) for **CELIA.SH 2027**:
one decoupled task orchestrator spanning **Browser, Linux, Windows, PowerShell, and Python**
without coupling OS specifics into the kernel, without exceeding a **4 GB RAM** local
budget, and without violating `MAX_SPEND_USD = 0`.

## Components

| Module | Responsibility |
|---|---|
| `contracts.py` | `EnvironmentKind` (`browser`, `linux`, `windows`, `powershell`, `python`), `ExecutionTarget`, `PermissionLevel`, `TaskStep`, `ExecutionReceipt`, `EnvironmentAdapter` protocol, cross-platform `resolve_confined_path` |
| `permissions.py` | Four-tier fail-closed `PermissionGateway` delegating to `kernel2027.approvals` (`decide`, `require_approval`) and blocking Level-4 replay via `kernel2027.effect_key` |
| `ledger.py` | `IndependentVerifier` (separate disk re-read + `kernel2027.sha256_file`) and `EvidenceLedger` (`kernel2027.audit_link` / `verify_chain` + `redact_mapping`) |
| `manager.py` | `EnvironmentManager`: passive capability discovery, 4 GB RAM lease governor (`max_heavy_concurrent = 1`), and hybrid target resolution (`LOCAL_ON_DEMAND`, `ISOLATED_SANDBOX`, `REMOTE_FREE_WORKER`) |
| `adapters.py` | Concrete `Browser`, `Linux`, `Windows`, `PowerShell`, and `Python` adapters with sanitized child environments (`_sanitized_env`) |
| `orchestrator.py` | `TaskOrchestrator`, continuous cross-environment `TaskContext`, and deterministic JSON checkpoint/resume |
| `ast_guard.py` | **Phase 2:** Pre-execution `AstSafetyGate` (`stdlib_first_gated_pip`) + sanitized `GatedPipSuggestion` extractor blocking poisoned `pip install` commands |
| `scout.py` | **Phase 2:** `AutonomousScout` combining built-in stdlib blueprints with bounded-retry (`RetryPolicy`, `CircuitBreaker`, `validate_endpoint`) open-source documentation discovery |
| `registry.py` | **Phase 2:** SQLite WAL `CapabilityRegistry` separating `SANDBOX_VERIFIED` drafts from SHA-256-pinned `PROMOTED` production capabilities + Telegram approval cards |
| `self_healing.py` | **Phase 2:** `ZeroCostSynthesizerRouter` (`MAX_SPEND_USD = 0` provider failover) + `SelfHealingExecutor` (0-token registry reuse, bounded self-healing `max_heal_attempts=2`, 10s isolated sandbox) |

## Four-Tier Permission Model

| Level | Enum | Kernel Risk | Policy |
|---|---|---|---|
| **1** | `READ_ONLY` | `low` | **Default.** Passive status, file, and loopback/HTTPS inspection. |
| **2** | `SANDBOX_EXEC` | `medium` | Ephemeral sandbox execution with scrubbed environment and strict timeout. |
| **3** | `APPROVED_WRITE` | `high` | Confined workspace file creation/modification; requires explicit `OperatorGrant`. |
| **4** | `PRIVILEGED_OPS` | `critical` | System/service/package operations; never auto-approved (`NEVER_AUTO`), requires single-use human `PrivilegedGrant`. |

## Honest Capability Status

- **Implemented & proven live in CI**:
  - `python` + `browser` (read-only loopback/HTTPS HTML inspector with `untrusted_page_data: True`) on both `ubuntu-latest` and `windows-latest`.
  - `linux` (`sh`/POSIX) live on `ubuntu-latest` (reports `UNAVAILABLE` on Windows unless a remote worker is registered).
  - `windows` + `powershell` (including invoking `scripts/setup_windows_environment.ps1`) live on `windows-latest` (reports `UNAVAILABLE` on Linux hosts without `pwsh`).
- **Gated / Opt-in**:
  - Interactive browser DOM sessions (`BrowserSkill` / `Playwright`) report `UNAVAILABLE` until installed and locally paired (`browser_skill_adapter`, ADR 0005).

## Quick Start

```bash
# Passive readiness probe across all 5 environments
python3 -m celia_runtime probe --json

# Run hermetic 5-environment smoke plan with independent SHA-256 verification
python3 -m celia_runtime verify-multi-env --json

# Run hermetic Phase-2 Scout + Failover + AST Gate + Self-Healing + SQLite Promotion smoke loop
python3 -m celia_runtime verify-self-healing --json

# Inspect persisted SQLite CapabilityRegistry & pending Telegram approval cards
python3 -m celia_runtime registry-status --db path/to/capabilities.sqlite3 --json

# Run full offline test suites
python3 -m unittest celia_runtime.test_runtime celia_runtime.test_self_healing -v
```
