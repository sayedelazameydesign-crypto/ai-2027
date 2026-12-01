# AI-2027 — Permanent Project Memory (`PROJECT_MEMORY.md`)

> **Role of this document:** Stable, long-lived engineering memory for any human or AI agent entering `ai-2027`.
> **What belongs here:** Project identity, mission, architectural roles, permanent security/budget invariants, archive boundaries, and governing ADRs.
> **What does NOT belong here:** Ephemeral commit SHAs, test counts, or current CI run links — those live in [`docs/PROJECT_STATUS.md`](PROJECT_STATUS.md) and [`docs/evidence/registry.json`](evidence/registry.json).

---

## 1. Why AI-2027 Exists

`AI-2027` (also encompassing the `CeliaOS` / `CELIA.SH 2027` agent stack) was built around one foundational thesis (**ADR-0001**):

> **Most AI agent repositories announce completion; AI-2027 agents must carry independent proof.**

The repository serves two distinct, strictly separated purposes:

1. **Live Verified Agent Platform (Root + Core Packages):** A local-first, zero-default-spend (`$0.00`) autonomous engineering platform combining a deterministic stdlib reliability kernel (`kernel-2027`), an async typed protocol & web studio (`python-2027`), Proof-Carrying Autonomy (`L1–L5`), Epistemic Causal Memory, multi-environment cross-OS execution (`celia_runtime`), durable agent orchestration (`fleet-2027`), evidence-gated memory (`memory/`), and mechanical CI security gates.
2. **Frozen 48-Project Upstream Archive (`projects/*`):** A read-only mirror consolidating 48 historical repositories from `@sayedelazameydesign-crypto`'s 68-repo account (`catalog.json`). **Only 1 of the 48 archived projects (`projects/agi-system`) is operationally `PROVEN` inside this repository**; `40` are `DECLARED`, `6` are `SIMULATED`, and `1` is `FAILED`. The archive is preserved evidence, never a claim of 48 live production systems.

---

## 2. Core Subsystems & Responsibilities

| Subsystem | Canonical Path | Responsibility | Dependency Rule |
| --- | --- | --- | --- |
| **Shared Reliability Kernel** | `kernel-2027/` | 10 canonical primitives: secret redaction, SHA-256 helpers, canonical JSON, hash-chained audit log, circuit breakers, backoff, approval policy, idempotency keys, endpoint SSRF/loopback guard, and deterministic intent resolution. | Python stdlib only (`0` third-party imports). |
| **Deterministic Cognitive Kernel** | `projects/agi-system/core/` | 7-stage loop (`Understand -> Plan -> Policy -> Execute -> Verify -> Evidence -> Report`) where writer and verifier share no state. | Python stdlib only; frozen archive contract (`docs/DEVIATIONS.md`). |
| **Python 2027 Protocol & Agent Studio** | `python-2027/src/ai2027_protocol/` | **Primary active development path.** `FreeFirstRouter`, `BudgetGuard`, FastAPI + bilingual RTL/LTR `Agent Studio`, `ProofCarryingExecutor` (`L1–L5`), `CausalExperienceMemory`, `CeliaSecurityFirewall`, `CeliaMemoryStore` (SQLite RAG), `ProtocolAuditor` (R1–R10), `ClaudeAcademyConnector` + MCP server, and `Research Radar v2` (`19` DOI-verified papers + isolated experiment runner). | Declared deps in `python-2027/pyproject.toml` (`fastapi`, `httpx`, `pydantic`, `structlog`, `uvicorn`). Strict `mypy`, `ruff`, `<= 650` LOC/file. |
| **Evidence-Gated L1 Memory** | `memory/` | Admits records only when execution is `VERIFIED` and independent file SHA-256 re-hashing matches; deterministic lexical/IDF retrieval with published recall/FP metrics. | Python stdlib (`sqlite3`) only. |
| **CELIA Multi-Environment Runtime** | `celia_runtime/` | Cross-OS execution (`browser`, `linux`, `windows`, `powershell`, `python`), failure taxonomy, and bounded self-healing receipts (`ADR-0008`). | Python stdlib only; uses `kernel-2027`. |
| **Durable Agent Fleet** | `fleet-2027/` | Multi-agent DAG state machine, retries/dead-letter queue, independent verifier, and hash-chained SQLite audit trail. | Python stdlib only; uses `kernel-2027`. |
| **Agent Substrate** | `agent-substrate/` | Kubernetes controller, structural kubeconfig read-only preflight gate, and HTTP gateway. | Python stdlib only. |
| **Live Agent & Command HUD** | `live-agent/`, `command-hud/` | Loopback HTTP execution wrapper (`live-agent`), operational telemetry HUD, 100-attack red-team suite, and 48-project read-only auditor (`command-hud`). | Python stdlib only; loopback-bound (`127.0.0.1`) by design. |
| **Connectors Hub & Workspace UI** | `connectors-hub/`, `workspace-ui/` | Token-authenticated loopback connector service (`connectors-hub`) and React/TypeScript/Vite bilingual UI (`workspace-ui`) with an owner-only local credential proxy. | Loopback-only (`127.0.0.1`); never expose Vite credential proxy publicly. |
| **Edge Signing & Channel Webhooks** | `worker/approval-worker/`, `supabase/` | Ed25519 passkey approval signer (`ADR-0006`) and Deno Edge Functions (`celia-telegram`, `ycloud-webhook`) + SQL migrations. | Zero-spend free-tier design; shadow/opt-in by default. |
| **Project Memory & Evidence System** | `docs/evidence/`, `scripts/verify_project_evidence.py` | Capability-level evidence registry (`registry.json`), freshness/code-drift validator, and cold-start agent onboarding contract. | Python stdlib only; **never executes commands from JSON**. |

---

## 3. Non-Negotiable Architectural & Security Invariants

Any change violating these invariants will break mechanical CI gates or core safety guarantees:

1. **Zero Default Spend (`MAX_SPEND_USD = 0.0`):**
   - `BudgetGuard` blocks `PAID` and `UNKNOWN_COST` providers unless explicitly opted in by an authorized human configuration.
   - Presence of an API key never reclassifies a paid/unknown provider as free (`NON_RECLASSIFIABLE_PROVIDERS`).
2. **Independent Verification (Writer != Verifier):**
   - Creating a file, returning HTTP `200`, rendering UI components, or passing a mock test never suffices alone to claim higher-tier proof.
   - Under **ADR-0009**, `ProofCarryingExecutor` enforces five distinct proof layers: `L1` Pre-Execution Policy & Capability Proof, `L2` Bounded Execution Trace Proof, `L3` Independent Post-Condition Verification (`verifier_id != actor_id`), `L4` Cryptographic Hash-Chained Ledger Proof (`SecurityEvidenceLedger`, integer-only payloads — floats are rejected by `assert_no_floats`), and `L5` Epistemic Causal Memory Admission (`CORRELATIONAL` -> `OBSERVATIONAL` -> `INTERVENTIONAL`).
3. **Orthogonal Evidence Classification:**
   - Never collapse implementation existence and runtime/production verification into one label. Every capability distinguishes:
     - `implementation_status` (`IMPLEMENTED` / `PARTIAL` / `SIMULATED_BACKEND` / `DECLARED_ONLY` / `ARCHIVED_MIRROR`),
     - `proof_level` (`NONE` / `STATIC` / `UNIT` / `INTEGRATION` / `RUNTIME` / `PRODUCTION`),
     - `last_test_result` (`PASSED` / `FAILED` / `SKIPPED` / `NOT_RUN`),
     - `test_environment` (including exact bind address: `127.0.0.1` loopback vs. `0.0.0.0` container bind vs. public HTTPS),
     - `freshness` (code-drift + proof-type policy) and `claim_status` (`PROVEN` / `DECLARED` / `SIMULATED` / `FAILED` / `STALE`).
4. **Single Reliability Kernel (`scripts/kernel_guard.py`):**
   - Outside `kernel-2027/`, defining functions/classes named `redact_secrets`, `redact`, `scrub_secrets`, `sha256_text`, `sha256_bytes`, `sha256_file`, `sha256_hex`, `canonical_json`, `backoff_delay`, `retry_with_backoff`, `compute_backoff`, `CircuitBreaker`, `BreakerPool`, `decide_approval`, `require_approval`, `approve_action`, `effect_key`, `idempotency_key`, `make_idempotency_key`, `audit_link`, `verify_chain`, `append_audit_row`, `validate_endpoint`, `check_endpoint`, `validate_provider_url`, `resolve_intent`, `understand_request`, or `classify_intent` is blocked by AST inspection.
5. **Stdlib-Only Boundary (`scripts/ci_guard.py imports`):**
   - Root `requirements.txt` contains comments only (zero packages). Third-party imports are forbidden across kernel, memory, runtime, fleet, substrate, HUD, and root scripts.
6. **Loopback Control-Plane Protection:**
   - `live-agent`, `command-hud`, and `workspace-ui`'s credential-injecting Vite dev server intentionally refuse public interface binds or untrusted `Host`/`Origin` headers. Never weaken those loopback guards. (`AI-2027 Agent Studio` in `python-2027` does not inject owner bearer credentials into browser bundles and supports explicit `--host` binding for local/sandbox previews, which still is **not** production authentication.)
7. **Frozen Archive & Historical Snapshot Integrity:**
   - Do not modify files inside `projects/*` (deviations `D-1..D-3` in `docs/DEVIATIONS.md` are explicitly audited exceptions).
   - Do not rewrite dated historical audit reports (`AUDIT.md`, `docs/GROUND-TRUTH-*`, `docs/ENGINEERING-INVENTORY-2027.md`, `docs/OPERATIONAL-EVIDENCE.md`, `docs/ROADMAP-2027.md`) to hide or retroactively alter past measurements.
8. **Workflow Supply-Chain Rules:**
   - Every GitHub Actions `uses:` step must be pinned to a full 40-hex commit SHA (`scripts/sbom.py --assert-pinned`).
   - Never mask command failures behind `| tee` (`scripts/workflow_pipe_guard.py --assert`).
   - Never hardcode secrets (`scripts/secret_scan.py --all`).
   - Never push directly to `main` or merge a PR without explicit owner approval.

---

## 4. Key Architectural Decisions Summary

Full index and collision policy live in [`docs/adr/README.md`](adr/README.md):

- **`ADR-0001` & `ADR-0002`:** Reproducible evidence before claims; zero third-party dependencies in kernel/stdlib layers.
- **`ADR-0003` & `ADR-0004`:** Autonomous 6-hour heartbeat (`ember.yml`) + historical regression health gate with bounded 3-stage escalation.
- **`ADR-0005`:** External browser automation (`BrowserSkill`) isolated behind a stdlib read-only/policy adapter.
- **`ADR-0006`:** Passkey Ed25519 content-bound cryptographic approvals (`worker/approval-worker`).
- **`ADR-0007a` & `ADR-0007b`:** Tool capability taxonomy (`0007-capability-taxonomy.md`) and sudo-gated `xrdp` operator access (`0007-rdp-operator-access.md`) — both filenames preserved permanently; **future ADRs start at `0010`**.
- **`ADR-0008`:** CELIA cross-OS multi-environment execution & self-healing (`celia_runtime`).
- **`ADR-0009`:** Proof-Carrying Autonomy (`L1–L5`) + Epistemic `CausalExperienceMemory` + 2026 PCA benchmark registry (`OSWorld 2.0`, `WindowsWorld`, `AMA-Bench`, `AgentDyn`).
- **`ADR-0010`–`ADR-0014`:** Fail-closed single-owner Studio HTTP boundary, offline SQLite/WAL restore drill fixtures, opt-in Google OIDC browser middleware (`Authlib`/`Starsessions`/`Starlette-CSRF`), isolated Studio container bundle (`deployment/studio/`), and proposed external persistence design.
