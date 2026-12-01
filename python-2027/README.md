<div dir="rtl">

# ⚡ بروتوكول الإبهار البرمجي بايثون 2027 — `python-2027`

> **الافتراض:** الإبهار = جودة تتجاوز المتوقع ضمن قيد **$0** حقيقي وقابل للإثبات التنفيذي (`BudgetGuard: MAX_SPEND=0`)، مع بقاء النواة `projects/agi-system` صفر-اعتماديات وفق `ADR-0002` وتوثيق صريح للقيود دون ادعاء نجاح نشر حي لم يُختبر.

</div>

**One-command Agent Studio (Manus + Claude Workspace UI, L0/L1/L4/L5 + BudgetGuard + 48-Project Registry):**

```bash
./scripts/studio_up.sh          # boots http://127.0.0.1:8080/studio (use --check for HTTP smoke)
```

**HTTP access boundary (2026-11-30):** `serve`, `studio` and the launcher now
bind to loopback by default. Non-loopback CLI binds require a server-only
`AI2027_API_TOKEN` (32–512 visible ASCII characters); set `AI2027_REQUIRE_AUTH=1`
for direct ASGI deployments. When configured, the token protects all routes
except public `/health`, even with `AI2027_READ_ONLY=1`. API clients must send an
`Authorization: Bearer` header over HTTPS. The bundled HTML has no bearer login
flow and returns 401 without that header. Do not embed the owner token in a web
bundle. This is single-owner API protection, **not a completed public product**:
[readiness review](../docs/MVP-PRODUCTION-READINESS-2026-11-30.md),
[security decision](../docs/adr/0010-studio-http-owner-boundary.md).

**Pre-prod restore experiment (local synthetic fixtures only):**

```bash
AI2027_PREPROD_STORAGE=1 python-2027/.venv/bin/python -m ai2027_protocol.preprod_drill
```

Run from the repository root. The drill deletes only its generated temporary
source, restores a separate copy and reloads its session in a fresh process.
No cloud SDK or credentials are used; S3/R2/B2 stays hard-blocked.
[First report and limits](../docs/PREPROD-RESTORE-FIRST-REPORT-2026-11-30.md).

**One-command verification (locked dependencies via `uv==0.13.9`, $0, zero API keys required):**

```bash
bash python-2027/scripts/one_command_demo.sh --verify-all
```

Or inside `python-2027/`:

```bash
uv sync --locked --group dev
.venv/bin/ai2027-py27 demo
.venv/bin/ai2027-py27 agent "audit python-2027" --resume sess_xxxxxxxx  # continue after a crash
.venv/bin/ai2027-py27 models          # live defaults + retired IDs (no network)
.venv/bin/ai2027-py27 providers       # tier + $0 guard per provider
.venv/bin/ai2027-py27 registry
.venv/bin/ai2027-py27 agent "Audit python-2027 and generate a verified HTML + SVG architecture report"
```

---

## MCP — B1 minimum (stdio only)

`ai2027-py27 --root <workspace> mcp` starts a newline-delimited stdio MCP server. It has no added runtime dependency and exposes one read-only tool: `ai2027.inspect_file`.

```bash
# Generate a fresh 32-byte key; configure the same value in the MCP client’s secret store.
export AI2027_MCP_SIGNING_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
.venv/bin/ai2027-py27 --root /path/to/workspace mcp
```

The server supports MCP initialization, `tools/list`, `tools/call`, progress notifications, and cancellation. Tool output is MCP text content containing `{tool, request_id, request_path_sha256, issued_at, nonce, result, result_sha256, signature}`. The HMAC covers the request ID, SHA-256 of the original path argument (when present), Unix issue time, per-result random nonce, full result, and result digest, using compact UTF-8 JSON with recursively sorted object keys. `verify_signed_mcp_result` checks a five-minute freshness window by default; clients should also bind verification to their expected tool/request ID/path and retain a per-session nonce set to reject duplicates. This is a project extension, not a standard MCP signature; verification requires the same 32-byte secret, so HMAC is not a public-key signature or non-repudiation proof. Do not commit the key or paste it into a versioned client configuration.

**Enforced limits and scope:** one relative workspace file per call; 8 MiB file cap; 12,000-character description cap; 32 KiB signed-result cap; 64K-character input-line cap; 15-second tool deadline; at most 16 pending requests and 4 concurrent file inspections. Traversal, `.env*`, `env.local`, `local-pairings.json`, repository/credential directories (`.git`, `.ssh`, `.aws`, `.azure`, `.kube`, `.docker`), and credential files (`.git-credentials`, `.netrc`, `.npmrc`, `.pypirc`, common `credentials`/`secrets` names, SSH private-key names, and `.key`/`.pem`/`.p12`/`.pfx`/`.p8`/`.ppk` suffixes) are refused, including resolved symlink targets. ZIP/OOXML directory metadata is inspected without inflating members; the result records that archive-member integrity was not checked. OLE structure checks read only header/FAT/directory metadata; raw bytes are streamed in chunks for SHA-256 lineage, but stream payloads are never buffered, decompressed, or interpreted. Free-form text, table/column identifiers, and parser-message strings are omitted; only structural counts and verification check names/pass flags are returned. To avoid path-replacement and growth races, the server opens the resolved file without following replacement symlinks, copies at most 8 MiB into a private temporary snapshot, rejects concurrent changes, and describes/verifies only that snapshot. No workspace files are modified.

This is deliberately **not** general MCP support: there is no HTTP transport, resource/prompt API, or multi-tool catalog. The B1 stdio path was exercised with an external `@modelcontextprotocol/sdk` client (1.32.2): it discovered/called `ai2027.inspect_file`, observed progress, and verified the HMAC. A separate SDK `AbortSignal` smoke canceled a deliberately slow test tool. The automated Python subprocess test covers the discovery/call/progress/signed-result wire flow without adding the SDK as a project dependency. Run the MCP and 100-case hostile-path regression suite with `cd python-2027 && .venv/bin/pytest -o addopts='' tests/test_mcp_server.py tests/test_mcp_file_races.py tests/test_mcp_attestation.py tests/test_mcp_redteam.py -q`.

---

## 🛡️ Production Hardening Controls (P0–P3)

1. **Real `$0` Budget Enforcement (`budget.py`, `router.py`, `workers/`)**:
   - Distinguishes `BillingTier.LOCAL` (`proven_zero_local`, `cost_known=True`), `BillingTier.FREE_TIER` (`declared_free_tier_unbilled`, `cost_known=False`), `BillingTier.UNKNOWN_COST`, and `BillingTier.PAID`.
   - **Model catalogue (`model_catalog.py`, `ai2027-py27 models`)**: every shipped default and every provider retirement lives in one place. Retired IDs (`meta/llama-3.1-8b-instruct` → HTTP 410; Groq `llama-3.1-8b-instant` / `llama-3.3-70b-versatile` → HTTP 404 on free keys) are blocked *before* a request with the dated replacement in the reason, and an `HTTP 410` answer is reported as `ProviderError("model_retired")`. OpenRouter defaults to the dynamic `openrouter/free` router so no pinned `:free` ID goes stale. Groq's replacement `openai/gpt-oss-20b` is priced per token, so it stays `UNKNOWN_COST` until declared in `AI2027_FREE_MODELS` — a paid model is never used to "fix" a free check. See [`docs/MODEL-CATALOG.md`](../docs/MODEL-CATALOG.md).
   - Having an API key (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, etc.) **never** proves `$0` usage by itself: unapproved models or OpenRouter models missing `:free` are classified `UNKNOWN_COST` and **blocked pre-request** by `BudgetGuard` when `AI2027_MAX_SPEND_USD=0`.
2. **Fail-Closed Cloudflare Workers (`workers/python-worker/` & `workers/edge-gateway/`)**:
   - Protected routes (`/v1/route`, `/v1/agent/plan`) return `401` by default when `WORKER_AUTH_TOKEN` / `GATEWAY_TOKEN` is missing unless the route is explicitly declared in `AI2027_PUBLIC_ROUTES`.
   - `Default.fetch()` enforces auth, `Content-Length`, and streaming chunk byte limits (`<= 32 KiB`) **before** buffering payloads in memory.
   - `python-worker/wrangler.toml` enables `python_workers_314` (`compatibility_date = "2026-09-08"`, `requires-python = ">=3.13"`).
3. **Replaceable & Persistent Observability (`telemetry.py`, `server.py`)**:
   - Supports `LOCAL` (in-memory), `PERSISTENT` (`spans.jsonl` + `logs.jsonl` evidence store), `DISTRIBUTED` (`traceparent` / `x-trace-id` header propagation), and optional zero-cost `EXPORT` (`HttpOtlpSpanExporter`).
4. **3-Tier 48-Project Compliance Registry (`compliance.py`, `ai2027-py27 registry`)**:
   - Scores all 48 `catalog.json` entries + core platform components across **Tier 1 (Production Python Standard)**, **Tier 2 (Lightweight / Edge Standard)**, and **Tier 3 (Legacy / Kernel Preservation — `ADR-0002`)** with AST verification that `projects/agi-system` remains pure `stdlib`.
5. **Studio Visibility (`studio.py`, `static/studio.html`)**:
   - Surfaces real `MAX_SPEND=0` budget counters, per-attempt errors/blocks, SHA-256 artifact proofs, persistent OTel spans, and `/v1/studio/compliance` across EN/AR UI.
6. **Ollama Local Intelligence Layer & Celia Memory RAG (`ollama_layer.py`, `celia_memory.py`, `ollama_readiness.py`)**:
   - **4GB RAM safe defaults (`4gb-laptop`)**: `qwen3.5:0.8b` chat, `qwen2.5-coder:0.5b` coding, `embeddinggemma` RAG, `OLLAMA_NUM_CTX=2048`, and `keep_alive=0` unload discipline after embeddings.
   - **Structured Outputs & Policy-Gated Tool Calling**: `/api/chat` JSON Schema verified by Pydantic V2 and tool proposals checked against `SandboxToolRuntime` allowlists (zero direct shell/GitHub access).
   - **Celia Memory Intelligence**: Persistent SQLite chunked RAG (`ai2027-py27 celia-memory index/search/stats`) supporting Ollama `/api/embed` or honest bilingual lexical fallback.
   - **Cloud Guard**: `OllamaCloudProvider` (`OLLAMA_API_KEY`) is separated from loopback Ollama and classified `UNKNOWN_COST` (blocked by `BudgetGuard` at `MAX_SPEND=0`).
   - **Phase-0 Checks**: `ai2027-py27 ollama-check` and `python-2027/scripts/ollama_windows_check.ps1` measure RAM/disk/daemon state and refuse to claim `VERIFIED` offline.

---

## ⚠️ Honest Scope & `[CAVEATS]`

- **Python version matrix:** CI tests both **Python 3.13** and **Python 3.14** strictly against `uv.lock` (`uv==0.13.9`). `python-2027/pyproject.toml` keeps `requires-python = ">=3.11"` for compatibility with Debian/Ubuntu hosts (`3.11.2`), while `workers/python-worker/pyproject.toml` enforces `requires-python = ">=3.13"` matching `python_workers_314`.
- **Cloudflare Workers local vs live:** `node --test`, `pytest`, `wrangler deploy --dry-run`, and local `wrangler dev --local` (on `edge-gateway`) verify local request/auth/budget/stream contracts. Local contract tests and CI runs **do not** prove a live deployment on Cloudflare Workers; live deployment requires `wrangler deploy` against a Cloudflare account.
- **Live-connector honesty:** `python-2027/src/ai2027_protocol/live_probe.py` makes one real call and records what actually happened (host, timestamps, latency, status, id, token usage, response SHA-256, redacted excerpt). Providers whose billing tier is not proven free are never called; `scripts/live_connector_gate.py` treats `skipped_no_key` as a failure, not a skip.
- **Checkpoint/resume honesty:** the autonomous loop persists `checkpoint_step` after every completed step. `resume=True` (API body or `agent --resume SESSION_ID`) continues from the next step, and is **refused** — not silently restarted — when the session is not `running`, when the task text differs, or when nothing was checkpointed. `scripts/persistent_task_gate.py` proves it by SIGKILLing a real run inside step 3 and showing the second process starts at step 3.
- **Cost classification honesty:** Local deterministic/Ollama execution records `cost_known=True, cost_usd=0.0`. Remote free-tier calls record `cost_usd=0.0, cost_known=False, cost_status="declared_free_tier_unbilled"` unless an invoice/usage proof exists — never faking invoice proof.
- **Model IDs age:** the catalogue blocks retirements we have evidence for; it does not prove that a provider is serving a model right now, that a free plan still covers it, or that quota remains. Only `ai2027-py27 live --require-any` on `main` with Actions secrets shows the state at that instant.

### Proactive watcher (P1, read-only)

An opt-in Gmail/Calendar metadata poller and in-memory conflict proposals are
available with `python -m ai2027_protocol.proactive_watcher --once`. It does not
write to Sheets or execute actions. Setup, privacy limits, scheduling and the
remaining P1 gates are documented in [the watcher runbook](../docs/PROACTIVE-WATCHER.md).

For the zero-spend deployment decision and phased gates, see the
[Arabic free-first execution plan](../docs/PROACTIVE-FREE-EXECUTION-PLAN.ar.md).
