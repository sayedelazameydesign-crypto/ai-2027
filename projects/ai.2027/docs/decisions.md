# Architecture Decision Records

## ADR-0001: Repository foundation

- **Status:** Accepted
- **Date:** 2026-09-06
- **Decision:** Start `ai.2027` as an independent repository with separate directories for implementation, tests, configuration, prompts, and documentation.
- **Rationale:** The project is expected to evolve toward AI/agent work. Keeping prompts and skills separate from executable code supports review, reuse, and safer changes.
- **Consequences:** The concrete runtime stack remains intentionally undecided until the first implementation is added. New stack choices should be recorded here as additional ADRs.

## ADR-0007: Capability taxonomy for Tools

- **Status:** Proposed
- **Date:** 2026-11-28
- **Canonical Spec & Docs:** `../../protocol/capability-taxonomy.json`, `../../docs/adr/0007-capability-taxonomy.md`, `../../docs/agent/ai-taxonomy.md` (single canonical copies; no local mirrors in `projects/ai.2027/docs/`).
- **Decision:** Introduce a strict three-axis AI taxonomy (`src/capabilities/taxonomy.ts`), optional `ToolCapabilities` (`domains`, `methods`) on `Tool` (`src/core/tool.ts`), capability-indexed `ToolRegistry` (`src/registry/registry.ts`), and pure deterministic `rankCandidates` + integer-backed `buildShortlistEvidence` (`src/registry/rank.ts`). `Level` (`ani | agi | asi`) is exported only as reference metadata (`LEVELS` with `executable: true` solely on `ani`) and never appears on `Tool`, claims, targets, or Evidence.
- **Rationale:** Separates capability breadth (`Level`), technical method (`rules | ml | dl | rl` with `dl -> ml` and `rl -> ml`), and application domain (`nlp | cv | speech | robotics | data | code`) while preserving the boundary that the registry returns candidates, the Agent decides, and the Orchestrator executes.
- **Consequences:** Unannotated v1 tools remain valid and match empty queries; annotated tools participate in deterministic domain/method shortlisting verified against `protocol/capability-taxonomy.json`. Transitions from `Proposed` to `Accepted` after PR CI and independent review.
