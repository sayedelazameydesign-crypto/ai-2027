# GitHub Copilot Instructions — AI-2027

Canonical coding-agent rules live in [`AGENTS.md`](../AGENTS.md). Do not duplicate or fork those rules here; follow them as the single operating contract.

## Mandatory Context Before Proposing Code or Edits

1. Read [`AGENTS.md`](../AGENTS.md) first (`CLAUDE.md` is a shim to the same contract; `prompts/agent/*.md` is for the runtime agent, never coding instructions).
2. Read [`docs/PROJECT_MEMORY.md`](../docs/PROJECT_MEMORY.md) for permanent architecture, boundaries, and ADRs (`docs/adr/README.md`).
3. Read [`docs/PROJECT_STATUS.md`](../docs/PROJECT_STATUS.md) and [`docs/evidence/registry.json`](../docs/evidence/registry.json) for current verified capabilities, proof levels, test counts, and active blockers.
4. Read [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) and [`docs/ROADMAP.md`](../docs/ROADMAP.md) before adding modules, routes, or workflows.

## Non-Negotiable Repository Invariants

- **Evidence before claims:** Never label a capability `PROVEN` without reproducible test/runtime evidence tied to a real commit SHA and check result. Keep `implementation_status`, `proof_level` (`STATIC` / `UNIT` / `INTEGRATION` / `RUNTIME` / `PRODUCTION`), `last_test_result`, `test_environment`, and `freshness` separate.
- **Zero default spend:** `MAX_SPEND_USD = 0` (`BudgetGuard`). Never introduce paid APIs, unapproved external calls, or hardcoded secrets (`python3 scripts/secret_scan.py --all`).
- **Stdlib-only core & single kernel:** `kernel-2027/`, `memory/`, `celia_runtime/`, `fleet-2027/`, `agent-substrate/`, `live-agent/`, `command-hud/`, `tools/`, and `scripts/` must use Python stdlib only (`python3 scripts/ci_guard.py imports`) and reuse `kernel2027` primitives (`python3 scripts/kernel_guard.py`).
- **Primary development path:** Build new protocol, Studio, Proof-Carrying Autonomy (`L1–L5`), Causal Memory, and Research Radar features inside `python-2027/src/ai2027_protocol/` (`ruff`, `mypy --strict`, `<= 650` LOC per file, `>= 90%` coverage).
- **Frozen archive & ADRs:** Treat `projects/*` as a read-only 48-repo archive (`1 PROVEN` [`agi-system`], `40 DECLARED`, `6 SIMULATED`, `1 FAILED`). Never rename or move existing files in `docs/adr/` (new ADRs start at `0010`).
- **Governance:** Never push directly to `main`, never merge PRs without explicit owner approval, pin every GitHub Actions `uses:` to a full 40-char commit SHA (`python3 scripts/sbom.py --assert-pinned`), and validate evidence changes with `python3 scripts/verify_project_evidence.py --strict`.
