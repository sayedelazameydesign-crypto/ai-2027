# AI-2027 — Verification History (`verification-history.md`)

Append-only ledger of major repository verification milestones. Older snapshots are preserved for historical traceability and **never** deleted or retroactively rewritten when newer commits advance test counts or architecture.

---

## `2026-11-29` — Capability-Level Baseline on `main @ 661b656b8630b299c6fc915d24ffceda2c79da70`

- **Report Artifact:** [`docs/evidence/reports/2026-11-29-baseline-verification.json`](reports/2026-11-29-baseline-verification.json)
- **Context:** Post-merge baseline following reconciliation of all open PRs (`#213`, `#207`, `#187`, `#186`, `#204`, `#185`, `#154` via `#214`) and Proof-Carrying Autonomy `L1–L5` + Epistemic `CausalExperienceMemory` + 2026 PCA Research Radar (`PR #215`).
- **Measured Highlights:**
  - `python-2027`: `1,239` tests passed (`92.18%` coverage), `mypy --strict` clean (`198` files), `ProtocolAuditor` `100.0%` (`10/10` rules), CI run [`46279200855`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46279200855).
  - `Evidence-First CI` (`ci.yml`): passed on `661b656b8630b299c6fc915d24ffceda2c79da70` in run [`46279200862`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46279200862); `CodeQL` passed in [`46279200836`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46279200836).
  - `AI-2027 Agent Studio` (`CAP-PY27-STUDIO-API-001`): booted and HTTP-probed on container bind `0.0.0.0:8080` (`RUNTIME` scope — explicitly distinguished from public internet production) with `19` synced DOI-verified papers (`93` hash-chained events) and `1,464` indexed RAG chunks.
  - `Approval bot · Telegram` (`CAP-BOT-SCHEDULED-001`): scheduled cron run [`46254589644`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46254589644) recorded honestly as `FAILED` at fail-closed preflight in `celia-runtime` environment, while hermetic unit tests (`CAP-BOT-CORE-001`) passed in [`46279200862`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46279200862).
  - `GitHub Pages` (`CAP-PAGES-BUILD-001` vs. `CAP-PAGES-PUBLIC-HTTP-001`): static build/deploy succeeded on `909be52805b4bb802cc976ae7e69104a8a18696c` ([`46274107869`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46274107869)), while public HTTPS content check (`live-egress-audit.yml` [`46239509132`](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46239509132) on `0ae58ee2d9b7b1d85a1569b9f81f7d1b6048d896`) predated the `website/showcase.html` update in `909be52` and is therefore classified `STALE` under `LIVE_STATE_COUPLED` policy.
  - `48-Project Archive` (`CAP-ARCHIVE-48-001`): `python3 command-hud/audit.py --skip-egress` measured `48` projects (`4,034` files): `1 PROVEN` (`agi-system`), `40 DECLARED`, `6 SIMULATED`, `1 FAILED`.

---

## Preserved Historical Verification Snapshots

| Date | Reference Document | Baseline Commit / Branch | Historical Summary |
| --- | --- | --- | --- |
| `2026-11-24` | [`docs/OPERATIONAL-EVIDENCE.md`](../OPERATIONAL-EVIDENCE.md) | `f0fa3c88...` (`arena/0c4ea391`) | Phase 2.1 bare-host operational probe (`615` stdlib tests passed; `python-2027` recorded `BLOCKED` on host lacking `pydantic`). |
| `2026-11-22` | [`docs/ENGINEERING-INVENTORY-2027.md`](../ENGINEERING-INVENTORY-2027.md) & [`docs/VERIFICATION-2026-11-22.md`](../VERIFICATION-2026-11-22.md) | `7a81083` (`main`) | Full ecosystem inventory at the time (`2,054` tests passed across suites, `832` in `python-2027`, `18` workflows, `5` ADRs). |
| `2026-11-18` | [`docs/GROUND-TRUTH-2026-11-18.md`](../GROUND-TRUTH-2026-11-18.md) | `main` (`2026-11-18`) | Early live-HTTP & red-team verification (`295` tests, `15/15` HTTP checks, `100/100` red-team attacks with `0` breaches). |
| `2026-11-17` | [`AUDIT.md`](../../AUDIT.md) & [`docs/GROUND-TRUTH-2026-11-17.md`](../GROUND-TRUTH-2026-11-17.md) | `091de66` (`main`) | Post-merge byte-identity audit of the 48 archived projects (`46/48` identical + documented deviations in `docs/DEVIATIONS.md`). |
