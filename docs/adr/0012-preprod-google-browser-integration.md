# ADR-0012 — Opt-in Google browser integration using maintained middleware

Date: 2026-11-30
Status: Implemented and tested locally for pre-prod; no live Google or deployment approval.

## Decision

Use Authlib's Starlette OAuth/OIDC client for Google discovery, authorization
code flow, state/nonce, PKCE and ID-token signature/issuer/audience validation.
Use Starsessions for opaque server-side sessions, rotation and removal; use
Starlette-CSRF for signed double-submit protection. Do not implement OAuth,
JWT signatures, cookie signing or CSRF cryptography ourselves. Declare these
libraries only in python-2027/pyproject.toml and uv.lock; Authlib typing stubs are
a dev-only dependency. Root requirements and stdlib-only layers remain unchanged.

Browser integration is opt-in, requires a fixed HTTPS public origin, the exact
owner's verified Google email, Google client configuration and a server-only
CSRF signing secret. No defaults infer an owner from connected apps, headers or
an unverified browser claim. Google OAuth/API tokens are never put in browser
storage or cookies. Session cookie is opaque, Secure, HttpOnly, host-only,
SameSite=Lax and Path=/; the separate CSRF cookie is intentionally readable by
same-origin JavaScript and is not an authentication credential.

For this pre-prod slice, Starsessions uses a bounded single-process storage
adapter implementing its SessionStore interface, not its unbounded InMemoryStore.
The adapter adds explicit idle/absolute expiry, an atomic one-shot login claim,
and non-evicted revocation tombstones to prevent stale-response resurrection.
It implements storage policy only, not OAuth/cookie/CSRF cryptography. Logout
revokes server state, not merely the browser cookie. Process restart invalidates every login (safe reauthentication, not
persistent login). No multi-worker/replica/persistent-session claim is made.
A browser login is not proven live until an operator configures a Google client
and the owner completes the actual Google flow. Hermetic tests use a labelled
mock OIDC transport and exercise the real Authlib validation path.

Keep the existing bearer boundary for operator/API access. Browser sessions
never receive its token. Explicit CSRF/Origin validation applies to browser
mutations, including logout. Cookie-free bearer clients do not become browser
sessions. No custom registration or password endpoint is added.

Serve the built workspace from the same ASGI origin, with an internal
/studio-api mapping to existing Studio routes. Never expose the local Vite token
bridge, /ops or the legacy /api gateway. Request/body/rate/run-concurrency limits
are opt-in with this browser slice and are tested separately from identity.

## External proofs remain blocked, not simulated

No real Google credentials or owner identity have been supplied via approved
server configuration. Hosting restore and live LLM calls require separate
verified resources and budget authorization. This ADR does not authorize
creating services, buckets, DNS, deployments, paid calls or dispatching a live
GitHub workflow. A proposed Render/R2 topology is not evidence of durability.

## Acceptance

Tests must cover incorrect owner, unverified email, state/nonce/signature
failure, CSRF and cross-origin refusal, rotation, replay after logout, idle and
absolute expiration, no tokens in cookies/UI, same-origin API, bounded bodies
and request rate, and SSE/run cancellation/concurrency release. Results and any
unimplemented cases are reported without converting mock tests into live proof.


## Measured result and operational limits

See [acceptance report](../PREPROD-BROWSER-ACCEPTANCE-2026-11-30.md) and
[operator configuration](../PREPROD-BROWSER-SETUP.md). Local tests exercise the
real Authlib validation against mock Google HTTP, server-side rotation/expiry/
revocation, CSRF/Origin refusal, same-origin Studio API and ASGI SSE/cancellation.
No Google login, browser E2E or proxy/host proof is implied by those tests.

The memory adapter deliberately retains revocation tombstones until restart.
Capacity is finite (512 identifiers including tombstones); exhaustion refuses
new login attempts and requires controlled restart/reauthentication in this
pre-prod implementation. Sessions are not multi-worker or durable. Revocation
blocks subsequent requests, not already-authorized work; stop remains cooperative.
Independent request budgets reserve bounded capacity for stop/logout after the
normal polling budget is exhausted. These limits are not a cloud spend guard or
a complete network/CPU/disk resource quota. Existing artifact CSP is preserved.
