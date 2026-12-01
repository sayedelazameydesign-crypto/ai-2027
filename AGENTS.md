# AGENTS.md — AI-2027 Agent Operating Contract

This file is the canonical instruction set for **coding agents working inside
this repository**. `CLAUDE.md` is a compatibility shim that points here; do not
duplicate these rules into it. GitHub Copilot instructions in
[`.github/copilot-instructions.md`](.github/copilot-instructions.md) also link
back to this contract and the evidence system.

Operating-mind instructions for the *runtime agent* (the system that executes
goals inside the platform) live separately under [`prompts/agent/`](prompts/agent/).
**Do not mix the two layers.** These instructions govern how software is built,
verified, and documented here; `prompts/agent/` governs how a goal is
understood, planned, and verified at run time.

---

## 0. Mandatory Project Context (Read Before Acting)

Before starting any task or asking the user to re-explain repository history,
read the persistent Project Memory & Evidence System in this order:

1. [`docs/PROJECT_MEMORY.md`](docs/PROJECT_MEMORY.md) — permanent project identity, architectural invariants, non-negotiable boundaries, and ADR map.
2. [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) — current verified baseline (`main` commit SHA, PR state, test counts, CI runs, active runtime vs. production status, open failures/blockers, and dated historical snapshots).
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — unified component map, dependency rules, and links to subsystem specifications.
4. [`docs/ROADMAP.md`](docs/ROADMAP.md) — what is proven, what is declared/simulated, what failed or is blocked, and prioritized next work.
5. [`docs/adr/README.md`](docs/adr/README.md) — index of Architecture Decision Records (`0001`–`0009`; new ADRs start at `0010`).
6. [`docs/evidence/README.md`](docs/evidence/README.md) & [`docs/evidence/registry.json`](docs/evidence/registry.json) — machine-readable capability-level evidence registry.

**Do not ask the user to repeat context already recorded in those files.**

### Repository Truth Check (Mandatory on Session Start)

Documentation can lag code if a branch is mid-flight. Always cross-check docs
against live repository state before making decisions:

- Current branch, working tree (`git status`), and `HEAD` SHA vs. `origin/main`.
- Open and recently merged pull requests (`gh pr list --state open`, `--state merged`).
- Latest GitHub Actions workflow runs and `headSha` (`gh run list --branch main`).
- Evidence registry integrity (`python3 scripts/verify_project_evidence.py --strict`).

Never assume an earlier conversation or a dated historical report in `docs/`
describes the current `HEAD` without checking.

---

## 1. Platform Architecture Map

AI-2027 is a multi-layer platform plus a frozen 48-project archive, not one
monolithic script:

| Layer | Location | What it is |
| --- | --- | --- |
| Shared Kernel | `kernel-2027/` | Stdlib-only reliability & security primitives (redaction, SHA-256, canonical JSON, audit chain, circuit breakers, approvals, endpoint guard, intent). Enforced across the repo by `scripts/kernel_guard.py`. |
| Protocol, Studio & Autonomy | `python-2027/src/ai2027_protocol/` | **Primary development path.** Free-First router, `BudgetGuard`, Agent Studio (`server.py`, `studio.py`), Proof-Carrying Autonomy `L1–L5` (`proof_contracts.py`, `proof_executor.py`), Epistemic `CausalExperienceMemory` (`causal_memory.py`), `CeliaSecurityFirewall`, `CeliaMemoryStore` RAG, `Research Radar v2` (`research/`), and `AgentRuntimeCore`. |
| Evidence-Gated L1 Memory | `memory/` | Stdlib `sqlite3` + deterministic lexical/IDF concept store admitting only independently hash-verified runs. |
| Multi-Environment Runtime | `celia_runtime/` | Stdlib cross-OS (`linux`, `windows`, `powershell`, `python`, `browser`) execution & self-healing runtime (`ADR-0008`). |
| Durable Agent Fleet | `fleet-2027/` | Stdlib durable multi-agent coordinator, task DAG, verifier, and hash-chained SQLite audit log. |
| Agent Substrate | `agent-substrate/` | Stdlib Kubernetes controller, structural kubeconfig preflight gate, and HTTP gateway. |
| Live Agent & Command HUD | `live-agent/`, `command-hud/` | Loopback wrapper and operational HUD + 100-attack red-team harness + 48-project read-only auditor over `projects/agi-system/core`. |
| Connectors & UI Surfaces | `connectors-hub/`, `tools/`, `browser_skill_adapter/`, `workspace-ui/`, `website/` | Capability adapters, loopback credential gateway UI, and public static showcase/JS demo. |
| Edge & Channel Functions | `worker/approval-worker/`, `supabase/functions/`, `supabase/migrations/` | Ed25519 passkey approval signing core and Deno/Supabase Edge webhook handlers (`celia-telegram`, `ycloud-webhook`). |
| Evidence & Governance Gates | `docs/evidence/`, `scripts/` | Capability evidence registry (`registry.json`) and mechanical CI gates (`verify_project_evidence.py`, `ci_guard.py`, `kernel_guard.py`, `secret_scan.py`, `sbom.py`). |
| Frozen Upstream Archive | `projects/` | **Read-only mirror** of 48 upstream repositories (`1 PROVEN` [`agi-system`], `40 DECLARED`, `6 SIMULATED`, `1 FAILED`). Treat archives as frozen evidence, never as 48 live services, and never edit `projects/` unless explicitly instructed with a documented deviation in `docs/DEVIATIONS.md`. |

`python-2027` is the primary path for new agent, routing, research, memory, and
verification capabilities. Reuse `FreeFirstRouter`, `BudgetGuard`,
`ProofCarryingExecutor`, and `kernel2027` primitives rather than creating
parallel routers, hashers, redactors, or policy engines.

---

## 2. Evidence Before Claims & Capability Proof Taxonomy

A claim is only as good as the reproducible check that produced it.

- **Never claim a result you did not observe.** If you did not run it, it is not a result.
- **Never conflate implementation state with proof level.** Every capability in [`docs/evidence/registry.json`](docs/evidence/registry.json) separates five orthogonal dimensions:
  1. **Implementation status** (`IMPLEMENTED`, `PARTIAL`, `SIMULATED_BACKEND`, `DECLARED_ONLY`, `ARCHIVED_MIRROR`).
  2. **Proof level**:
     - `STATIC` — code, types, schemas, or AST contracts verified without behavioral execution.
     - `UNIT` — isolated hermetic tests pass (mocks/fakes explicitly noted).
     - `INTEGRATION` — multi-component interaction verified across real local boundaries.
     - `RUNTIME` — real process booted and exercised (record exact bind address, e.g. `127.0.0.1` loopback vs. `0.0.0.0:8080` container bind — **neither is production deployment**).
     - `PRODUCTION` — deployed external endpoint verified via live HTTP status **and** response content check (a CI build status such as GitHub Pages `status: "built"` alone is `INTEGRATION`/`DEPLOYMENT`, not `PRODUCTION`, until live HTTP content is verified).
  3. **Last test result** (`PASSED`, `FAILED`, `SKIPPED`, `NOT_RUN`) bound to exact `verified_commit_sha`, `workflow_run_id`, `workflow_run_url`, `run_head_sha`, `verified_at`, and `evidence_artifact_sha256`.
  4. **Test environment** (runner OS/surface, bind address, Python/Node runtime, network scope).
  5. **Freshness & Claim status** (`PROVEN`, `DECLARED`, `SIMULATED`, `FAILED`, `STALE`):
     - Do not mark a capability `PROVEN` based on file existence, documentation, UI rendering, or mock-only provider responses.
     - Proof on an older commit does **not** automatically prove modified code: if watched source paths changed after `verified_commit_sha` without re-verification, or if a `RUNTIME`/`PRODUCTION` check exceeds its freshness window, its status degrades to `STALE` while preserving historical records.
- **Record failures with precision.** If a scheduled workflow (e.g. `.github/workflows/approval-bot.yml`) fails preflight in CI while unit tests pass, record the scheduled runtime capability as `FAILED` with its exact run URL without falsely claiming unrelated unit-tested modules are broken.
- **Preserve historical reports.** Dated audit/inventory files in `docs/` (`AUDIT.md`, `GROUND-TRUTH-*`, `ENGINEERING-INVENTORY-2027.md`, `OPERATIONAL-EVIDENCE.md`, `ROADMAP-2027.md`) are historical snapshots. Do not rewrite old reports merely to harmonize numbers; update `docs/PROJECT_STATUS.md` and `docs/evidence/registry.json` instead.

---

## 3. Zero Measured Cost (`MAX_SPEND_USD = 0`)

`MAX_SPEND_USD = 0` is enforced in code by `BudgetGuard`, not a promise in prose.

- Default budget is **$0.00**. Never add paid services, paid API calls, or new secret requirements without explicit user approval.
- An API key is **never** evidence that a provider is free.
- Providers whose cost cannot be proven are classified `UNKNOWN_COST` and blocked; `NON_RECLASSIFIABLE_PROVIDERS` may not be relabeled free by callers.
- Free-tier model IDs are allowlisted explicitly and pruned when retired.

---

## 4. Engineering Standards & Protected Contracts

Full standards live in [`docs/agent/ENGINEERING-STANDARDS.md`](docs/agent/ENGINEERING-STANDARDS.md).
The non-negotiables:

- **Stdlib first.** `kernel-2027`, `memory`, `celia_runtime`, `fleet-2027`, `agent-substrate`, `tools`, `live-agent`, `command-hud`, and root `scripts/` are stdlib-only, enforced by `python3 scripts/ci_guard.py imports`. `python-2027` and `connectors-hub` are the only Python packages with declared third-party dependencies. Root `requirements.txt` must remain empty of third-party packages.
- **No duplicate kernel primitives.** `python3 scripts/kernel_guard.py` blocks re-implementations of redaction, SHA-256 helpers, canonical JSON, circuit breakers, approvals, idempotency keys, audit chains, endpoint validation, and intent classification outside `kernel-2027`.
- **Typed, linted, and modular.** `python-2027` enforces `ruff`, `ruff format --check`, `mypy --strict`, `<= 650` LOC per file (`ai2027-py27 audit python-2027` = `100.0%`), and `>= 90%` test coverage.
- **Tests travel with every change.** Tests must be hermetic (no network, no credentials, no paid calls) unless explicitly gated as an opt-in live probe.
- **Workflow & security hygiene.** Every GitHub Actions `uses:` reference must be pinned to a 40-char commit SHA (`python3 scripts/sbom.py --assert-pinned`), never mask exit codes with `| tee` (`python3 scripts/workflow_pipe_guard.py --assert`), pass `python3 scripts/workflow_secret_audit.py --assert`, and pass `python3 scripts/secret_scan.py --all`.
- **Never execute untrusted commands from data files.** Verification tools (including `scripts/verify_project_evidence.py`) must never execute shell commands read from JSON/YAML/Markdown metadata.
- **ADR preservation.** Keep `docs/adr/` intact. Never rename or move existing ADR files (including the historical `0007` pair documented in `docs/adr/README.md`). Number new ADRs sequentially starting at `0010`.

---

## 5. Governance & Git Workflow

- **Audit before editing.** Propose the smallest safe change that preserves existing contracts.
- **One branch per session; never modify `main` directly.** Commit and push only to the active working branch.
- **Never merge a pull request without explicit user approval.** Opening a PR is not authorization to merge it.
- **No production changes without explicit approval.**
- **Never expose secrets, tokens, or credentials** in code, logs, tests, docs, or chat.

---

## 6. Prompt and Instruction Files

`prompts/agent/*.md` are the runtime operating mind, loaded and integrity-checked
by `python-2027/src/ai2027_protocol/prompts.py` and tested in
`tests/test_prompt_loader.py` and `python-2027/tests/test_prompt_loader.py`.

- Keep each prompt file's front matter (`name`, `version`, `role`, `required`) accurate and bump `version` when behavior changes.
- Never store private reasoning traces or unverified claims as memory or prompt content.
- Never put coding-agent instructions inside `prompts/agent/`, and never put runtime prompt templates into `AGENTS.md`.

---

## 7. Completion Requirements & Final Reporting

A task is **not** complete merely because code or prose was written. Before
declaring completion:

1. Run the relevant unit/integration tests and repository gates (`ci_guard.py imports`, `kernel_guard.py`, `secret_scan.py --all`, `verify_project_evidence.py --strict`, and package gates such as `python2027_local_gate.py` when `python-2027` is touched) and record their real output.
2. Update [`docs/evidence/registry.json`](docs/evidence/registry.json), [`docs/evidence/verification-history.md`](docs/evidence/verification-history.md), and [`docs/PROJECT_STATUS.md`](docs/PROJECT_STATUS.md) whenever capability status, proof level, or verified baseline changes.
3. Check `git status` and `git diff --stat` to confirm a clean, minimal change set.
4. In your final response, explicitly report:
   - **Implemented:** exact files/capabilities built or updated.
   - **Actually verified:** exact commands run, pass/fail counts, environment/bind scope, and proof level.
   - **Unverified / limitations:** anything declared, simulated, stale, blocked, or not tested in production.
   - **Git & CI provenance:** branch name, commit SHA, PR number/status, and evidence/workflow links.

---

## 8. When You Are Blocked

State the exact obstacle plainly:

- the capability is `DECLARED_ONLY` or `SIMULATED_BACKEND`, not implemented live;
- the check cannot run in this sandbox (e.g. outbound network allowlist, missing local daemon, or admin-only GitHub API `403`) and what hermetic equivalent ran instead;
- the action requires explicit owner approval (merging a PR, production change, paid resource);
- the request conflicts with a hard invariant (`MAX_SPEND_USD = 0`, sandbox/loopback policy, frozen `projects/` archive).

Offer the smallest safe path forward and the evidence required to verify it.
