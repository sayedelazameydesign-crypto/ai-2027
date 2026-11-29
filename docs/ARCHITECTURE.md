# AI-2027 — Unified Platform Architecture (`ARCHITECTURE.md`)

> **Scope:** Canonical structural map of the live `ai-2027` platform, its layer boundaries, dependency direction, and deep links to subsystem specifications.
> **Rule:** Live platform components (root packages) and the frozen 48-project upstream mirror (`projects/*`) are strictly separated. Only `projects/agi-system/core` is imported by the legacy loopback `live-agent`/`command-hud` stack; active platform development lives in `python-2027/` backed by `kernel-2027/`.

---

## 1. Layered Topology & Dependency Direction

Dependencies flow strictly **downward**; lower layers never import higher layers:

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│ L5 · User, Channel & Operator Surfaces                                       │
│   • AI-2027 Agent Studio Web UI (python-2027/src/ai2027_protocol/static/)    │
│   • Workspace UI + Local Loopback Proxy (workspace-ui/, 127.0.0.1 only)      │
│   • Command HUD & Live Agent UI (command-hud/, live-agent/, 127.0.0.1 only)  │
│   • Edge & Bot Channels (supabase/functions/, worker/approval-worker/)       │
│   • Static Public Showcase & JS Demo (website/, GitHub Pages)                │
├──────────────────────────────────────────────────────────────────────────────┤
│ L4 · Protocol, Routing, Proof-Carrying Autonomy & Research (`python-2027/`)  │
│   • FreeFirstRouter + BudgetGuard (MAX_SPEND_USD = 0.0)                      │
│   • ProofCarryingExecutor (L1 Policy -> L2 Trace -> L3 Verifier ->           │
│     L4 SecurityEvidenceLedger -> L5 Causal Admission; ADR-0009)              │
│   • AgentRuntimeCore, AutonomousAgent, SessionStore, ProtocolAuditor (R1-10) │
│   • CeliaSecurityFirewall, ClaudeAcademyConnector + MCP Stdio Server         │
│   • Research Radar v2 (19 DOI-verified papers + isolated experiment runner)  │
├──────────────────────────────────────────────────────────────────────────────┤
│ L3 · Orchestration, Multi-Environment & Infrastructure Runtimes (Stdlib)     │
│   • celia_runtime/ (Browser, Linux, Windows, PowerShell, Python; ADR-0008)   │
│   • fleet-2027/ (Durable DAG coordinator, retries/DLQ, verifier)             │
│   • agent-substrate/ (K8s controller + structural kubeconfig preflight)      │
│   • connectors-hub/ (Loopback token-gated connector service; mock/opt-in)    │
│   • browser_skill_adapter/ (Policy-gated local BrowserSkill probe; ADR-0005) │
├──────────────────────────────────────────────────────────────────────────────┤
│ L2 · Verified & Causal Memory Stores                                         │
│   • CausalExperienceMemory (`python-2027`: CORRELATIONAL / OBSERVATIONAL /   │
│     INTERVENTIONAL + counter-evidence auto-demotion; ADR-0009)               │
│   • CeliaMemoryStore (`python-2027`: persistent SQLite lexical/Ollama RAG)   │
│   • EvidenceMemoryStore (`memory/`: stdlib sqlite3 + lexical IDF, VERIFIED   │
│     + independent SHA-256 admission gate)                                    │
├──────────────────────────────────────────────────────────────────────────────┤
│ L0/L1 · Deterministic Reliability & Policy Kernels (Zero Third-Party Deps)   │
│   • kernel-2027/ (10 shared primitives enforced repo-wide by kernel_guard)   │
│   • projects/agi-system/core/ (7-stage deterministic sandbox kernel)         │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Boundary Contracts Between Subsystems

### 2.1 `kernel-2027/` vs. Application Layers
- `kernel-2027` is the single implementation of secret redaction, SHA-256 hashing, canonical JSON serialization, hash-chained audit verification, circuit breakers, exponential backoff, approval gating, idempotency keys, SSRF/endpoint validation, and deterministic intent classification.
- `scripts/kernel_guard.py` scans the repository AST on every CI run and fails if any module outside `kernel-2027` re-declares those primitive names.

### 2.2 `python-2027/` Primary Protocol & Proof-Carrying Execution (`ADR-0009`)
- Every module in `python-2027` obeys the 10-rule Python 2027 Software Excellence Protocol (`ai2027-py27 audit python-2027` = `100.0%`, `mypy --strict`, `ruff`, `<= 650` LOC per file, `>= 90%` coverage).
- **Proof-Carrying Autonomy (`proof_contracts.py`, `proof_executor.py`):** Actions cannot attain `VERIFIED` status without assembling an immutable `ProofBundle` across five layers:
  1. **L1 (`PreExecutionProof`):** `CeliaSecurityFirewall` verdict (`ALLOWED`/`ISOLATED`) + `BudgetGuard` ceiling + `CapabilityTaxonomy` check.
  2. **L2 (`ExecutionTraceProof`):** Stepwise bounded resource/duration trace (`duration_ms`, step ceiling) with redacted inputs/outputs.
  3. **L3 (`PostConditionProof`):** Independent post-condition check enforcing `verifier_id != actor_id`.
  4. **L4 (`LedgerChainProof`):** Append-only SHA-256 entry in `SecurityEvidenceLedger` (strictly integer basis points, milliseconds, bytes, and cents — floating-point values are rejected).
  5. **L5 (`CausalExperienceMemory`):** Epistemic admission into `CORRELATIONAL`, `OBSERVATIONAL` (requires `L1+L2+L3+L4`), or `INTERVENTIONAL` (requires controlled intervention + counterfactual check), with automatic demotion on counter-evidence.
- **Scientific Intelligence (`research/` + `research_experiment.py`):** `research/verified_candidates.json` holds `19` primary-source DOI-verified papers (`12 core_12` + `3 next_wave` + `4 pca_2026`). `research_experiment.py` runs candidate code in an isolated child process supervised via a private pipe so per-run RSS (`RUSAGE_CHILDREN`), CPU, timeout, and filesystem limits remain uncontaminated by the parent Python process.

### 2.3 Control-Plane Network & Credential Isolation
- **Loopback-only credential surfaces:** `workspace-ui` (Vite dev middleware reading `.ember-up/api-credentials.json`), `live-agent`, `command-hud`, and `connectors-hub` bind strictly to `127.0.0.1` and reject external `Host`/`Origin` headers. Browser bundles never receive bearer tokens.
- **Agent Studio preview surface:** `ai2027-py27 studio` (`python-2027/src/ai2027_protocol/server.py` + `studio.py`) uses 100% relative browser paths (`/v1/studio/*`, `/v1/research/*`, `/v1/security/*`) and never injects host credentials into client HTML/JS. Binding `--host 0.0.0.0` inside a sandboxed container provides a local/preview runtime (`RUNTIME` proof), **not** multi-user internet authentication.

### 2.4 Frozen Archive (`projects/*`) Boundary
- `projects/*` holds 48 archived upstream repositories cataloged in `catalog.json` and audited read-only by `command-hud/audit.py`.
- Only `projects/agi-system` is executed and `PROVEN` inside `ai-2027` (`D-1` and `D-3` in `docs/DEVIATIONS.md` document its two hardened kernel patches). The remaining 47 folders are read-only upstream snapshots (`40 DECLARED`, `6 SIMULATED`, `1 FAILED`) and must never be coupled into active runtime paths.

---

## 3. Detailed Subsystem Specifications (Non-Duplicative Index)

Consult these focused documents for deep implementation details:

- **Agent Coding & Runtime Standards:** [`AGENTS.md`](../AGENTS.md) · [`docs/agent/ENGINEERING-STANDARDS.md`](agent/ENGINEERING-STANDARDS.md) · [`docs/agent/COGNITIVE-ARCHITECTURE.md`](agent/COGNITIVE-ARCHITECTURE.md)
- **Proof-Carrying Autonomy & Causal Memory:** [`docs/adr/0009-proof-carrying-autonomy.md`](adr/0009-proof-carrying-autonomy.md)
- **CELIA Multi-Environment Runtime & Bot:** [`docs/adr/0008-celia-multi-environment-runtime.md`](adr/0008-celia-multi-environment-runtime.md) · [`docs/CELIA.md`](CELIA.md) · [`docs/CHANNEL-ASSISTANT.md`](CHANNEL-ASSISTANT.md)
- **Capability Taxonomy & Python Runtime Core:** [`docs/adr/0007-capability-taxonomy.md`](adr/0007-capability-taxonomy.md) · [`docs/PYTHON-RUNTIME-CORE.md`](PYTHON-RUNTIME-CORE.md)
- **Security, Secrets & Passkey Approvals:** [`SECURITY.md`](../SECURITY.md) · [`docs/SECRETS.md`](SECRETS.md) · [`docs/CELIA-AI-SECURITY-JAILBREAK.md`](CELIA-AI-SECURITY-JAILBREAK.md) · [`docs/adr/0006-passkey-approval-signing.md`](adr/0006-passkey-approval-signing.md)
- **Research Radar & Scientific Intelligence:** [`docs/RESEARCH-RADAR-2027.md`](RESEARCH-RADAR-2027.md) · [`docs/agent/SCIENTIFIC-INTELLIGENCE.md`](agent/SCIENTIFIC-INTELLIGENCE.md)
- **Operations, Governance & Evidence Registry:** [`RUNBOOK.md`](../RUNBOOK.md) · [`docs/GOVERNANCE.md`](GOVERNANCE.md) · [`docs/evidence/README.md`](evidence/README.md)
