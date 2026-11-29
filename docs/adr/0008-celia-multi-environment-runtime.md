# ADR 0008 — CELIA Multi-Environment Runtime (Hybrid On-Demand Execution across Browser, Linux, Windows, PowerShell, and Python)

- **Status**: Accepted
- **Date**: 2026-11-29
- **Context**: `ai-2027` already owns the shared reliability primitives
  (`kernel-2027`: fail-closed approvals, hash-chained audit, secret redaction,
  idempotency, circuit breakers, endpoint validation), the Free-First planner,
  router, and L1 memory (`python-2027` + `memory/`), the DAG state machine
  (`fleet-2027`), the Stage-1 local browser bridge (`browser_skill_adapter`,
  ADR 0005), and the read-only Windows readiness inspector
  (`scripts/setup_windows_environment.ps1`, PR #211). What was missing is a
  unified **Multi-Environment Runtime** allowing CELIA (`CELIA.SH 2027`) to
  execute multi-step goals across **Browser, Linux, Windows, PowerShell, and
  Python** without losing task context, without coupling OS/tool specifics into
  the kernel, without exhausting a **4 GB RAM** local workstation, and without
  violating `MAX_SPEND_USD = 0` or `ADR-0001` (evidence before claims).

## Decision

1. **Dedicated decoupled layer (`celia_runtime/`)**:
   - Introduce `celia_runtime` as a stdlib-only top-level engine that imports
     `kernel2027` via `_kernel_path.py` (enrolled in `scripts/kernel_guard.py`
     and `kernel-2027/adoption.json`) rather than duplicating reliability
     primitives or modifying `kernel-2027` with OS-specific logic.
   - Every environment integrates solely through the `EnvironmentAdapter`
     contract (`kind`, `probe()`, `execute(step, sandbox_dir)`).

2. **Hybrid On-Demand operating mode (`LOCAL_ON_DEMAND` + `ISOLATED_SANDBOX` + `REMOTE_FREE_WORKER`)**:
   - Environments are **lazy / on-demand** — never booted simultaneously.
   - `EnvironmentManager` enforces a memory governor sized by default for a
     **4 GB RAM** host (`max_heavy_concurrent = 1`): acquiring a heavy
     environment lease releases any prior heavy lease before activation.
   - Heavy or non-native workloads can target `ISOLATED_SANDBOX` or an
     explicitly configured zero-cost/self-hosted worker (`REMOTE_FREE_WORKER`,
     validated via `kernel2027.validate_endpoint`); when a target or OS is
     absent on the current host, the runtime returns an honest `UNAVAILABLE`
     status (never a simulated `VERIFIED` result, per ADR 0001).

3. **Full five-environment scope under one contract**:
   - `browser`: read-only HTTPS/loopback page inspection with
     `untrusted_page_data: true` tagging and secret redaction, designed to pair
     with `browser_skill_adapter` (interactive owner-approved sessions) and
     headless browser runners when installed.
   - `linux`: POSIX shell (`sh`/`bash`) inspection and sandbox-confined task
     execution.
   - `windows`: Win32/NTFS confined workspace operations and host readiness
     inspection (bridging `scripts/setup_windows_environment.ps1` on Windows;
     honestly `UNAVAILABLE` on non-Windows hosts).
   - `powershell`: `pwsh` / `powershell.exe` `-NoProfile -NonInteractive`
     inspection and sandbox-confined automation.
   - `python`: isolated `sys.executable -I -B` execution with a sanitized
     environment and independent artifact verification.

4. **Four-tier fail-closed Permission Gateway (`PermissionLevel`)**:
   - **Level 1 — `READ_ONLY` (`risk="low"`, default)**: passive status/file/page
     inspection; auto-allowed under default policy.
   - **Level 2 — `SANDBOX_EXEC` (`risk="medium"`)**: execution confined to an
     ephemeral sandbox directory with scrubbed environment variables and strict
     timeouts; allowed only when session ceiling >= `SANDBOX_EXEC` or explicitly
     granted.
   - **Level 3 — `APPROVED_WRITE` (`risk="high"`)**: creating or modifying
     confined project files; requires an explicit `OperatorGrant` resolved via
     `kernel2027.decide()`.
   - **Level 4 — `PRIVILEGED_OPS` (`risk="critical"`)**: service, package, or
     system mutations; never auto-approved (`NEVER_AUTO` in `kernel2027`) and
     requires a single-use, step-bound `PrivilegedGrant` whose replay is blocked
     via `kernel2027.effect_key`.

5. **Independent Verification & Hash-Chained Evidence Ledger**:
   - Adapter return values are not trusted on their own: `IndependentVerifier`
     re-reads every declared output artifact from disk, enforces sandbox path
     confinement (no traversal, symlinks escaping root, or Windows reserved
     names/ADS), and records `kernel2027.sha256_file` digests.
   - Every permission verdict, lease transition, execution receipt, and
     verification outcome is redacted (`kernel2027.redact`) and linked into a
     tamper-evident `EvidenceLedger` (`kernel2027.audit_link` / `verify_chain`).
   - `TaskOrchestrator` preserves redacted `TaskContext` across environment
     transitions and supports deterministic JSON checkpoint/resume.

## Consequences

- **Positive**: CELIA gains a single, auditable computer runtime spanning
  Browser, Linux, Windows, PowerShell, and Python while respecting 4 GB RAM
  machines, `$0` spend, and strict fail-closed permissions.
- **Boundaries & Honest Limits**:
  - Phase 1 ships full `L1 READ_ONLY` and `L2 SANDBOX_EXEC` adapters plus `L3`
    confined file writes and `L4` gate enforcement; interactive GUI automation
    (Playwright DOM clicks / `bsk` pairing / Win32 GUI control) remains opt-in
    on hosts where those binaries and owner approvals are present.
  - Linux CI (`ubuntu-latest`) proves `linux` + `python` + loopback `browser`
    live, while Windows CI (`windows-latest`) proves `windows` + `powershell` +
    `python` + loopback `browser` live.
- **Phase 2 — Autonomous Discovery, Self-Healing & SQLite Capability Registry**:
  - `AutonomousScout` matches zero-dependency Python stdlib blueprints first and
    queries allowlisted open-source endpoints (`api.github.com`,
    `raw.githubusercontent.com`, `r.jina.ai`) through `kernel2027.validate_endpoint`,
    `RetryPolicy(max_attempts=3)`, and `CircuitBreaker`. External docs are tagged
    `untrusted_external_docs=True`; any `pip install` hints are extracted strictly
    as inert `GatedPipSuggestion` records gated behind Level-4 `PRIVILEGED_OPS`.
  - `AstSafetyGate` enforces `stdlib_first_gated_pip` statically before any
    candidate script reaches `PythonEnvironmentAdapter`, blocking reflection/builtin
    identifier aliasing (`eval`, `__import__`, `getattr`, `__builtins__`, `sys`,
    `os` module aliasing, frame dunders, and literal path escapes).
  - `ZeroCostSynthesizerRouter` enforces `VERIFIED_FREE_PROVIDER_HOSTS`
    (`openrouter.ai` with mandatory `:free` tag, and loopback `ollama`),
    session call ceilings, no-redirect POST, and `AI2027_MAX_SPEND_USD = 0`.
  - `SelfHealingExecutor` runs up to `max_heal_attempts=2` inside OS-kernel
    isolation (`os_sandbox.py` / `_win_sandbox.py`: Linux `unshare` namespaces +
    Landlock LSM + Seccomp-BPF + `RLIMIT`; Windows zero-network `AppContainer` +
    scoped NTFS `icacls` + `Job Object`; `sys.addaudithook` secondary only),
    isolates candidate drafts in `capability_candidates` so active `PROMOTED`
    rows in `capabilities` are never clobbered, signs promotions with a
    host-isolated `HMAC-SHA256` key, and persists `EvidenceLedger` (`.jsonl` +
    `.head` SHA-256 anchor) failing closed on any tamper or truncation.
