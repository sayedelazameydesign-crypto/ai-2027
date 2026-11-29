# Research Radar 2027 — verified research-to-system protocol

**Status:** v2 continuous registry implemented in `python-2027`; human-triggered, read-only at the source boundary, and seeded with 19 primary-source-verified papers (`12 core_12` + `3 next_wave` + `4 pca_2026`) in `research/verified_candidates.json`.

**Decision:** use the free arXiv Atom API (`export.arxiv.org`) for topic-constrained discovery and exact arXiv resolution, OpenAlex (`api.openalex.org`) for primary DOI lookup and peer-review cross-checks, and Crossref (`api.crossref.org`) as a free read-only DOI fallback. Search results are never silently saved, PDFs are never downloaded or stored, and a paper is never an automatic production change.

**Cost target:** $0 in API fees (`AI2027_MAX_SPEND_USD=0`). External traffic is limited to explicit HTTPS reads against public metadata APIs with bounded response caps, local TTL/LRU caching, and per-host rate guards.

## Purpose and trust boundary

The radar is an engineering evidence pipeline, not a link collector. It supports AI-2027 and CELIA.SH 2027 subsystems across cognitive planning, browser/computer runtimes, autonomous software engineering, local memory, lifelong skill libraries, security gateways, scientific replication, and trustworthy evaluation. A model may help interpret a verified title/abstract and draft a sandbox experiment card; it cannot invent an identifier, choose an arbitrary fetch URL, or deploy an unverified technique into production.

```text
configured topic (research/topics.toml)
      │
      ├── explicit search ──> arXiv (bounded HTTPS, fixed host)
      │                        └── recent + category filter; not persisted
      │
      └── selected DOI/arXiv ID ──> arXiv / OpenAlex / Crossref lookup
                                   └── deterministic ID/title/date/license checks
                                          │
                                    local SQLite registry (v2)
                                    + CELIA.SH subsystem curation
                                    + SHA-256 metadata & curation digests
                                    + hash-chained audit event
                                          │
                                 source quotes ≠ engineering assessment
                                          │
                          isolated sandbox PoC + four passing gates
                                          │
                            reviewed PR required for production adoption
```

## v2 contract and operation

### Sources, provenance, and bounded reads

- **arXiv:** discovery and exact-ID resolution use `https://export.arxiv.org/api/query`. Extracts versioned arXiv IDs, verbatim titles/abstracts, authors, submission dates, categories, journal references, and license URLs. Preprints default to `PeerReviewStatus.PREPRINT` unless a journal reference is explicitly present.
- **OpenAlex & Crossref:** DOI resolution queries `https://api.openalex.org/works` first and falls back to `https://api.crossref.org/works` when OpenAlex does not index a valid DOI. Both enforce exact requested-DOI equality, unambiguous records, complete publication dates, and source-evidenced `peer_review_status` (`peer_reviewed`, `preprint`, or `unverified`).
- **Field provenance (`field_provenance`):** every v2 `ResearchPaper` records which allow-listed source (`arxiv`, `openalex`, `crossref`) supplied each verified field (`title`, `abstract`, `authors`, `published_at`, `venue`, `license`, `doi`, `peer_review_status`).
- **No arbitrary URLs or PDF downloads:** ingestion accepts only canonical arXiv IDs, DOIs, or `https://doi.org/<DOI>` links. Full-text PDFs are never fetched or stored in this phase.
- **Bounded upstream transport:** HTTPS only, redirects disabled, environment proxies ignored, 512 KB payload ceiling, per-host rate guard, bounded local response cache, and at most one bounded retry on HTTP `429` or `500..504` (never retrying redirects or client errors).

### CELIA.SH 2027 subsystem taxonomy and curated 12+3+4 registry

Verified papers are classified along two orthogonal axes stored in `ResearchCuration` (kept cleanly separated from immutable upstream `ResearchPaper` facts and bound into the SQLite audit hash chain):

- **Primary classification (`ResearchClassification`):** `Architecture`, `Algorithm`, `Benchmark`, `Security`, `Memory`.
- **Target CELIA.SH subsystems (`CeliaComponent`):**
  - `CELIA Cognitive Core`: `ReAct` (`2210.03629v3`), `Toolformer` (`2302.04761v1`)
  - `Computer Runtime`: `OSWorld` (`2404.07972v2`), `OSWorld 2.0` (`2606.29537v2`), `WindowsWorld` (`2604.27776v1`, Findings of ACL 2026)
  - `Browser Runtime`: `WebArena` (`2307.13854v4`), `BrowserGym` (`2412.05467v4`)
  - `Coding Engine`: `SWE-agent` (`2405.15793v3`), `Agentless` (`2407.01489v2`), `SemAgent` (`2506.16650v1`)
  - `Memory OS`: `LongMemEval` (`2410.10813v2`), `A-Mem` (`2502.12110v11`), `AMA-Bench` (`2602.22769v4`, ICML 2026)
  - `Skill Evolution`: `Voyager` (`2305.16291v2`)
  - `Security Gateway`: `AgentDojo` (`2406.13352v3`), `Agent Security Bench (ASB)` (`2410.02644v4`), `AgentDyn` (`2602.03117v3`)
  - `Scientific Intelligence`: `PaperBench` (`2504.01848v3`)
  - `Evaluation Engine`: `SWE-bench` (`2310.06770v3`), `OSWorld` (`2404.07972v2`), `WebArena` (`2307.13854v4`), `OSWorld 2.0` (`2606.29537v2`), `WindowsWorld` (`2604.27776v1`), `AMA-Bench` (`2602.22769v4`), `AgentDyn` (`2602.03117v3`)

### Benchmark contamination and preprint governance

- **SWE-bench contamination caution:** `SWE-bench` (and `SWE-bench Verified` / `SWE-bench Lite`) draws on public GitHub repositories with documented pretraining/post-training memorization and issue-description leakage risks. Never treat a `SWE-bench Verified` score alone as proof of Coding Engine superiority; pair with fresh/uncontaminated local repository tasks and all four local verification gates.
- **Explicit preprint & license labeling:** `SemAgent` (`2506.16650v1`, `CC-BY-NC-SA-4.0`), `OSWorld 2.0` (`2606.29537v2`), and `AgentDyn` (`2602.03117v3`) are recorded honestly as `preprint` rather than `peer_reviewed` (whereas `WindowsWorld` at Findings of ACL 2026 and `AMA-Bench` at ICML 2026 are verified `peer_reviewed`). Unrefereed preprints are never labeled `peer_reviewed`, and restrictive licenses forbid copying paper text/artifacts into commercial builds.

### Continuous registry CLI and FastAPI routes

`research/verified_candidates.json` stores the versioned 19-paper manifest (`12 core_12` + `3 next_wave` + `4 pca_2026`) and synchronizes idempotently into `.ai2027_studio/research.sqlite3` (SQLite schema v2 with automatic migration from v1):

```bash
python -m ai2027_protocol.research_catalog sync
python -m ai2027_protocol.research_catalog search --component "Coding Engine"
python -m ai2027_protocol.research_catalog search --classification Security --peer-review peer_reviewed
python -m ai2027_protocol.research_catalog audit --limit 25
```

FastAPI endpoints under `/v1/research`:

1. `GET /v1/research/topics` — list the 8 allow-listed discovery topics.
2. `POST /v1/research/search` — bounded arXiv topic discovery without automatic persistence.
3. `POST /v1/research/ingest` — verify and ingest a DOI/arXiv candidate (with optional `curation`).
4. `POST /v1/research/refresh` — human-reviewed metadata update after an upstream paper revision (`reason` required).
5. `POST /v1/research/curation` — attach or update CELIA.SH subsystem links, classification, and wave priority.
6. `GET /v1/research/papers` — list or multi-facet search (`q`, `status`, `classification`, `component`, `topic_id`, `peer_review_status`, `intake_wave`, `limit`).
7. `POST /v1/research/evaluation` — store verbatim-checked `source_evidence` quotes separately from `engineering_assessment`.
8. `POST /v1/research/decision` — transition `candidate` to `tested` (all four gates + artifact hash) or `rejected` (`reason`).
9. `GET /v1/research/audit` — verify and inspect the tamper-evident SHA-256 hash chain.

`AI2027_READ_ONLY=1` permits topic listing, search, paper queries, and audit verification while blocking all write endpoints (`HTTP 403`).

## Security and governance invariants

- Fail closed on missing/ambiguous identifiers, source errors, invalid metadata, future/unparseable dates, duplicate conflicts, unquoted evaluation claims, and audit-chain tampering.
- Fetch only fixed allow-listed HTTPS hosts (`export.arxiv.org`, `api.openalex.org`, `api.crossref.org`); no redirects, user-controlled URLs, PDF downloads, or live credentials in research sandboxes.
- Keep papers strictly as knowledge, architectural, algorithmic, and evaluation inputs for isolated sandboxes — never automatic production deployments.
