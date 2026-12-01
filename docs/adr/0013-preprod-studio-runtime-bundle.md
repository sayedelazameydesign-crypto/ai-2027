# ADR-0013 — Isolated, opt-in Studio runtime bundle

Date: 2026-11-30
Status: Implemented; image/Compose/Caddy checked in CI; not hosted acceptance.

## Measured gap

The root Dockerfile runs the legacy read-only live-agent demo, not the current
Python protocol/browser application. The existing VM bundle exposes webhook
paths only. Neither is a deployable Google/browser Studio package. Do not change
those existing services or publish a frontend without its protected backend.

## Decision

Add an independent deployment/studio bundle: a multi-stage Node/Python build
using package-lock.json and uv.lock, and digest-pinned official base images.
Node and uv exist only in build stages. Runtime is unprivileged, one process,
read-only image with a dedicated /data bind mount; app/kernel/memory source is
read-only. The existing archive bridge's core files are copied unchanged only
because current runtime tools use that bridge. No archive source is modified.

Docker Compose (JSON syntax for stdlib-parsable contracts) runs Studio privately
and Caddy as the only public listener. The backend has no published host port.
Caddy terminates fixed-host HTTPS and flushes SSE immediately. No Vite credential
bridge, Docker socket mount, host networking, privileged container or cloud SDK.
The deployment Python helpers are stdlib-only and call existing protocol CLI;
no duplicated authentication, provider router, persistence or backup algorithm.

Google secrets are loaded from an operator-created owner-only JSON file mounted
read-only outside Git, never Docker build args, Compose environment or frontend
variables. Public hostname configuration is separate. Initial runtime accepts no
model/connector credentials and removes inherited provider credentials before
exec, deferring live calls until hosting/storage acceptance. Budget stays zero.
The image is not a sandbox for arbitrary external commands and does not claim a
network allowlist or cloud spending prevention.

A stdlib operator CLI validates paths/permissions/hostname and calls Docker
without a shell. Explicit start/rollback authorization is required. Releases use
local immutable image IDs; rollback switches code only and retains the same data
mount. It never deletes data, prunes images, runs migrations, or claims code
rollback reverses schema changes. Stop is explicit and non-destructive.

## Proof boundaries

Tests distinguish file/command contracts and mock Docker execution from actual
container builds, Compose startup, Caddy validation/TLS and host disk durability.
Where Docker/Caddy are absent, say so. No resource, billing, DNS or OAuth account
is created; no public listener is started by preparing/checking the bundle.
A host's finite storage and independent backups still require operator proof;
container memory/CPU/log limits do not cap host disk or cloud invoices.


## Observed implementation result

[Run 46384479024](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46384479024)
on commit 7bc43c9 completed successfully, including the actual container build,
Compose config validation, network-isolated fixture task/container replacement
and Caddy validation. See the [result report](../PREPROD-STUDIO-BUNDLE-RESULT-2026-11-30.md)
for metadata evidence, local tests and explicit remaining host/Google/model gates.
