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
| `ledger.py` | `IndependentVerifier` (separate disk re-read + `kernel2027.sha256_file`) and persistent append-only `EvidenceLedger` (`.jsonl` + `.head` SHA-256 anchor, `LedgerTamperError` fail-closed) |
| `manager.py` | `EnvironmentManager`: passive capability discovery, 4 GB RAM lease governor (`max_heavy_concurrent = 1`), and hybrid target resolution (`LOCAL_ON_DEMAND`, `ISOLATED_SANDBOX`, `REMOTE_FREE_WORKER`) |
| `os_sandbox.py` / `_win_sandbox.py` | **Phase 2.1:** OS-kernel Python sandbox — Linux (`unshare` namespaces + Kernel Landlock LSM + Seccomp-BPF + `RLIMIT` + process-group kill) & Windows (zero-network `AppContainer` + scoped NTFS `icacls` + `Job Object`), with `sys.addaudithook` strictly secondary |
| `adapters.py` | Concrete `Browser`, `Linux`, `Windows`, `PowerShell`, and `Python` adapters with sanitized child environments (`_sanitized_env`, isolated `HOME`/`TEMP`, zero HMAC/secret leakage) |
| `orchestrator.py` | `TaskOrchestrator`, continuous cross-environment `TaskContext`, and deterministic JSON checkpoint/resume |
| `ast_guard.py` | **Phase 2 / 2.1:** Hardened `AstSafetyGate` banning reflection/builtin identifier aliasing (`eval`, `__import__`, `getattr`, `__builtins__`, `sys`, `os` aliasing, frame dunders, path escapes) + `GatedPipSuggestion` extractor |
| `scout.py` | **Phase 2 / 2.1:** `AutonomousScout` with redirect-SSRF & DNS private-IP protection (`_ValidatedRedirectHandler`), stdlib blueprints, and bounded-retry discovery |
| `registry.py` / `_registry_crypto.py` | **Phase 2 / 2.1:** SQLite `CapabilityRegistry` isolating unapproved `capability_candidates` from `HMAC-SHA256`-signed `PROMOTED` rows in `capabilities` (`CapabilityTamperError` fail-closed) |
| `self_healing.py` / `synthesizer_router.py` | **Phase 2 / 2.1:** `ZeroCostSynthesizerRouter` (`VERIFIED_FREE_PROVIDER_HOSTS`, mandatory `:free` on `openrouter.ai`, `AI2027_MAX_SPEND_USD=0`, session call cap) + `SelfHealingExecutor` |
| `test_phase21_security.py` | **Phase 2.1:** Permanent 8-gate adversarial security regression suite executed on both Linux and Windows CI |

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

# Run full offline test suites (Phase 1 + Phase 2 + Phase 2.1 Adversarial Security)
python3 -m unittest celia_runtime.test_runtime celia_runtime.test_self_healing celia_runtime.test_phase21_security -v
```
