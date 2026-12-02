# AI-2027 — Live Project Status (`PROJECT_STATUS.md`)

> **Canonical machine-readable source:** [`docs/evidence/registry.json`](evidence/registry.json) (validated by `python3 scripts/verify_project_evidence.py --strict`).
> **Last Verified Date (UTC):** `2026-11-29`
> **Verified `main` Baseline Commit:** `661b656b8630b299c6fc915d24ffceda2c79da70` (`Merge pull request #215`, 593 commits on `main`)
> **Pull Requests on `main` at Baseline:** **`185` merged** (latest: `#215`, `#214`, `#213`, `#207`, `#204`) · **`5` closed unmerged** (`#189` duplicate of `#188`; `#195` superseded by `#204`). Always run `gh pr list --state open` for live open PRs introduced after this baseline.

---

## 1. Capability Status Summary (Capability-Level, Not Monolithic)

Every entry in [`docs/evidence/registry.json`](evidence/registry.json) separates `implementation_status`, `proof_level`, `last_test_result`, `test_environment`, and `freshness`. Summary at baseline `661b656b8630b299c6fc915d24ffceda2c79da70`:

| Capability ID | Capability | Impl. Status | Proof Level | Last Result | Environment / Bind Scope | Claim Status |
| --- | --- | --- | --- | --- | --- | --- |
| `CAP-KERNEL-001` | `kernel-2027` 10 Shared Primitives + `kernel_guard` | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (`152` tests) | Sandbox + GitHub Actions Ubuntu (`46279200862`) | **`PROVEN`** |
| `CAP-KERNEL-002` | `projects/agi-system/core` Deterministic Kernel | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`104` tests + HUD probe) | Local Python + Actions Ubuntu (`46279200862`) | **`PROVEN`** |
| `CAP-PY27-ROUTER-001` | `FreeFirstRouter` & `BudgetGuard` (`MAX_SPEND=0`) | `IMPLEMENTED` | `INTEGRATION` | `PASSED` on `85b19ec` (`1,411` suite, local; re-anchored after #225 Gemini migration) | Python 3.10–3.14 CI (`46611075522`) | **`PROVEN`** |
| `CAP-PY27-AUDITOR-001` | `ProtocolAuditor` (10 Rules, `<= 650` LOC gate) | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`100.0%`, `10/10` across 202 files) | CLI + CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-STUDIO-API-001` | `AI-2027 Agent Studio` FastAPI + Bilingual Web UI | `IMPLEMENTED` | `RUNTIME` | `PASSED` on `e01e0d2` (`10` live routes + `401` owner-boundary check across `/v1/studio/{status,proofs,causal-memory}`; `1,417` suite) | Container bind + Python 2027 CI (`46744769297`, zero drift) — **not** public internet prod | **`PROVEN`** |
| `CAP-PY27-PCA-001` | Proof-Carrying Autonomy `L1–L5` (`ADR-0009`) | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (`test_proof_autonomy.py` + `AgentRuntimeCore`) | Sandbox + Python 3.10–3.14 CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-CAUSAL-MEM-001` | Epistemic `CausalExperienceMemory` (`ADR-0009`) | `IMPLEMENTED` | `UNIT` | `PASSED` (`test_causal_memory.py`, 99% module cov.) | Sandbox + Python 3.10–3.14 CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-RADAR-001` | `Research Radar v2` (19 DOI-verified papers + audit chain) | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`19` synced, `93` hash-chained events, HTTP `200`) | Container `0.0.0.0:8080` + CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-EXP-RUNNER-001` | Isolated Experiment Runner (`research_experiment.py`) | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (isolated child RSS/CPU/FS supervisor) | Python 3.10–3.14 CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-SECURITY-001` | `CeliaSecurityFirewall` & Integer `SecurityEvidenceLedger` | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`POST /v1/security/run-suite` = `200`, `0` breaches) | Container `0.0.0.0:8080` + CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-RAG-LEXICAL-001` | `CeliaMemoryStore` SQLite Lexical RAG | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`80` docs / `1,464` chunks indexed) | Local SQLite + CI (`46279200855`) | **`PROVEN`** |
| `CAP-PY27-OLLAMA-LIVE-001` | Live Local `Ollama` Neural Inference & Embeddings | `IMPLEMENTED` | `RUNTIME` | `PASSED` on `0ba27c8` (`12` checks: `4` unit + `8` live `Ollama` `v0.40.19` `qwen3.5:0.8b` + `embeddinggemma` + strict SQLite neural RAG) | Loopback `127.0.0.1:11434` in Actions (`46849753876`, `$0`) | **`PROVEN`** |
| `CAP-PY27-ACADEMY-001` | `ClaudeAcademyConnector` & MCP Stdio Server | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (hermetic transport + stdio framing tests) | Actions Ubuntu (`46279200855`, `46279200862`) | **`PROVEN`** |
| `CAP-MEM-L1-001` | Evidence-Gated Stdlib L1 Memory (`memory/`) | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`19` tests; `recall@3 = 0.688`, `0/7` FP) | Sandbox + Actions Ubuntu (`46279200862`) | **`PROVEN`** |
| `CAP-FLEET-001` | `fleet-2027` Durable Multi-Agent Coordinator | `IMPLEMENTED` | `INTEGRATION` | `PASSED` on `d6f562e` (`299` tests, local; re-anchored in #223 after #222 wavefront) | Actions Ubuntu (`46556611646`, zero code drift to `d6f562e`) | **`PROVEN`** |
| `CAP-CELIA-RT-001` | `celia_runtime` Cross-OS Runtime & Self-Healing (`ADR-0008`) | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`26` local tests + Linux & Windows live workflows) | Sandbox + Actions Ubuntu & Windows (`46270815426`, zero drift) | **`PROVEN`** |
| `CAP-SUBSTRATE-UNIT-001` | `agent-substrate` Controller & Structural Kubeconfig Gate | `IMPLEMENTED` | `UNIT` | `PASSED` (`48` tests) | Sandbox + Actions Ubuntu (`46279200862`) | **`PROVEN`** |
| `CAP-SUBSTRATE-K8S-LIVE-001` | `agent-substrate` Live Kubernetes Cluster Execution | `IMPLEMENTED` | `RUNTIME` | `PASSED` on `0ba27c8` (`12` checks: `4` unit + `8` live `kind` `v0.27.0` / K8s `v1.32.2` CRD + RBAC + PVC + `active -> suspend -> wake`) | Ephemeral loopback `kind` cluster in Actions (`46849753996`, `$0`) | **`PROVEN`** |
| `CAP-CONN-GATE-001` | `connectors-hub` Loopback Auth, Schema & Approval Gate | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (Python 3.11 & 3.12 CI jobs) | Loopback `127.0.0.1` in Actions (`46279200862`) | **`PROVEN`** |
| `CAP-CONN-PROVIDERS-001` | `connectors-hub` External SaaS Provider Adapters | `SIMULATED_BACKEND` | `UNIT` | `PASSED` (mock HTTP providers only) | Hermetic mocks (`46279200862`); no live SaaS OAuth reads | **`SIMULATED`** |
| `CAP-HUD-LIVE-001` | `live-agent` + `command-hud` + 100-Attack Red-Team | `IMPLEMENTED` | `RUNTIME` | `PASSED` (`19` HUD tests + `17/17` HTTP smoke + `100` attacks / `0` breaches) | Loopback `127.0.0.1` in Actions (`46279200862`) | **`PROVEN`** |
| `CAP-UI-GATEWAY-001` | `workspace-ui` Local Loopback Credential Proxy & Backend Binding | `IMPLEMENTED` | `INTEGRATION` | `PASSED` locally (`29` Node + `8` loopback HTTP tests incl. `#244` backend-binding & Netlify Edge proxy; last `main` anchor `89ce267`) | Loopback `127.0.0.1` + Actions (`46672746276`; `workspace-ui/` updated — re-anchor post-merge) | **`STALE`** |
| `CAP-EDGE-SIGNER-001` | `worker/approval-worker` Ed25519 Signing Core (`ADR-0006`) | `IMPLEMENTED` | `UNIT` | `PASSED` (`3` Node tests + Python interop) | Node 20 + Python (`46279200862`); live CF Worker not probed | **`PROVEN`** |
| `CAP-SUPABASE-EDGE-001` | `supabase/functions` (`celia-telegram` `v5`, `ycloud-webhook` `v8`) | `IMPLEMENTED` | `PRODUCTION` | `PASSED` on `e4b2859` (`46715948159`: OIDC Vault sync `7` secrets + HTTP `200` on `/setup`, `/healthz`, `/status` [`288/288` 24h, `994` chain rows] + `73` Deno/PGlite tests in `46707435227`) | Public internet Supabase Edge (`ziaedqqhvsmcwcmlbcpi.supabase.co/functions/v1`) + Actions (`46715948159`) | **`PROVEN`** |
| `CAP-BOT-CORE-001` | Telegram Approval Bot & Governed Executor Core | `IMPLEMENTED` | `UNIT` | `PASSED` on `fd68176` (`185` suite incl. `#205` reconciliation & `#206` `memory_apply`) | Hermetic stdlib CI (`46697884534`) | **`PROVEN`** |
| `CAP-BOT-SCHEDULED-001` | Scheduled `approval-bot.yml` 5-Min Live Cycle | `IMPLEMENTED` | `RUNTIME` | **`FAILED`** (`Run (fail-closed preflight; secrets stay in env only)`) | GitHub Actions `celia-runtime` env (`46254589644`) | **`FAILED`** |
| `CAP-PAGES-BUILD-001` | `website/` Static Build & GitHub Pages Artifact | `IMPLEMENTED` | `INTEGRATION` | `PASSED` (`1` Node contract suite + `pages.yml` deploy `46274107869`, API `status: "built"`) | Actions Ubuntu (`46274107869`, zero `website/` drift to `661b656`) | **`PROVEN`** |
| `CAP-PAGES-PUBLIC-HTTP-001` | Public HTTPS Delivery of `github.io/ai-2027/` | `IMPLEMENTED` | `PRODUCTION` | `PASSED` on `19ce9b26` (`46563767290`: HTTP `200` on `/` & `/demo.html`, `ok=8`, `regression=0`, zero `website/` drift) | Public internet via `live-egress-audit.yml` (`46563767290`) | **`PROVEN`** |
| `CAP-ARCHIVE-48-001` | `projects/*` 48-Repository Upstream Archive | `ARCHIVED_MIRROR` | `STATIC` | `PASSED` (`command-hud/audit.py`: `1 PROVEN`, `40 DECLARED`, `6 SIMULATED`, `1 FAILED`, `4,034` files) | Read-only local filesystem inspection | **`DECLARED`** |

---

## 2. Latest Verified GitHub Actions Runs on `main`

| Workflow | Run ID | Run `headSha` | Conclusion | Timestamp (UTC) | Run URL |
| --- | --- | --- | --- | --- | --- |
| `Agent Substrate kind live Kubernetes E2E ($0)` | `46849753996` | `0ba27c83533dcbf45e356adc61529ca4ec70db83` | `success` | `2026-12-02T09:18:59Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46849753996> |
| `Ollama live local inference & neural RAG E2E ($0)` | `46849753876` | `0ba27c83533dcbf45e356adc61529ca4ec70db83` | `success` | `2026-12-02T09:18:59Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46849753876> |
| `Project Memory & Evidence Verification` | `46849753883` | `0ba27c83533dcbf45e356adc61529ca4ec70db83` | `success` | `2026-12-02T09:18:59Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46849753883> |
| `CodeQL` | `46849753938` | `0ba27c83533dcbf45e356adc61529ca4ec70db83` | `success` | `2026-12-02T09:18:59Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46849753938> |
| `Sync webhook secrets to Supabase Vault` | `46715948159` | `e4b2859ce97b0484b6c74c5221afd9ce5f8dccef` | `success` | `2026-12-01T18:32:28Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46715948159> |
| `Evidence-First CI` | `46744769251` | `e01e0d2457c1a74e1ad7d7b95792a5b153c59ba5` | `success` | `2026-12-01T21:04:23Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46744769251> |
| `Python 2027 Protocol CI` | `46744769297` | `e01e0d2457c1a74e1ad7d7b95792a5b153c59ba5` | `success` | `2026-12-01T21:04:23Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46744769297> |
| `Deploy static site to GitHub Pages` | `46274107869` | `909be52805b4bb802cc976ae7e69104a8a18696c` | `success` | `2026-11-29T14:40:18Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46274107869> |
| `Fleet 2027 · durable agents` | `46274107930` | `909be52805b4bb802cc976ae7e69104a8a18696c` | `success` | `2026-11-29T14:40:18Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46274107930> |
| `CELIA Multi-Environment Runtime` | `46270815426` | `2b3f6ca5828595840666240caeddf2d9a24307fb` | `success` | `2026-11-29T14:04:34Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46270815426> |
| `Linux + sudo tooling tests` | `46270815261` | `2b3f6ca5828595840666240caeddf2d9a24307fb` | `success` | `2026-11-29T14:04:34Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46270815261> |
| `Watchdog · 24x7` | `46704894501` | `3150adaad2abdae3726428be9aec5230188d29ac` | `success` | `2026-12-01T17:36:14Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46704894501> |
| **`Approval bot · Telegram (free tier)`** | `46254589644` | `c66ec509736f98d3dc4ad3f90413f24cade976d7` | **`failure`** | `2026-11-29T10:54:27Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46254589644> |
| `Windows environment check` | `46248603714` | `f9aa2f7a6265cc10aedcb9010a343b9f98fdd05c` | `success` | `2026-11-29T09:40:58Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46248603714> |
| `Live egress audit` | `46563767290` | `19ce9b269021429190830a8ae20bf4f70d3b8143` | `success` | `2026-12-01T02:47:51Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46563767290> |
| `Ember beat` | `46711107344` | `e4b2859ce97b0484b6c74c5221afd9ce5f8dccef` | `success` | `2026-12-01T18:07:41Z` | <https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46711107344> |

---

## 3. Runtime vs. Production Distinctions & Open Operational Issues

1. **Container/Local Runtime != Public Production Deployment:**
   - `AI-2027 Agent Studio` (`ai2027-py27 studio --host 0.0.0.0 --port 8080`) was booted and verified over HTTP (`200 OK` across `/`, `/health`, `/v1/studio/status`, `/v1/research/papers`, `/v1/security/run-suite`, `/docs`) inside the development container (`0.0.0.0:8080`). That proves `RUNTIME` execution, **not** internet-facing authenticated production deployment.
   - `live-agent`, `command-hud`, `connectors-hub`, and `workspace-ui` bind strictly to loopback (`127.0.0.1`) by design.
2. **GitHub Pages & Supabase Edge Public Production Verification (`PROVEN`):**
   - `pages.yml` run `46274107869` succeeded on `909be52805b4bb802cc976ae7e69104a8a18696c` (`gh api repos/.../pages` reports `status: "built"`), proving `CAP-PAGES-BUILD-001` (`INTEGRATION`).
   - Scheduled `live-egress-audit.yml` run `46563767290` (`2026-12-01T02:48:02Z` on `19ce9b269021429190830a8ae20bf4f70d3b8143`, zero drift on `website/`) verified live public HTTPS `200` delivery on both `/` (`309.8 ms`) and `/demo.html` (`308.5 ms`) (`ok=8`, `regression=0`), proving `CAP-PAGES-PUBLIC-HTTP-001` (`PRODUCTION`, `7`-day freshness ceiling).
   - `supabase-secret-sync.yml` run `46715948159` (`2026-12-01T18:32:28Z` on `e4b2859ce97b0484b6c74c5221afd9ce5f8dccef`, zero drift on `supabase/`) verified live GitHub OIDC Vault sync (`7` Vault secrets) and live HTTP `200` on `/celia-telegram/healthz` (`token_source: "vault"`, `providers: 4`, `webhook_actual: "celia"`, `chat: "shadow"`), alongside live `/celia-telegram/setup` (`200`) and `/ycloud-webhook/status` (`200`, `288/288` 24h `pg_cron` passes, `994` hash-chain rows verified), proving `CAP-SUPABASE-EDGE-001` (`PRODUCTION`, `7`-day freshness ceiling).
3. **Scheduled `approval-bot.yml` Preflight Failure (`CAP-BOT-SCHEDULED-001`):**
   - Scheduled cron run `46254589644` (and `46641231631`) failed at step `"Run (fail-closed preflight; secrets stay in env only)"` in the `celia-runtime` GitHub Environment (`missing configuration: PA_MEMORY_SHEET_ID · GOOGLE_SERVICE_ACCOUNT_JSON`). Core bot logic, `#205` decision-audit reconciliation, `#206` `memory_apply`, and redaction/signature gates remain `PROVEN` at `UNIT` level (`CAP-BOT-CORE-001`, run `46697884534`); configuring the approval sheet secrets in `celia-runtime` is required for scheduled live Telegram cycles.
4. **Owner-Only GitHub & Cloud Governance Items (Tracked in `docs/GOVERNANCE.md`):**
   - Updating the `Protect main` ruleset's historical notes, restricting `celia-runtime` deployment branch policy to `main`, deleting the 5 duplicate repository-level secrets flagged by `celia-env-boundary.yml` (`46715955251`), and adding `PA_MEMORY_SHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`, and `PA_APPROVAL_ALLOWED_SENDERS` require repository owner UI permissions (`403` for automation tokens).
   - Active Supabase project `ai-2027-24x7` (`ziaedqqhvsmcwcmlbcpi`, PostgreSQL `17.12`) has all 7 migrations, `7` synced Vault secrets, `celia-telegram` `v5` (`CELIA_WEBHOOK=on`, `shadow`), and `ycloud-webhook` `v8` (`ACTIVE`, `288/288` 24h passes); four older historical Supabase projects remain `INACTIVE` (paused by cost policy), and Vercel secondary mirror authorization remains unconfigured.

---

## 4. Historical Snapshot Documents (Preserved, Not Current `HEAD`)

In accordance with repository governance, historical audit and inventory documents are **preserved unmodified** as dated records. Agents must **not** treat their numbers as current `HEAD` metrics:

| Historical Document | Snapshot Date / Commit | Why Its Numbers Differ from Current `HEAD` (`661b656`) |
| --- | --- | --- |
| [`AUDIT.md`](../AUDIT.md) | `2026-11-17` (`091de66`) | Post-merge archive identity audit (`3,967` files before `D-1..D-3` and subsequent archive tooling). |
| [`docs/GROUND-TRUTH-2026-11-17.md`](GROUND-TRUTH-2026-11-17.md) & [`2026-11-18.md`](GROUND-TRUTH-2026-11-18.md) | `2026-11-17` / `2026-11-18` | Early Phase-1 baseline (`295` tests at the time). |
| [`docs/ROADMAP-2027.md`](ROADMAP-2027.md) | `2026-11-17` | Initial Ember/Agent-Card roadmap (`86` kernel / `17` memory tests then; superseded for active planning by [`docs/ROADMAP.md`](ROADMAP.md)). |
| [`docs/ENGINEERING-INVENTORY-2027.md`](ENGINEERING-INVENTORY-2027.md) & [`docs/OVERVIEW-2027.md`](OVERVIEW-2027.md) | `2026-11-22` (`7a81083`) | Recorded `832` `python-2027` tests, `18` workflows, and `5` ADRs before PRs `#185`–`#215` expanded `python-2027` to `1,239` tests, `30+` workflows, and `10` ADR files. |
| [`docs/OPERATIONAL-EVIDENCE.md`](OPERATIONAL-EVIDENCE.md) | `2026-11-24` (`f0fa3c88`, branch `arena/0c4ea391`) | Ran on a bare Python host without `python-2027` virtualenv installed, recording `python2027_suite` as `BLOCKED`. |
