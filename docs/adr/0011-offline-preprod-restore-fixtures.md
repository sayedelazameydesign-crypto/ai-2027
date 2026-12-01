# ADR-0011 — Offline pre-prod restore fixtures before cloud integration

Date: 2026-11-30 UTC
Status: Accepted for **local synthetic testing only**. No production release.

## Problem

The application stores session JSON, artifacts, a chained ledger and SQLite state.
A successful frontend build does not prove these can be recovered. Copying a
SQLite main file while committed data remains in WAL can silently lose rows.
A periodic upload to object storage also does not make an ephemeral instance a
persistent, transactionally recoverable primary store.

The owner authorized local work without waiting for hosting and requested a
first measured restore report. External resources remain forbidden until billing
prevention is verified. Credential presence is not cost or access evidence.

## Decision

Add four opt-in protocol modules, with no dependency or runtime policy changes:

- `preprod_storage`: a bounded `ObjectStore` protocol, a local implementation and
  an explicitly disabled S3 branch. Both cloud reads and writes always refuse.
  This is not an SDK integration and does not read environment credentials.
- `preprod_snapshot`: snapshot **offline marked fixtures only**, using SQLite's
  backup API rather than blindly copying main/WAL/SHM files. Publish a versioned
  directory bundle only after all fixture files have been copied. Output has
  per-file sizes, kinds and SHA-256 digests and an externally retained manifest
  digest. The marker is an accidental-use guard, not proof of quiescence.
- `preprod_restore`: independently re-read membership, paths, sizes, hashes and
  SQLite integrity without importing the writer's copy/inventory/hash routines.
  Require the retained manifest digest. Restore into private staging, verify
  again and publish only to a destination that does not already exist.
- `preprod_drill`: create synthetic Studio session metadata, two files written
  through the real local kernel and its ledger, plus a SQLite WAL fixture. The
  child SQLite writer commits and exits via `os._exit` without normal closing;
  it is no longer running when the snapshot starts. Delete the source fixture
  after snapshot verification, restore to a fresh directory, and load the
  restored session in a separate Python process. Check SQL rows and the real
  kernel ledger as well as artifact hashes. All generated data is temporary.

`AI2027_PREPROD_STORAGE` must equal `1`. Missing, false and misspelled values
refuse the experiment. No existing HTTP route, SessionStore write path or
provider routing path is switched to these modules. No server is started.

## Safety and boundaries

- The source fixture must already exist and carry the exact fixture marker.
  Only the drill-generated dataset has been tested with stopped writers. Do not
  mark a live Studio directory as a fixture. There is **no integrated global
  maintenance lock, online snapshot or writer drain** in this change.
- All files must be regular, unlinked and bounded. Reject symlinks, hardlinks,
  special files, ambiguous/traversing keys, orphan DB sidecars, extra/missing
  snapshot members and malformed SQLite databases.
- Limits: 16 MiB/object, 64 MiB/snapshot, 10,000 inventory members and bounded
  manifest input. This experiment is not intended for large datasets.
- Staging and output files use owner-only permissions on POSIX. The filesystem
  is assumed owner-controlled, not concurrently mutated by a hostile local
  process. The code is not a race-proof privilege separation boundary.
- An independently retained manifest digest detects changes relative to that
  digest; it is not a signature, encryption, or protection from compromise of
  both the bundle and the retained digest. Snapshots are not encrypted in this
  synthetic-only experiment and must never carry production data.
- There is no cloud adapter, upload, bucket creation, key lookup, OAuth request
  or paid operation. S3/R2/B2 stays BLOCKED even with credentials or a caller-set
  `AI2027_ALLOW_CLOUD_STORAGE=1`. No such bypass is implemented.
- No power-failure durability claim: atomic directory rename is used for local
  publication, but this does not demonstrate directory fsync or disk persistence
  after host/power failure. No cross-host/cloud RPO or RTO is measured.

## Verification

Hermetic tests patch socket connection entry points to refuse network attempts
in the test process. The only child programs are fixed local SQLite seeding and
fresh-session reload programs; no external service client is invoked.

Tests include opt-in refusal, local object semantics, malformed keys, links,
corrupt/missing/extra files, pinned-manifest changes, invalid SQL content,
existing-destination protection, cleanup on copy failure and SQLite timeout,
plus the real-kernel/crashed-WAL/source-loss/reload drill.

The protocol CI runs the same standalone drill and uploads its synthetic JSON
report. This workflow definition was edited locally, not dispatched; a local
result is not represented as a completed GitHub Actions run.

## Deferred work

A maintained Google OIDC gateway with server-side sessions and CSRF, coordinated
live backups, encrypted external retention, hard billing refusal, cloud cold
starts, limits/SSE browser acceptance and live-provider proofs are separate
work. Do not replace them with a mocked green check or infer them from this ADR.
