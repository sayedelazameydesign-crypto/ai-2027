# AI-2027 — Capability Evidence System (`docs/evidence/`)

This directory is the **canonical, machine-readable source of truth** for what has been built, tested, run, or deployed in `ai-2027` — and what remains declared, simulated, stale, or failed.

## Files in This Directory

| Path | Role |
| --- | --- |
| [`registry.json`](registry.json) | Capability-level evidence registry (`schema_version: "2.0"`), validated by `python3 scripts/verify_project_evidence.py --strict`. |
| [`verification-history.md`](verification-history.md) | Append-only chronological ledger of repository verification milestones and preserved historical snapshots. |
| [`reports/2026-11-29-baseline-verification.json`](reports/2026-11-29-baseline-verification.json) | Immutable measured baseline report whose SHA-256 digest is cryptographically pinned inside `registry.json`. |

---

## Design Principles

### 1. Orthogonal Dimensions (Never Collapse State & Proof)

A component can be fully implemented yet untested against a live cluster, or pass local unit tests while failing a scheduled CI preflight. Every capability entry in `registry.json` records five separate dimensions:

1. **`implementation_status`**
   - `IMPLEMENTED` — production-grade code exists in the active platform.
   - `PARTIAL` — core code exists, while required external infrastructure is inactive or incomplete.
   - `SIMULATED_BACKEND` — adapter/interface runs against explicit mocks/fakes rather than real external services.
   - `DECLARED_ONLY` — specification or stub only.
   - `ARCHIVED_MIRROR` — frozen upstream repository snapshot under `projects/*`.
2. **`proof_level`**
   - `NONE` — no automated check executed for this scope.
   - `STATIC` — AST, typecheck, schema, or read-only filesystem audit only.
   - `UNIT` — isolated hermetic unit tests pass.
   - `INTEGRATION` — multi-module interaction verified across real local/CI boundaries.
   - `RUNTIME` — live server/process booted and exercised (with explicit `bind_address`, e.g. `127.0.0.1` loopback vs. `0.0.0.0:8080` container bind — **neither is public production**).
   - `PRODUCTION` — public deployed endpoint verified via **both** live HTTP `2xx` status **and** content verification (CI artifact build alone is `INTEGRATION`, not `PRODUCTION`).
3. **`verification` (Commit- & Run-Bound Provenance)**
   - `verification_check_id` — identifier mapped to a trusted allowlist inside `scripts/verify_project_evidence.py` (**never** an executable shell string).
   - `verified_commit_sha` — full 40-hex commit SHA verified locally/in repo.
   - `workflow_run_id` & `workflow_run_url` — actual GitHub Actions run ID and URL (`null` only when no CI workflow covers that check).
   - `run_head_sha` — full 40-hex `headSha` tested by that GitHub Actions run.
   - `result` — `"passed"` | `"failed"` | `"skipped"` | `"not_run"`.
   - `verified_at` — ISO-8601 date (`YYYY-MM-DD`).
   - `evidence_artifact_path` & `evidence_artifact_sha256` — repo-relative report file and its exact 64-hex SHA-256 digest.
4. **`test_environment`**
   - Records `surface`, `bind_address`, `runtime`, and `network_scope` so sandbox/loopback runs are never confused with internet production.
5. **`freshness_policy` & `claim_status` (`PROVEN` / `DECLARED` / `SIMULATED` / `FAILED` / `STALE`)**
   - `PROVEN` requires `implementation_status == "IMPLEMENTED"`, `proof_level` in `{"UNIT", "INTEGRATION", "RUNTIME", "PRODUCTION"}`, `verification.result == "passed"`, valid 40-hex commit/run SHAs, a matching `evidence_artifact_sha256`, and **fresh** status under `freshness_policy`.

### 2. Code- & Proof-Aware Freshness Policy (`STALE` Is Not Just a Timer)

Staleness depends on **proof type and code drift** across `source.watched_paths`:

| Policy Mode | Typical Proof Levels | When It Becomes `STALE` |
| --- | --- | --- |
| `CODE_COUPLED` | `UNIT`, `INTEGRATION` | Any file in `watched_paths` changed between `verified_commit_sha` and `HEAD`, **or** `verified_at` exceeds `max_age_days` (`90` days) without re-running. |
| `RUNTIME_COUPLED` | `RUNTIME` | Any file in `watched_paths` changed since `verified_commit_sha`, **or** `verified_at` exceeds `max_age_days` (`14` days). |
| `LIVE_STATE_COUPLED` | `PRODUCTION` | Any file in `watched_paths` changed after `run_head_sha` of the live HTTP check, **or** `verified_at` exceeds `max_age_days` (`7` days). |
| `STATIC_ARCHIVE` | `STATIC` (frozen `projects/*`) | Any file in `watched_paths` changed since `verified_commit_sha` (`max_age_days`: `180` days). |

Historical evidence is **never deleted** when an entry becomes `STALE`; new verification runs append to `verification-history.md` and `reports/`.

### 3. Security Rule: Zero Arbitrary Command Execution

`scripts/verify_project_evidence.py` validates JSON schemas, SHA-256 digests, path existence, status invariants, and optional `git` commit/diff ancestry using fixed argument lists against regex-validated 40-hex SHAs and safe relative paths. **It never executes shell commands or strings stored inside `registry.json`.**

---

## Running Verification & Cold-Start Onboarding

```bash
# Strict structural, cryptographic, invariant, and git-drift check:
python3 scripts/verify_project_evidence.py --strict

# Generate a cold-start Project Onboarding brief purely from repository files:
python3 scripts/verify_project_evidence.py --onboarding-brief
```
