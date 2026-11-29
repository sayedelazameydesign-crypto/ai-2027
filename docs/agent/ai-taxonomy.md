# AI Taxonomy — Reference

> **Canonical location:** `docs/agent/ai-taxonomy.md` (single source of prose documentation; machine-readable source of truth: `protocol/capability-taxonomy.json`; architecture decision: `docs/adr/0007-capability-taxonomy.md`).
> Per `projects/ai.2027/prompts/README.md`, `prompts/v1/` is reserved for versioned behavioral prompt templates paired with evaluation fixtures, whereas domain/architecture reference specifications live in `docs/agent/`. Do not duplicate this file into subprojects.

A compact map of how "AI" is classified in literature and industry, and how each axis maps onto AI-2027 (`python-2027/src/ai2027_protocol/` and `projects/ai.2027/`). Keep the three axes separate — mixing them is the main source of muddled interfaces.

## Axis 1 — Capability level (breadth vs. human cognition)

| Term | Meaning | Status in reality | Status in AI-2027 |
|------|---------|-------------------|-------------------|
| **ANI** — Artificial Narrow Intelligence | Solves bounded tasks in a defined domain (classify, translate, transcribe, rank, generate within a distribution). | Everything deployed today, including frontier LLMs and multimodal models. | Every `Tool` registered in AI-2027 is ANI. |
| **AGI** — Artificial General Intelligence | Transfers competence across arbitrary cognitive tasks without task-specific retraining, including open-ended goal formation and self-correction. | Research target; no agreed operational benchmark. | Not a `Tool` capability. Closest approximation is the `Orchestrator + Agent + Memory` loop over many ANI tools, bounded by human `Approval` and `Verification`. |
| **ASI** — Artificial Superintelligence | Exceeds top human performance across scientific, strategic, and social domains simultaneously. | Theoretical / governance topic. | Out of scope as a capability claim. Relevant only as the safety motivation for `Approval`, `Verification`, and `Evidence` (A27P). |

**Rule for code:** `Level` is never a field on `Tool`, never a claim, never a target, never Evidence (`LEVELS` is exported solely as non-executable reference metadata where only `ani` has `executable: true`).

## Axis 2 — Technical method (how a system works)

```text
AI (any programmatic decision or inference)
├── rules        symbolic logic, heuristics, deterministic parsers, solvers
└── ml           learns parameters from data
    ├── dl       multi-layer neural networks (CNNs, Transformers, diffusion, LLMs)
    └── rl       policy learned from environment reward (often combined with DL -> DRL)
```

Parent relationship (`METHOD_PARENT`): `dl ⊂ ml` and `rl ⊂ ml`. A tool built with `dl` or `rl` satisfies a query asking for `ml`; a classical `ml` tool (gradient-boosted trees, linear models, k-NN) does **not** satisfy a query asking for `dl`.

## Axis 3 — Application domain (what the task is about)

| Code | Domain | Typical inputs -> outputs |
|------|--------|---------------------------|
| `nlp` | Natural language | text -> text, labels, embeddings, structured fields |
| `cv` | Computer vision | image / video -> boxes, masks, captions, embeddings |
| `speech` | Speech & audio | waveform -> transcript (`ASR`), text -> waveform (`TTS`), diarization |
| `robotics` | Embodied / actuation | sensor state -> control actions, plans |
| `data` | Tabular / time-series / graph | rows, series -> forecasts, anomalies, scores |
| `code` | Program synthesis & analysis | source, AST, diffs -> patches, diagnostics, tests |

A single tool may span domains (e.g. an image-to-text VLM declares `["cv", "nlp"]`) and methods (e.g. RLHF-tuned transformer declares `["dl", "rl"]`).

## How AI-2027 uses this

- **`Tool.capabilities`** carries `domains` (required when `capabilities` is present, non-empty) and `methods` (optional).
- **`ToolRegistry` / `ToolCapabilityRegistry`** indexes tools by canonical identifier and filters by `CapabilityQuery` (`domains`, `methods`), honoring `dl -> ml` and `rl -> ml` subsumption.
- **`rankCandidates` / `rank_candidates`** scores candidate tools deterministically (`wanted / declared`) for the `Agent` to choose from; it never executes anything. `Orchestrator` remains the sole execution path.
- **`CapabilityShortlistEvidence`** serializes `wanted` and `declared` as exact integers (never IEEE-754 floats) so canonical JSON digests match byte-for-byte across TypeScript and Python hash-chains.
