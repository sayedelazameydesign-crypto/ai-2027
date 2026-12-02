# AI-2027 — Active Engineering Roadmap (`ROADMAP.md`)

> **Baseline:** `main @ 661b656b8630b299c6fc915d24ffceda2c79da70` (`2026-11-29`).
> **Historical note:** [`docs/ROADMAP-2027.md`](ROADMAP-2027.md) is preserved intact as the `2026-11-17` Ember/Agent-Card milestone plan. This file tracks current completion status, active operational gaps, and prioritized next milestones backed by [`docs/evidence/registry.json`](evidence/registry.json).

---

## 1. Completed & Proven Tracks (`PROVEN` at Unit / Integration / Runtime)

| Track | Key Deliverables | Proof Level Achieved | Reference PRs / ADRs |
| --- | --- | --- | --- |
| **M1 · Deterministic & Shared Kernels** | `projects/agi-system/core` (`104` tests), `kernel-2027` 10 primitives (`152` tests), repo-wide `kernel_guard.py` & `ci_guard.py imports` | `UNIT` + `RUNTIME` | `ADR-0001`, `ADR-0002` |
| **M2 · Autonomous Heartbeat & Health Gate** | 6-hour `ember.yml`, `health_gate.py` 3-stage escalation, `live-agent` + `command-hud` (`100` red-team attacks / `0` breaches), `memory/` L1 store (`recall@3 = 0.688`) | `RUNTIME` (Loopback + CI) | `ADR-0003`, `ADR-0004` |
| **M3 · Python 2027 Protocol & Unified Agent Studio** | `FreeFirstRouter`, `BudgetGuard` (`MAX_SPEND=0`), FastAPI + bilingual Studio UI, `ProtocolAuditor` (`100.0%`), `CeliaMemoryStore` lexical RAG, `ClaudeAcademyConnector` + MCP stdio | `INTEGRATION` + `RUNTIME` (`1,239` tests, `92.18%` cov.) | `PR #207`, `ADR-0007a` |
| **M4 · Cross-OS & Infrastructure Runtimes** | `celia_runtime` (`browser`, `linux`, `windows`, `powershell`, `python` + self-healing), `fleet-2027` (`285` tests), `agent-substrate` K8s controller + kubeconfig preflight (`48` tests), Linux `sudo`/`xrdp` & Windows bootstrapper | `UNIT` + Cross-OS `RUNTIME` (`ubuntu-latest` + `windows-latest`) | `PR #154`, `#208`–`#214`, `ADR-0007b`, `ADR-0008` |
| **M5 · Scientific Intelligence & Proof-Carrying Autonomy** | `Research Radar v2` (`19` DOI-verified papers + hash-chained store), isolated child-supervisor `research_experiment.py`, `ProofCarryingExecutor` (`L1–L5`), and Epistemic `CausalExperienceMemory` | `UNIT` + `INTEGRATION` + `RUNTIME` | `PR #185`, `#213`, `#214`, `#215`, `ADR-0009` |
| **M6 · Persistent Project Memory & Evidence System** | Upgraded `AGENTS.md` + Copilot instructions, `PROJECT_MEMORY.md`, `PROJECT_STATUS.md`, `ARCHITECTURE.md`, `docs/adr/README.md`, capability-level `docs/evidence/registry.json`, `verify_project_evidence.py`, and `evidence-verification.yml` | `UNIT` + `INTEGRATION` | `ADR-0001`, `ADR-0009` |
| **M7 · Live Supabase Edge, OIDC Vault Sync & Public Pages Production (`24 PROVEN`)** | `celia-telegram` `v5` (`CELIA_WEBHOOK=on`, `shadow`, `4` providers) & `ycloud-webhook` `v8` (`288/288` 24h `pg_cron` passes, `994` hash-chain rows), GitHub OIDC Vault sync (`46715948159`, `7` secrets), `#205` audit reconciliation, `#206` `celia_memory_apply`, and live `github.io/ai-2027/` egress verification (`46563767290`) | `UNIT` + `PRODUCTION` (`LIVE_STATE_COUPLED`, `7`-day ceiling) | `PR #235`, `#236`, `#237`, `#238` |
| **M8 · Ephemeral `kind` Kubernetes & Live Local `Ollama` Neural RAG (`26 PROVEN`)** | Ephemeral loopback `kind` `v0.27.0` / K8s `v1.32.2` E2E (`46849753996`: CRD + RBAC + PVC + `active -> suspend -> wake`) and pinned `Ollama` `v0.40.19` loopback daemon E2E (`46849753876`: `qwen3.5:0.8b` + `embeddinggemma`, `READY_4GB`, tool-calling `Policy Gate`, strict SQLite neural RAG) | `RUNTIME` (`RUNTIME_COUPLED`, `$0` spend) | `PR #242` |

---

## 2. Implemented Code with Declared, Simulated, Failed, or Stale Runtime Scope

These items have real code in `main` (`661b656`) but **must not** be reported as live production-proven until their specific external/runtime gaps are closed:

| Item | Current Status | Exact Gap |
| --- | --- | --- |
| **Scheduled Telegram Approval Cycle (`CAP-BOT-SCHEDULED-001`)** | **`FAILED`** (`RUNTIME` cron `46254589644`) | Hermetic unit tests pass (`CAP-BOT-CORE-001`) and Supabase Edge `celia-telegram` `v5` is `PROVEN` (`CAP-SUPABASE-EDGE-001`, `shadow` mode), but scheduled `.github/workflows/approval-bot.yml` failed step `"Run (fail-closed preflight; secrets stay in env only)"` in `celia-runtime` (`PA_MEMORY_SHEET_ID` · `GOOGLE_SERVICE_ACCOUNT_JSON` unset), and instant replies stay gated behind `CELIA_CHAT=instant`. |
| **Connectors Hub External Providers (`CAP-CONN-PROVIDERS-001`)** | **`SIMULATED`** (`UNIT`) | Local auth/approval gate is `PROVEN` (`CAP-CONN-GATE-001`), but external SaaS adapters run against mock transports only (`$0` / zero live OAuth tokens in CI). |
| **48-Project Historical Archive (`CAP-ARCHIVE-48-001`)** | **`DECLARED`** (`STATIC`) | Intentionally preserved read-only mirror (`1 PROVEN`, `40 DECLARED`, `6 SIMULATED`, `1 FAILED` across `4,034` files); not 48 live deployed services. |

---

## 3. Prioritized Next Work (Zero-Cost Respecting)

### Priority 1 — Close Scheduled Workflow & Governance Friction (`$0`)
1. **Diagnose & repair `celia-runtime` environment preflight for `approval-bot.yml`** (owner GitHub Environment secrets/variables check so scheduled run moves from `FAILED` to `PASSED`, or disable the 5-minute cron when unconfigured so CI signals stay noise-free).
2. **Owner UI fix for `Protect main` ruleset (`docs/GOVERNANCE.md`):** Replace the placeholder status-check context `docs/GOVERNANCE.md` in **Settings -> Rules -> Rulesets -> Protect main** with the real CI job names (including `Verify Project Memory & Evidence Registry`) so PRs merge cleanly without `--admin` bypass.

### Priority 2 — Wire Proof-Carrying Autonomy (`L1–L5`) Deeper into Runtime Surfaces (`$0`)
1. **Expose `ProofBundle` & `CausalExperienceMemory` inspection endpoints in `AI-2027 Agent Studio`** (`/v1/studio/proofs`, `/v1/studio/causal-memory`) and surface L1–L5 badges + epistemic status (`CORRELATIONAL` / `OBSERVATIONAL` / `INTERVENTIONAL`) in `static/studio.html`.
2. **Add long-horizon constraint-tracking regression suites** modeled on `OSWorld 2.0`, `WindowsWorld`, `AMA-Bench`, and `AgentDyn` inside `python-2027/tests/` to benchmark multi-step constraint retention and indirect prompt-injection resilience under `ProofCarryingExecutor`.

### Priority 3 — Optional Opt-In Live Verification Gates (Owner-Controlled, `$0` Free Tiers Only)
1. **Scheduled `live-egress-audit.yml` linkage to `docs/evidence/`:** Record verified HTTP `200` + content hash probes for `https://sayedelazameydesign-crypto.github.io/ai-2027/` so `CAP-PAGES-PUBLIC-HTTP-001` refreshes automatically without manual edits.
2. **Opt-in local `Ollama` & `kind`/`k3d` ephemeral CI checks:** Prove `CAP-PY27-OLLAMA-LIVE-001` and `CAP-SUBSTRATE-K8S-LIVE-001` at `INTEGRATION`/`RUNTIME` level using `$0` ephemeral runners when needed, without making slow jobs mandatory on unrelated PRs.

### Explicitly Out of Scope (Unless Owner Reverses Policy)
- Paid LLM APIs, paid cloud hosting, or unapproved recurring infrastructure spend (`MAX_SPEND_USD = 0.0`).
- Converting the 47 non-proven archived snapshots under `projects/*` into active services inside this monorepo.
- Media/pre-press empty upstream placeholders (`celia_tv-pro`, `ELAZAMEY`, `aborofyda`) documented as unbuilt in `docs/ENGINEERING-INVENTORY-2027.md`.
