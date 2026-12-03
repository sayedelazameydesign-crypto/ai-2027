# CELIA Model Intelligence & Trust — review supplement

**2026-12-03 · local review package, not phase-two completion or live HF integration.**

## 1. GitHub / workspace distinction

A fresh read-only GitHub inspection agrees with the independent user review:

- `main`: `4048b3af305da42169dc17f2baed1f39a36ea613`, committed
  `2026-12-02T15:39:15Z` (Git commit local timezone shows 17:39:15 +02:00).
- Open PRs: **#250** (`arena/d6f831a0-ai-2027`) and **#251**
  (`arena/e404f94c-ai-2027`), both targeting main. Neither is this HF slice.
- Local active branch: `arena/55bbadd7-ai-2027`; local HEAD is the same base SHA.
  **It identifies the base, not the new implementation.** All additions are
  uncommitted/unpushed. No report or new implementation can be reviewed by that
  SHA alone. Readable diffs, exact-byte hashes and original evidence accompany
  this supplement instead. No commit, push, PR, merge or main modification.
- GitHub Actions runs `47062348079` and `47018361185` report success for the
  base HEAD. They **do not verify the uncommitted HF/trust additions**.

The original report remains byte-for-byte unchanged:
`docs/evidence/reports/2026-12-03-hub-intelligence-verification.json`, SHA-256
`d4fc5520755c97a6d43cb814140c85545b13240b6212c0d772acdecc9c96d6d1`.
Its 1627 + 37 / 92.56% result is historical agent-observed local evidence, not an
independent reviewer attestation. This supplement records a new local run; the
reviewer must rerun the supplied tests to accept or reject either claim.

## 2. Archive review, not code reuse

Both paths the reviewer identified exist in the frozen archive:

| Path | Observed design | License / decision |
| --- | --- | --- |
| `projects/WEB/app/providers/huggingface_provider.py` | aiohttp-based inference provider, configurable endpoint/default model list, simulated streaming comments | `projects/WEB/LICENSE` is proprietary, with modification/copy/redistribution/commercial-use restrictions. No copying, importing, execution or modification. No legal clearance inferred from repository ownership. |
| `projects/new.pro/lib/ai/providers/huggingface.ts` | Bearer-token inference POST, SSE parsing, fallback between endpoints | `projects/new.pro/LICENSE` states MIT; any future actual code reuse must retain notices and undergo dependency/security review. No code copied, imported, executed or modified in this slice. |

These are inference adapters, not the metadata-only trust boundary we are adding.
Comments claiming free inference, endpoint availability or prior live verification
are historical source assertions, not current runtime/account/billing evidence.
No request was sent to any archived endpoint; archive bytes remain unchanged.

## 3. Additional implementation (additive; existing store preserved)

New `python-2027/src/ai2027_protocol/hub_trust_review.py` compares **two explicit
validated observations from the same repository**. Inputs may be loaded from the
existing `HubCandidateStore`; it does not replace or migrate that database.

- Comparison binds both observation digests and revisions. Backdated input and
  different repositories are rejected instead of producing a misleading delta.
- Same-pin metadata changes produce `SAME_PIN_METADATA_CHANGED`. A change only
  in response bytes gives `SAME_PIN_RESPONSE_CHANGED`. Identical projections and
  response hashes give `NO_METADATA_CHANGE`; a different pin gives
  `REVISION_CHANGED`. Every result still requires evidence review.
- License-label transitions are `CHANGED`, `UNCHANGED` or `UNKNOWN`; absent
  license on both observations is UNKNOWN, not license clearance. Even CHANGED
  identifies a label difference, not a legal verdict or a full license-text diff.
- Added/removed file-extension risk flags are metadata observations, not scan
  results. Removing a .bin/.py label never certifies security.
- Order-only file/tag changes do not become semantic deltas; raw response changes
  remain visible. Observation timestamps can change digests without changing
  reported content. Model weights/file hashes are not measured here.
- Candidate history stores each changed observation separately, retaining the
  baseline. There is no automatic poller, trusted clock, signature verification,
  external evidence verifier, admission authority, memory write or router hook.
- Hub metadata may legitimately change outside pinned model files. An API-reported
  SHA plus raw response digest does **not** prove signed origin or model-file
  integrity. A same-pin alert requests investigation, not a tampering accusation.

## 4. Six additional acceptance areas — concrete tests

All are in `python-2027/tests/test_hub_trust_review.py`. Test cases are synthetic
and offline except real local process/filesystem/SQLite boundaries.

| Requested area | Test(s) | Observed result / exact boundary |
| --- | --- | --- |
| T01 Metadata Integrity | `test_metadata_integrity_same_pin_records_new_observation_not_overwrite`, `test_metadata_response_change_is_not_a_file_tampering_verdict` | Same SHA/changed metadata gets a new digest/row, baseline readback unchanged, explicit delta. Does not detect edits never observed or prove remote file integrity. Existing tamper-rehash tests also retained. |
| T02 License Drift | `test_license_drift_across_revisions_never_approves` (5 cases) | Known→known, known→unknown, unknown→known, unknown→unknown and unchanged labels classified; both revisions retained, no approval. No actual legal text downloaded. |
| T03 Malicious Metadata | `test_malicious_description_is_discarded_not_executed_or_followed` | Hostile description/card instructions/links/approval/provider fields are discarded; one mock request, no marker file, no hostile text in persisted JSON, candidate quarantined. No LLM prompt execution or universal prompt-injection security claim. |
| T04 Network Isolation | `test_disabled_gateway_does_not_even_construct_an_http_client`, `test_redirect_never_sends_a_second_request` (4 destinations) | Disabled gateway fails before HTTP client construction; enabled mock transport gets one request only, rejects 307 even for same-host redirect, deceptive suffix-host/loopback/foreign-host links not followed. These prove code paths, not OS-level egress firewall or live TLS behavior. |
| T05 Crash Recovery | `test_sigkill_during_record_recovers_sqlite` (2 phases) | Real child interpreter enters actual `store.record`; test connection subclass pauses just after INSERT with open transaction, or after commit before readback. Parent sends actual SIGKILL. Reopen returns `PRAGMA integrity_check=ok`, old row preserved, new row absent/present according to commit; further record/readback succeeds. POSIX-specific, not power-loss/disk-failure/cloud restore proof. |
| T06 Admission Bypass | `test_complete_metadata_cannot_auto_enroll_into_router` | Complete/forged approval metadata cannot create provider fields or change QUARANTINED; strict schema rejects routing/approval forgeries. Real FreeFirstRouter with explicitly simulated offline fallback keeps the same provider list and routes only to it after store/compare/gap calls. Candidate does not satisfy AIProvider protocol. Does not defend a privileged Python caller replacing router providers or using validation-bypass APIs. |

Two additional checks cover security-flag deltas and invalid comparisons/report
forgery. Total **18 new parameterized cases**, **72 HF/trust cases** including the
original 54. No old pinned source, tests or report bytes were edited.

### Crash test reproducibility / limitations

The child uses a test-only sqlite3.Connection subclass, not a mocked database or
modified production writer. A pipe readiness barrier makes the kill deterministic;
the parent kills/reaps the child even on assertion failure. No reliance on arbitrary
sleep races. Both rollback-before-commit and committed-before-readback ambiguity
are exercised. Retry uses existing digest/idempotency and readback. No runtime
claim beyond this local Linux/Python/SQLite boundary; hostile SQLite schema,
hardlinks, TOCTOU, distributed writer audit and multi-tenant protection remain out
of scope as previously disclosed.

## 5. Proposed next stage: one trust layer, no replacement engines

The requested **CELIA MODEL INTELLIGENCE & TRUST ENGINE** is the direction of the
next bounded integration, not a newly deployed service or a second router/memory.
Do not begin model downloads merely because discovery works.

| Requested capability | Now | Next independent acceptance gate |
| --- | --- | --- |
| Discover models and updates | Default-off metadata model search/pinned inspection, explicit local observation comparison | Authorized bounded live metadata receipt, stale/rate-limit/error behavior, explicit revision scheduling; no download |
| Discover datasets | NOT_IMPLEMENTED | Separate typed metadata-only dataset adapter; pinned identity, source/license/privacy limits and fixtures before live access; no row loading |
| Model relationships | NOT_IMPLEMENTED | Revisioned, sourced relations using existing graph/provenance modules; declared vs verified and UNKNOWN edges; no graph database replacement |
| Monitor licenses | Label-drift comparison only | Full use-case-specific terms evidence with verifier/expiry/conflicts; label is not legal authorization |
| Analyze security changes | Added/removed metadata risk flags only | Independent isolated scan/code-review receipts bound to file hashes; no executing model-repo scripts |
| Compare models | Same-model observation deltas only, not quality ranking | Existing benchmark/scoring oracles, matched versioned task/dataset/runtime/resource conditions; no fabricated quality/Arabic scores |
| Link evaluation to CELIA memory | NOT_IMPLEMENTED | Independently verified evidence admission via existing memory gate, provenance, inspect/correct/delete; no storing every card or self-asserted benchmark |
| Evidence-based admission decisions | Always-denying gap report only; no independent evidence collector/verifier | Reuse existing proof/human approval/permission primitives, bind target+revision+hashes+purpose+cost+expiry+revocation; approval still not execution authority |

No endpoint, tool registration, migration, model activation, live HF/MCP credential,
external write or automatic admission is authorized or introduced by this roadmap.
Router/BudgetGuard/catalog and the current candidate store remain authoritative in
their own scopes. Human review of the kit precedes live-provider work.

## 6. Results and review artifacts

New whole-tree gate: **1645 passed + 37 subtests**, **92.62%** coverage;
Ruff lint/format and strict mypy passed. Includes all **18** new cases, not 18
extra on top of that total. Two existing dependency deprecation warnings remain.
New comparison module reports 100% local test coverage, not 100% security proof.
No new workflow/CI run was created. Local environment Python 3.11.2; CI Python
3.13/3.14 results for these bytes are NOT_RUN.

- [Original HF report](evidence/reports/2026-12-03-hub-intelligence-verification.json)
- [Supplemental trust review report](evidence/reports/2026-12-03-model-trust-review-verification.json)
- Review kit: `deliverables/celia-model-trust-review-2026-12-03.zip`, with standard
  Git diffs including otherwise-untracked files, copied evidence JSON, manifest,
  independent stdlib payload verifier, reproduction commands and explicit scope.
- Separate prior-local-Python prerequisites patch preserves full-suite count
  reproducibility without calling CSIE/work contracts HF implementation. Applying
  only the HF/trust patches suffices for the 72 targeted tests, but not the full
  1645-test aggregate. Broader local doc changes and archive code are not exported.

Hashes bind supplied bytes; they do not authenticate the author or substitute for
reviewer execution. The kit does not include environments, tokens, model files,
SQLite runtime databases, .git internals or logs beyond documented test output.
No original report pins were rewritten; supplemental evidence is additive.
