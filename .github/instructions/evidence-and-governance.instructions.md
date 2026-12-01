---
applyTo: "**"
---

# AI-2027 Evidence & Governance Rules

- Always consult `AGENTS.md`, `docs/PROJECT_MEMORY.md`, `docs/PROJECT_STATUS.md`, and `docs/evidence/registry.json` before assuming what is built, tested, or deployed.
- When modifying code under `python-2027/`, `kernel-2027/`, `celia_runtime/`, `fleet-2027/`, `agent-substrate/`, `connectors-hub/`, `memory/`, `live-agent/`, `command-hud/`, `workspace-ui/`, `worker/`, or `supabase/`, check whether watched capability paths in `docs/evidence/registry.json` require re-verification so evidence does not become `STALE`.
- Never execute shell commands loaded dynamically from JSON/YAML/Markdown data files.
- When editing `.github/workflows/*.yml`, pin every action to a 40-character commit SHA, never pipe test commands into `tee`, and run `python3 scripts/sbom.py --assert-pinned`, `python3 scripts/workflow_pipe_guard.py --assert`, and `python3 scripts/workflow_secret_audit.py --assert`.
- Preserve historical reports (`AUDIT.md`, `docs/GROUND-TRUTH-*`, `docs/ENGINEERING-INVENTORY-2027.md`, `docs/OPERATIONAL-EVIDENCE.md`, `docs/ROADMAP-2027.md`) as dated historical snapshots; record new state in `docs/PROJECT_STATUS.md` and `docs/evidence/registry.json`.
