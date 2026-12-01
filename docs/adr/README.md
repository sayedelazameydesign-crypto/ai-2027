# Architecture Decision Records (`docs/adr/`)

`docs/adr/` is the **single canonical ADR directory** for `ai-2027`. Workflow triggers (such as `.github/workflows/celia-runtime.yml`) and architectural specifications reference these exact paths — do not create parallel ADR folders elsewhere (e.g. `docs/decisions/ADR/`) and **never rename or move existing ADR files**.

## ADR Registry

| ID | File | Status | Date | Summary |
| --- | --- | --- | --- | --- |
| `ADR-0001` | [`0001-evidence-before-claims.md`](0001-evidence-before-claims.md) | Accepted | 2026-11-17 | Every published claim must be backed by a reproducible command; archive presence is never operational proof. |
| `ADR-0002` | [`0002-zero-dependency-kernel.md`](0002-zero-dependency-kernel.md) | Accepted | 2026-11-17 | `projects/agi-system/core`, `kernel-2027`, `memory`, and stdlib runtime layers import Python standard library only (`scripts/ci_guard.py imports`). |
| `ADR-0003` | [`0003-scheduled-heartbeat.md`](0003-scheduled-heartbeat.md) | Accepted | 2026-11-17 | Scheduled `ember.yml` 6-hour heartbeat verifies real services, computes Heat Index, and keeps CI schedules alive. |
| `ADR-0004` | [`0004-health-gate-escalation.md`](0004-health-gate-escalation.md) | Accepted | 2026-11-17 | `scripts/health_gate.py` compares each beat to historical coverage and applies 3-stage escalation (retry -> issue -> owner escalation) without inflating beat counts. |
| `ADR-0005` | [`0005-browserskill-adapter-boundary.md`](0005-browserskill-adapter-boundary.md) | Accepted | 2026-11-18 | `Tencent/BrowserSkill` integrates solely through a stdlib read-only/policy-gated adapter (`browser_skill_adapter/`), never as a vendored tree. |
| `ADR-0006` | [`0006-passkey-approval-signing.md`](0006-passkey-approval-signing.md) | Accepted | 2026-11-26 | Ed25519 content-bound passkey approval signing (`worker/approval-worker/` + stdlib Python verifier) with Telegram inline buttons as transitional fallback. |
| `ADR-0007a` *(historical collision)* | [`0007-capability-taxonomy.md`](0007-capability-taxonomy.md) | Proposed *(implemented in PR #207)* | 2026-11-28 | Structured modality/capability taxonomy (`protocol/capability-taxonomy.json` + `python-2027/src/ai2027_protocol/capability_taxonomy.py`). |
| `ADR-0007b` *(historical collision)* | [`0007-rdp-operator-access.md`](0007-rdp-operator-access.md) | Accepted | 2026-11-29 | `xrdp` graphical operator access (`scripts/setup_rdp.sh`) gated behind the non-root `sudo` provisioning security model (`scripts/setup_linux_sudo.sh`). |
| `ADR-0008` | [`0008-celia-multi-environment-runtime.md`](0008-celia-multi-environment-runtime.md) | Accepted | 2026-11-29 | Hybrid cross-OS (`browser`, `linux`, `windows`, `powershell`, `python`) execution and self-healing runtime (`celia_runtime/`). |
| `ADR-0009` | [`0009-proof-carrying-autonomy.md`](0009-proof-carrying-autonomy.md) | Accepted | 2026-11-29 | Five-layer Proof-Carrying Autonomy (`L1–L5`) and Epistemic `CausalExperienceMemory` (`CORRELATIONAL` / `OBSERVATIONAL` / `INTERVENTIONAL`) grounded in 2026 PCA benchmarks. |
| `ADR-0010` | [`0010-studio-http-owner-boundary.md`](0010-studio-http-owner-boundary.md) | Accepted *(API boundary; not public launch)* | 2026-11-30 | Fail-closed single-owner Studio HTTP bearer boundary (`http_boundary.py`) and loopback bind defaults (`127.0.0.1`). |
| `ADR-0011` | [`0011-offline-preprod-restore-fixtures.md`](0011-offline-preprod-restore-fixtures.md) | Accepted *(local synthetic testing)* | 2026-11-30 | Offline pre-prod backup/restore verification fixtures (`preprod_restore.py`, `preprod_drill.py`) including SQLite WAL checkpoint & ledger chain checks. |
| `ADR-0012` | [`0012-preprod-google-browser-integration.md`](0012-preprod-google-browser-integration.md) | Implemented *(pre-prod local only)* | 2026-11-30 | Opt-in Google OIDC browser integration (`browser_auth.py`, `browser_boundary.py`, `browser_sessions.py`) via `Authlib`, `Starsessions`, and `Starlette-CSRF`. |
| `ADR-0013` | [`0013-preprod-studio-runtime-bundle.md`](0013-preprod-studio-runtime-bundle.md) | Implemented *(CI container verified)* | 2026-11-30 | Isolated, opt-in Studio Docker/Compose/Caddy runtime bundle (`deployment/studio/`). |
| `ADR-0014` | [`0014-studio-external-persistence-design.md`](0014-studio-external-persistence-design.md) | Proposed *(design only)* | 2026-11-30 | External persistence and recovery acceptance design for single-owner zero-spend Render Free + Supabase Free posture. |

## Historical `0007` Collision Policy

Two independent branches merged on `2026-11-28`–`2026-11-29` (`PR #207` and `PR #208`/`#209`) both allocated number `0007`:

- `docs/adr/0007-capability-taxonomy.md` (designated **`ADR-0007a`** in documentation indices)
- `docs/adr/0007-rdp-operator-access.md` (designated **`ADR-0007b`** in documentation indices)

**Rule:** Both filenames are permanently preserved in place so existing code comments, tests, PR references, and links never break. **All new ADRs MUST start at `0010` (`0010-<slug>.md`) and increment strictly without reuse.**
