# 0007 — Capability taxonomy for Tools

- **Status:** Proposed
- **Date:** 2026-11-28
- **Canonical Spec:** `protocol/capability-taxonomy.json`
- **Canonical Reference:** `docs/agent/ai-taxonomy.md`
- **Scope:** Additive to the v1 Tool contract (`projects/ai.2027/src/core/tool.ts`) and primary Python 2027 protocol (`python-2027/src/ai2027_protocol/capability_taxonomy.py`).

## Context

The v1 contract defines `Task`, `Plan`, `Agent`, `Orchestrator`, `Tool`, `Execution`, `Approval`, `Verification`, `Result`, and `Evidence`. Every `Tool` today is opaque to the registry: the Agent sees a flat list of tool identifiers and descriptions and must read all of them to pick one. As the tool count grows across modalities (text, vision, audio, code, structured data, physical actuation), that stops scaling and gives no structured record of why a tool was shortlisted.

At the same time, public AI terminology mixes three different axes — capability level (ANI / AGI / ASI), technical method (rules / ML / DL / RL), and application domain (NLP / CV / speech / robotics / data / code). Putting all three on a `Tool` as free-form tags invites tools that self-declare `"agi"` and queries that conflate *what* a task is about with *how* a tool is built.

## Decision

1. **Keep the three axes separate in code and backed by one machine-readable source (`protocol/capability-taxonomy.json`).**
   - `Domain`: `"nlp" | "cv" | "speech" | "robotics" | "data" | "code"`.
   - `Method`: `"rules" | "ml" | "dl" | "rl"`, with explicit parent links `dl -> ml` and `rl -> ml` (`METHOD_PARENT`).
   - `Level`: `"ani" | "agi" | "asi"`, exported as reference data only (`LEVELS`), with `executable: true` solely on `ani`.
   - Parity tests in both TypeScript (`projects/ai.2027`) and Python (`python-2027` and root stdlib CI) assert exact conformance against `protocol/capability-taxonomy.json` so the two runtimes cannot drift.

2. **Add an optional `capabilities` field to `Tool` with canonical identifier indexing.**
   - `domains` (required when `capabilities` is present, non-empty) and `methods` (optional).
   - `Level` does not appear on `Tool`, `Task`, `Claim`, `Target`, or `Evidence` (fail-closed if passed). Every registered `Tool` is `ani` by definition.
   - During the v1 transition, `ToolRegistry` indexes tools by a single canonical key (`id.trim()` when present, otherwise `name.trim()`). If both `id` and `name` are present with conflicting values, `InvalidToolError` is thrown; if two tools collide on the same canonical key (even when one uses `id` and the other uses `name`), `DuplicateToolError` is thrown.
   - Tools without `capabilities` remain valid and still register; they match only an empty `CapabilityQuery` (`{}`).

3. **Keep selection out of the registry and keep Evidence hash-chain deterministic.**
   - `ToolRegistry.find(query)` filters; `rankCandidates(registry, query)` orders matches deterministically by exact rational specificity (`wanted / declared`, compared via integer cross-multiplication and breaking ties by canonical tool identifier ascending), expanding `dl` and `rl` to satisfy `ml` queries via `METHOD_PARENT`.
   - Neither calls a model nor executes a tool. The Agent still chooses; the Orchestrator still executes.
   - When recording shortlist Evidence (`CapabilityShortlistEvidence`) into an A27P hash-chain, each candidate stores exact integers `wanted` and `declared` (deriving floating-point `score` on read rather than serializing IEEE-754 floats), guaranteeing identical canonical JSON digests across TypeScript and Python.

## Consequences

- Existing tools without `capabilities` continue to register and can be fetched by canonical key or an empty query; they do not match domain- or method-scoped queries until annotated.
- Adding a new domain or method requires updating `protocol/capability-taxonomy.json` alongside both language bindings under CI parity enforcement.
- `dl` and `rl` tools satisfy `ml` queries automatically; the reverse does not hold.
- ADR status remains **Proposed** until PR CI, CodeQL, and independent review complete, after which it transitions to **Accepted**.
