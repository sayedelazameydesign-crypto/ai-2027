# ADR-0014 — Studio external persistence and recovery acceptance

Date: 2026-11-30
Status: Proposed design only; NOT implementation, migration or deployment approval.
Scope: Single-owner, zero-spend MVP on Render Free + Supabase Free.

## 1. Decision boundary

Prepare an isolated persistence design before touching runtime code. Keep the
current branch, `arena/815d11c4-ai-2027`; do not create another branch or modify
`main`. This ADR changes documentation only. All names and contracts below are
proposals, not installed capabilities. No SQL in this document is an instruction
to execute against the connected project.

Implementation requires explicit approval after account evidence, complete
storage inventory and security review. Migration and public deployment require
separate authorization. Never push configuration that might trigger an existing
Render auto-deploy before inspecting that linkage and obtaining approval.

Render compute is disposable. PostgreSQL is authoritative for committed Studio
state; private object storage is authoritative for committed file bytes. A task,
approval, file and audit chain constitute one recovery acceptance unit. A healthy
database, an uploaded object, or a successful deploy alone is insufficient.

Non-goals: production/24x7 guarantees, paid disks, upgrades, cards (including
verification), new domains, live LLM activation, public signup, rewritten auth,
changes to existing webhooks, or replacing the kernel/router/policy authority.

## 2. Evidence baseline and limits

The read-only audit on 2026-11-30 observed local default `.ai2027_studio`:
6 files / 135,272 bytes, including 4 SQLite databases / 114,688 bytes and two
telemetry JSONL files. All nine existing user tables had zero rows; immutable
read-only `quick_check` passed for each database, with unchanged file hashes.
No session JSON, approval file or session ledger was found there. This is NOT an
inventory of every historical host, custom path or user data source.

The connected Supabase project `ai-2027-24x7` had 13 existing public tables,
RLS enabled with no policies on those tables, two active webhook functions, and
zero storage buckets/objects. These are existing integrations, not Studio
persistence. Do not reuse or alter their tables, policies, functions or grants.
RLS enabled does not prove access works, nor that privileged roles are contained.

Account Free-plan/no-card evidence remains missing. Official general pricing is
not account evidence. Supabase connector data did not expose billing proof;
Render connector inspection was unavailable. No fresh account check is claimed
by this ADR. Prior synthetic backup/container tests do not prove this design.

## 3. Ordered acceptance gates

| Gate | Required evidence | Current status |
| --- | --- | --- |
| G1 Accounts | Redacted account-side plan, payment-method and add-on settings for both providers; Free, no card, no paid dependency or automatic upgrade | BLOCKED: missing |
| G2 Inventory | Operator-confirmed source roots plus every reachable read/write path classified; unknown paths block cutover | PARTIAL: default local audit only |
| G3 Design/security | Approved schema, contract, operation/role grants, object policies, dependency choice and independent backup destination | PROPOSED here; unresolved items below |
| G4 Implementation | Explicit approval; branch-only changes; hermetic tests, typing/lint/security gates; no main change | NOT STARTED |
| G5 Persistence/recovery | Authorized isolated live test and independent restore; later Render restart/redeploy HTTP evidence | NOT STARTED |

Free-tier sleep, pause and quota exhaustion are accepted availability limits,
not durability guarantees. Never supply a card to pass a gate. If a required
restricted role, bucket, connection path or backup cannot work without payment,
stop and report the blocker rather than weakening isolation.

## 4. Storage/read/write inventory contract

All paths below are relative to the configured Studio root unless stated.
Before implementation, produce a machine-readable inventory with component,
resolved source root, reader, writer, durability class, retention, restore rule,
and owning adapter. Inspect environment overrides and alternate CLI/working
roots without printing secrets. Static discovery must be complemented by a
later authorized runtime write trace; this list is not completeness evidence.

| Current source / entry points | Proposed authority / treatment |
| --- | --- |
| `sessions/<id>/session.json`; `session_store.py`, `agent.py`, Studio routes | `studio_mvp.sessions`; local copy is a rebuildable cache |
| `approvals.json`; `bridges.py`, agent/approval routes | `studio_mvp.approvals`; atomic durable decision before any approved external action |
| `leases.db`; `session_store.py`, `lease.py` | `studio_mvp.session_leases`; enforced fencing on every mutation, never restored as active leases |
| `memory.db`: `memories`, `admission_log`; memory bridge | Same logical tables in `studio_mvp`; preserve evidence admission and deterministic retrieval |
| `celia_memory.sqlite3`: `rag_chunks`, `rag_index_runs`, `academy_knowledge`; Celia/academy modules | Corresponding isolated tables; preserve evidence, source references and index versions; some tables are lazily created |
| `research.sqlite3`: `research_papers`, `research_identifiers`, `research_source_checks`, `research_audit`, `research_experiment_results` | Corresponding isolated tables; research decisions and audit append share one transaction |
| `security_evidence.sqlite3`: `security_evidence_chain` | Isolated append-only chain, serialized head updates; unchanged canonical payload bytes |
| `sessions/<id>/ledger.jsonl`; kernel bridge, Studio summary | Immutable object versions plus `ledger_checkpoints` metadata; preserve original byte stream and chain rules |
| `sessions/<id>/sandbox/**`; kernel/tools and artifact route | Private immutable objects with `artifacts` metadata; safe-path local materialization only |
| `telemetry/**`; observability sinks | Bounded operational logs may be ephemeral with explicit retention; security/task evidence must instead enter durable audit/checkpoints |
| Cancel events, SSE subscribers, in-flight work | Process-local; interrupted task becomes interrupted/needs review, never silently resumes side effects |
| Google browser session/tombstones; `browser_sessions.py` | Volatile by design; restart invalidates login, then owner re-authenticates through maintained integration |
| OAuth/provider secrets and deployment auth config | Secret configuration only; no artifacts, database exports, Git, browser bundle or logs |
| Alternate roots, tool-created files, uploads, workspace edits, temporary downloads | Must be inventoried; classify as verified durable artifact, explicit external mutation, or disposable scratch; unknown classification blocks G2 |

Repository source/workspace edits are not automatically durable artifacts.
An enabled tool that writes a required output outside the upload/checkpoint
boundary must be adapted or denied in external-storage mode. No local SQLite,
JSON or ledger fallback may silently become authoritative after a network error.

## 5. Proposed isolated schema

Create a new non-API-exposed schema named `studio_mvp` only after approval.
Explicitly qualify every query. Do not expose this schema through PostgREST.
Schema owner/migrator and runtime roles are distinct. The browser sees only the
existing same-origin protected Python API, not database or Storage credentials.

This is a logical schema, NOT executable or column-complete migration SQL.
The implementation review must supply versioned DDL mapping every source column,
constraint, index, identifier, timestamp and serialization rule. Reject lossy
casts and unknown schema versions. Use UTC timestamps for new metadata, exact
stored bytes/text for legacy hashed evidence, and no new floating-point evidence.

| Table | Key columns and constraints |
| --- | --- |
| `schema_versions` | version PK, migration checksum, applied timestamp; runtime read-only |
| `sessions` | session_id text PK with current ID validation, state_json jsonb, original_state_bytes bytea for import provenance, revision bigint > 0, status, created_at, updated_at |
| `approvals` | action_id text PK, session_id FK, proposal_json jsonb, decision/status, decision timestamp, revision; allowed transitions match current kernel policy; no implicit approval |
| `session_leases` | session_id PK/FK, holder_id, fencing_token bigint, expires_at; DB-clock expiry; token strictly increases on acquisition and is never reused |
| `artifacts` | artifact_id PK, session_id FK, logical_path, version, object_key UNIQUE, sha256 lowercase 64-hex, size_bytes bigint >= 0, media_type, status; UNIQUE(session_id, logical_path, version); only committed rows downloadable |
| `ledger_checkpoints` | session_id FK, sequence, immutable object_key UNIQUE, byte_count, sha256, chain_head, fencing_token; PK(session_id, sequence); immutable committed checkpoints |
| `operation_commits` | operation_id PK/idempotency key, session_id FK, request_digest, resulting_revision, artifact/checkpoint references, committed_at; reject same key with different request |
| `backup_runs` | backup_id PK, consistent export boundary, manifest_digest, verification/restore status; no credentials or decryption keys |
| Existing logical domain tables | `memories`, `admission_log`, `rag_chunks`, `rag_index_runs`, `academy_knowledge`, `research_papers`, `research_identifiers`, `research_source_checks`, `research_audit`, `research_experiment_results`, `security_evidence_chain`; preserve source keys, relationships, ordering, payload text and chain digests; isolate all in `studio_mvp` |

Session JSON may describe a task; no separate task authority is invented.
Committed artifact metadata must agree with session artifact references in the
same transaction. Domain audit chains require row locks on an explicit chain
head (including the empty-chain case) to prevent two first writers forking it.
Runtime grants must prevent audit/checkpoint update or deletion. Application
validation alone is insufficient for append-only claims.

## 6. Roles, RLS and credentials

Proposed operation matrix, subject to a live denied-access test BEFORE binding
the real application:

| Principal | Allowed operations | Explicitly denied |
| --- | --- | --- |
| Browser / unauthenticated caller | Protected same-origin routes only after owner auth; no direct storage access | DB credentials, Storage credentials, `service_role`, anonymous/private object reads |
| `studio_runtime` DB login | Only required reads/writes in `studio_mvp`; append-only audit inserts; lease operations; no schema ownership | Existing public tables, DDL, role management, audit rewrite, bypass-RLS |
| Offline migrator/operator | Reviewed DDL/import/export on Studio schema only; temporary operator configuration | Unrelated service changes; runtime deployment with owner credentials |
| Dedicated storage machine principal | Private Studio bucket/prefix object insert and read only; cleanup handled separately | Other buckets, public ACL, overwrite of immutable objects, broad project access |
| Backup reader / isolated restore operator | Studio export and referenced object reads; restore into disposable isolated target | Overwriting the live schema or pruning production objects |

For `studio_mvp`, use explicit grants and RLS policies addressed to the runtime
role, with owner scoping and write checks; runtime must not own tables or have
`BYPASSRLS`. Revoke default PUBLIC access and use a fixed safe search path.
Enumerate actual effective privileges, role membership and default privileges;
RLS does not replace GRANT checks. Migration tests must prove existing tables,
grants, functions and webhook behavior remain unchanged.

Storage credential mechanism is a G3 blocking decision, not solved by the table
above. First validate a narrowly scoped machine identity supported by the Free
account: for example an operator-created, non-public-signup Auth machine user,
with a maintained token lifecycle and bucket policies tied to its exact subject.
That identity is NOT a second human Studio user and does not replace Google
owner authentication. Its feasibility and operator approval remain unverified.
If used, policies on `storage.objects` restrict bucket, subject and prefix for
SELECT/INSERT; deny other operations. No signed URL is needed: Python streams
bytes after owner authorization and verifies the stored digest.

Do NOT silently substitute `service_role` or a project-wide S3 key if scoping
fails. `service_role` bypasses RLS and can affect existing integrations; keeping
it server-side is necessary but not sufficient isolation. Such a substitution
requires a separate explicit security decision and is not authorized here.
No credentials, token responses or auth headers may appear in reports/logs.

## 7. Storage contract and commit ordering

Proposed protocol-layer interfaces (names illustrative):

- `SessionRepository`: create/read/list, compare-and-swap save with expected
  revision and fencing token; durable approval transitions with audit evidence.
- `LeaseRepository`: acquire/renew/release using DB time and conditional writes;
  reject expired or stale tokens even while an old process still runs.
- `ArtifactRepository`: stage immutable bytes, independent read-back verification,
  publish metadata/checkpoint transaction, verified streaming read.
- `EvidenceRepository`: append and verify existing domain chains; import and
  materialize byte-identical kernel ledger checkpoints.
- `DomainRepositories`: preserve memory, RAG, academy and research behavior and
  evidence gates without a second policy engine or ad-hoc JSON-only replacement.
- `BackupExporter` / `RestoreVerifier`: consistent quiesced export and isolated
  restore; verifier does not reuse writer/hash acceptance code paths.

No new third-party imports in kernel, memory or deployment layers. PostgreSQL
adapters belong in `python-2027`; proposed driver is `psycopg` with a small bounded
pool, but version, binary packaging, license, TLS certificate verification,
Free-account connection/pooler compatibility and memory budget must be reviewed
before dependency approval. No dependency is added by this ADR. Keep the stdlib
memory implementation untouched and supply an evidence-equivalent bridge.
Use existing `httpx` for Storage transport if its maintained auth lifecycle can
be satisfied; do not invent JWT signing/authentication code to avoid a dependency.

Object key proposal:
`v1/<installation_id>/sessions/<session_id>/<artifact_id>/<sha256>`.
Use the same namespace with distinct IDs for immutable ledger checkpoints.
User filenames are metadata, never unvalidated key/path components. Bucket name
`studio-mvp-private` is proposed; it must remain private. No public or frontend
Storage endpoint credentials. Local sandbox paths use the existing safe resolver;
reject traversal, symlinks and outputs escaping the session before upload.

Commit sequence for an acknowledged durable operation:

1. Authenticate owner, validate proposal/policy, acquire enforced lease and read
   expected session revision. Do not execute an uncommitted approval.
2. Materialize verified previous checkpoint into fresh disposable scratch. Let
   existing kernel/tool code produce output and its native ledger locally.
3. Hash output bytes, upload immutable objects without overwrite, then read back
   independently and compare SHA-256 and byte counts. Verify full ledger chain.
4. In one DB transaction recheck lease/token/revision and atomically record
   session state, approval transition where applicable, artifact references,
   ledger checkpoint and idempotency record. Failure rolls back all DB writes.
5. Only after commit, acknowledge durable completion through HTTP/SSE. A client
   disconnect is not evidence of rollback; retry resolves the idempotency key.

Object upload and SQL cannot be one distributed transaction. Crash after upload
but before SQL leaves an unreferenced private object, NOT a completed artifact.
Cleanup is separately authorized, delayed, and excludes objects referenced by
live metadata or any retained backup. Crash after commit is resolved by reading
the commit record. No path reports success when a required upload/check fails.

Kernel ledger local writes are scratch until externally checkpointed. Approval
must be durably committed BEFORE any external side effect; if the existing
kernel/bridge cannot provide that boundary without bypassing policy, block the
tool pending an approved integration change. In-flight external effects are not
made exactly-once by database transactions: interruption marks them uncertain
and requires reconciliation/human review, never blind automatic replay.

## 8. Migration and rollback plan (not authorized to run)

1. Confirm all source roots, versions, ownership and counts; scan required files
   without exposing contents. Quiesce all writers before consistent capture.
2. Make an independent source backup with hashes BEFORE importing anything.
   For SQLite use a supported consistent backup method (including WAL handling),
   never copy a running DB file alone. Keep sources unchanged.
3. Import into an isolated target, preserving IDs, integer ordering, original
   chain payload text, timestamps, approvals and all domain fields. Populate
   sequences above imported maxima. Upload and verify every referenced file.
4. Compare table counts, exact key sets, normalized field digests, raw ledger
   bytes, object size/hash and complete chain verification. Test nonempty,
   cross-linked fixtures even if observed local source tables remain empty.
5. Produce a signed-off reconciliation manifest and independent restore result.
   Only then authorize cutover. Unknown/orphan source files require explicit
   classification; never silently skip them.
6. Retain read-only source backup. Rollback before new writes can return to the
   verified source. After new writes, stop and reconcile/export first; switching
   code is NOT a data rollback and must not discard new remote data.

## 9. Independent backup and actual restore

Destination is undecided and blocks G3. It must be a verified no-card/no-spend
operator-controlled location outside Render ephemeral storage AND outside the
Supabase project/account failure domain, such as an encrypted operator download
on independently retained local media. An on-screen download link or a second
bucket in the same project does not prove independent retention. No connected
private drive is accessed or selected implicitly.

MVP uses a maintenance window: deny new mutations, drain writers, fence remaining
leases, then export one consistent PostgreSQL snapshot and all referenced
immutable objects. Capture schema, schema version, Studio data, constraints and
sequence positions plus the matching object/checkpoint inventory. Use reviewed
PostgreSQL export tooling; no cluster-wide roles or unrelated schema export.
Keep the maintenance boundary until the manifest is finalized. Resume only after
recording outcome; interrupted backups are incomplete, never restore candidates.

Manifest: backup ID/time, source version, snapshot boundary, export digest,
per-table row counts and logical digests, every object key/size/SHA-256, chain
heads, and tool versions. Encrypt outside Git, verify encryption/readback, and
keep the key separately under operator control. Do not export application
secrets, browser sessions or active lease ownership. Proposed retention: two
verified generations, with no deletion until operator approval and quota review.
No automated backup claim is made without scheduling/independence evidence.

Restore into an empty isolated DB/schema and private bucket, never live tables.
Disable effects/providers and rotate installation namespace as appropriate.
Restore metadata and objects, reset runtime leases, mark running tasks interrupted,
verify every file independently and all native evidence chains, then re-authenticate
as owner and retrieve the restored task/approval/file through the protected API.
A second verifier must report mismatches as failures. Record measured restore
time and last recoverable commit; no RPO/RTO guarantee is assumed. Logical restore
proof must not rely on the original Supabase bucket still being accessible.

## 10. Required tests and evidence

All tests below are planned, NOT passed. Hermetic tests do not count as provider
or Render continuity evidence.

| Layer | Required cases / pass rule |
| --- | --- |
| Contract/unit | Local/remote adapters obey same behavior; revision conflict, invalid approval, stale lease, duplicate request, malformed path, checksum mismatch, interrupted upload, exhausted quota and unavailable DB all fail closed |
| Transactions | Crash at each upload/verify/SQL/ack boundary; no completed row references absent bytes; retry returns one committed operation; concurrent chain-head and lease writes cannot fork/reuse fencing tokens |
| Permissions | Anonymous, ordinary API roles, wrong storage subject, wrong prefix and runtime cross-schema access denied; positive least-privilege operations succeed; no secrets in bundle/logs/errors |
| Migration | Nonempty fixtures for every source table, JSON, approval and ledger format; field/key/count reconciliation, chain preservation and unknown-version rejection; untouched source hashes |
| Independent restore | Restore encrypted retained export plus bytes into empty isolated target with original access disabled; inspect all counts/keys/digests/chains; deliberately corrupt/remove bytes and demonstrate failure |
| Runtime | One Python service serves built Workspace UI/API/SSE/cancel on same origin and `PORT`; measured build/start/request memory fits actual Free limits; existing auth/budget/typing/lint/import tests remain intact |

Mandatory end-to-end sequence after authorization:

1. Create a task/session and an authentic policy-valid approval through the API;
   persist the decision and evidence (not a fabricated bypass).
2. Produce a nonempty artifact, upload its content and native ledger checkpoint.
3. Commit object reference and SHA-256 with session/approval state; re-read.
4. Stop service, discard ALL local work/cache/DB files and process memory; start
   a fresh instance using external storage only. Later repeat by actual Render
   restart and redeploy, with authorization. A fresh directory alone is not
   evidence of a Render restart.
5. Confirm old browser session denied; re-login as owner. Retrieve the same task,
   approval and bytes through protected API; compare IDs/revisions, SHA-256 and
   ledger chain; do not replay external actions.
6. Restore the same accepted state from independent backup into the isolated
   target and repeat retrieval with original storage unavailable.

Evidence bundle must contain commit, schema/tool versions, run ID/UTC times,
redacted service URLs, HTTP status/results (including unauthorized cases),
restart/redeploy identity, before/after digests, DB/object reconciliation,
backup retention/restore evidence and redacted error log. Failures and omitted
checks remain explicit. Never publish task contents, credentials or session cookies.

## 11. Open decisions before implementation approval

- Account-side Free/no-card/no-upgrade proof for BOTH providers and current
  Render auto-deploy linkage; no credentials requested in chat.
- Operator-confirmed source roots, full read/write inventory and telemetry/data
  retention decisions; no claim that the default directory is the only source.
- Reviewable column-complete DDL and source mapping, grants/RLS, negative access
  tests, restricted Storage identity feasibility, and chain-head locking design.
- PostgreSQL driver/transport/dependency review and actual Free memory/connection
  limits; no promise that the prior 1 GB container test fits a 512 MB service.
- Independent encrypted backup destination, key custody, restore target, cadence
  and measured recovery objectives compatible with no card and no spending.
- Explicit approval for branch-only implementation. This ADR does not provide it.

## 12. Alternatives and related decisions

Rejected: deploy unchanged SQLite/local files; treat `DATABASE_URL` as migration;
reuse existing `public.celia_memory`; use a public bucket; rely on RLS enabled
without policies/grants; privileged key as an unreviewed shortcut; treat synthetic
restore as live proof; use a paid persistent disk/card; overwrite existing services.

The local disk bundle in [ADR-0013](0013-preprod-studio-runtime-bundle.md) remains
valid for its own mount-based environment and is not weakened to fit Render.
[ADR-0011](0011-offline-preprod-restore-fixtures.md) describes synthetic fixtures,
not the independent production-data export proposed here.
[ADR-0012](0012-preprod-google-browser-integration.md) remains the maintained
Google/browser boundary; this ADR changes neither authentication policy nor the
zero-budget model gate. Architecture acceptance is not implementation acceptance.
