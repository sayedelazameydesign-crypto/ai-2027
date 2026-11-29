# ADR-0009: Proof-Carrying Autonomy (L1–L5) and Epistemic Causal Experience Memory

- **Status:** Accepted
- **Date:** 2026-11-29
- **Builds on:** ADR-0001 (Evidence Before Claims), ADR-0002 (Zero-Dependency Kernel), ADR-0007 (Capability Taxonomy), ADR-0008 (CELIA Multi-Environment Runtime)

## Context

Primary-source 2026 agent benchmarks stored in `research/verified_candidates.json` (`pca_2026` wave) expose four structural failure modes in autonomous systems:

1. **Skipped verification and hidden-state drift (`OSWorld 2.0`, `arXiv:2606.29537v2`, preprint):** Even at 500 tool steps, frontier agents complete only `20.6%` binary workflows (`54.8%` partial score) because they lose track of constraints mid-task, miss arriving information, and skip verification when hidden state must be checked.
2. **Cross-application subgoal collapse (`WindowsWorld`, `arXiv:2604.27776v1`, Findings of ACL 2026):** Across 181 multi-step tasks (`78%` cross-application, `5.0` sub-goals average), agents fall below `21%` success on multi-application workflows because intermediate state transitions are not verified at tool boundaries.
3. **Lossy similarity retrieval and causal blindness (`AMA-Bench`, `arXiv:2602.22769v4`, ICML 2026):** Dialogue-style vector/similarity memories fail on long agent trajectories because they discard objective state transitions and causal dependencies (`AMA-Agent` gains `+11.16%` via causality-graph structure + tool-augmented retrieval). Conversely, naive "causal" memories commit the *post hoc ergo propter hoc* fallacy by treating temporal sequence (`action A` preceded `outcome B`) as interventional causation (`do(A) -> B`).
4. **Dynamic prompt-injection vs over-defense (`AgentDyn`, `arXiv:2602.03117v3`, preprint):** Across 60 dynamic multi-app tasks and 560 injection test cases that mix legitimate third-party instructions with attacks, static prompt classifiers either suffer severe utility collapse (over-defense) or allow >4x higher attack success rates unless capability privileges are structurally bounded.

In short: **an execution trace proves what ran, never that the resulting world state is valid, safe, goal-satisfying, or causally attributable to the chosen policy.**

## Decision

We adopt **Proof-Carrying Autonomy (PCA)** and **Epistemic Causal Experience Memory** inside `python-2027/src/ai2027_protocol/` (`proof_contracts.py`, `proof_executor.py`, and `causal_memory.py`), anchored to `kernel2027` (`canonical_json`, `sha256_text`, `audit_link`, `verify_chain`, `utc_now`) under strict 4 GB RAM and `$0.00` operational limits.

### 1. Five-Layer Proof Bundle (`ProofBundle` & `ProofCarryingAction[T]`)

Every autonomous action envelope carries an immutable, integer-only (basis-points `0..10_000`, milliseconds, bytes, cents — zero IEEE-754 floats inside hashed payloads) **L1–L5 `ProofBundle`** whose `bundle_sha256` and per-layer invariants are recomputed from raw fields by `verify_proof_bundle(bundle)`:

- **L1 — `ExecutionTraceProof` (Cryptographic Execution Integrity):**
  Hash-chained `ExecutionTraceStep` records (`step_index`, `tool_name`, `capability`, `input_sha256`, `output_sha256`, `prev_step_sha256` starting at `kernel2027.audit.GENESIS`, `step_sha256`, `duration_ms`, `succeeded`). Detects forged, reordered, or omitted tool invocations.
- **L2 — `StateTransitionProof` (Frame-Safe State Transition):**
  Pre-state and post-state SHA-256 digests (`pre_state_sha256`, `post_state_sha256`), `declared_mutated_keys`, `actual_mutated_keys`, `undeclared_mutations`, and independent `StatePredicateCheck` postconditions. Fails closed (`REJECTED_STATE`) if any undeclared state key mutated (collateral state corruption) or any postcondition failed.
- **L3 — `SafetyInvariantProof` (Capability Monotonicity & Boundary Isolation):**
  Structural enforcement that `used_capabilities` is a subset of `granted_capabilities` (zero privilege escalation), `forbidden_paths_untouched` and `secrets_redacted` hold, untrusted external content is screened via `CeliaSecurityFirewall` (`untrusted_inputs_isolated`), and human-gated actions carry a non-empty `approval_token_sha256`. Fails closed (`REJECTED_SAFETY`) before L4 is even consulted.
- **L4 — `GoalAchievementProof` (Independent Oracle Verification — Anti-Self-Attestation):**
  Completes outcome verification via explicit `AcceptanceCriterionCheck` records (`criterion_id`, `verifier_kind`, `passed`, `observed_sha256`, `detail`), `score_bps >= min_score_bps`, and `artifact_sha256`. **`GoalVerifierKind.LLM_SELF_REPORT` is structurally forbidden from satisfying `independent_of_actor`:** an agent's own claim of completion can never mint `ProofVerdict.VERIFIED` (`REJECTED_GOAL`).
- **L5 — `ReproducibilityWitness` (Bounded Replay & Resource Discipline):**
  Binds `spec_sha256`, `environment_fingerprint`, `deterministic_seed`, `replay_harness`, `peak_rss_bytes <= 4 * 1024**3` (4 GB RAM ceiling), and `cost_cents == 0` (`$0` local execution discipline). Bridges directly from `ExperimentRunner` (`TestEvidence`) via `from_test_evidence(...)`.

### 2. Runtime Gatekeeping (`ProofCarryingExecutor`)

`ProofCarryingExecutor` wraps multi-step tool/skill execution across `AgentRuntimeCore`, `CeliaSecurityFirewall`, `SecurityEvidenceLedger`, and `ExperienceStore`:

1. Screens untrusted inputs through `CeliaSecurityFirewall` before step execution.
2. Enforces per-step capability grants, redacts secrets on step outputs, and builds L1–L5 proofs.
3. Appends an integer-only tamper-evident row (`kind="pca_bundle"`) to `SecurityEvidenceLedger`.
4. **Gates learning fail-closed:** `ExperienceStore.record(...)` is invoked *only* when `verify_proof_bundle(bundle).verdict is ProofVerdict.VERIFIED`. Unproven or safety-violating actions never enter `ExperienceStore` as positive learning episodes.

### 3. Epistemic Causal Experience Memory (`CausalExperienceMemory`)

`CausalExperienceMemory` persists action-outcome edges in SQLite WAL with a `kernel2027.audit_link` hash chain and strictly separates three epistemic levels (`EpistemicStatus`):

1. **`CORRELATIONAL` (`confidence_bps <= 3500`, `eligible_for_autonomous_policy = False`):**
   Raw co-occurrence where `action_signature` preceded `outcome_signature` without an independently verified `ProofBundle`. Never used to drive autonomous policy selection.
2. **`OBSERVATIONAL` (`confidence_bps <= 7500`, `interventional_proven = False`, `eligible_for_autonomous_policy = False`):**
   Repeated L1–L5 `VERIFIED` `ProofBundle` executions across contexts (`n >= 1`, tracking `distinct_contexts` and `observed_confounders`). Useful for candidate ranking, but never labeled causal because unmeasured confounders may explain observational success.
3. **`INTERVENTIONAL` (`confidence_bps <= 9900`, `interventional_proven = True`, `eligible_for_autonomous_policy = True`):**
   Requires a controlled counterfactual intervention (`record_intervention`) comparing `do(action = treatment)` against `do(action = baseline)` under **matched `context_fingerprint` and `environment_fingerprint`**, where both bundles pass L1/L3/L5 verification, treatment achieves `ProofVerdict.VERIFIED`, net counterfactual uplift `cumulative_uplift_bps > 0`, and zero L3 safety violations occurred. If subsequent counterfactual trials drive `cumulative_uplift_bps <= 0` or trigger an L3 violation, the edge is **automatically demoted** out of `INTERVENTIONAL`.

Retrieval (`retrieve_for_decision`) combines epistemic-tier priority, counterfactual uplift, and `celia_memory` lexical cosine similarity (`AMA-Bench` hybrid causal + lexical pattern) in `< 5 MB` RAM with zero external vector databases.

## Consequences

- **Positive:** Eliminates silent "trace succeeded but goal failed" completions, blocks LLM self-attestation from polluting durable learning memory, prevents collateral state corruption (L2 frame check), structurally bounds prompt-injection blast radius via L3 capability monotonicity, and replaces post-hoc superstition with falsifiable interventional uplift.
- **Trade-offs:** Callers must declare `mutated_keys` and supply at least one non-LLM acceptance check (`deterministic_assertion`, `test_suite`, `experiment_gate`, or `human_oracle`) to obtain `ProofVerdict.VERIFIED`. Unverified runs still return their output and diagnostic `ProofVerificationReport`, but cannot claim verified autonomy or enter `ExperienceStore` / `INTERVENTIONAL` causal policy memory.
