# ADR-0010 — Fail-closed single-owner Studio HTTP boundary

Date: 2026-11-30
Status: Accepted for the API boundary; **not approval for a public product launch**.

## Observed problem

`serve`, `studio`, and `scripts/studio_up.sh` defaulted to `0.0.0.0`.
`create_app()` exposed sessions, evidence, memory, traces and artifacts without
HTTP authentication. `AI2027_READ_ONLY=1` blocked selected mutations but did
not protect those reads. The Workspace UI's loopback credential bridge is
explicitly a local development surface, not production identity.

## Decision

- Default all three launch paths to `127.0.0.1`.
- Require a server-only `AI2027_API_TOKEN` for non-loopback CLI binds, including
  private LAN addresses, unspecified addresses and unresolved hostnames.
- For direct ASGI launchers, require `AI2027_REQUIRE_AUTH=1` in deployment
  configuration. The app factory also accepts `require_auth=True` for embedded
  launchers. Invalid auth posture or malformed tokens fail before store creation.
- When a token is configured, authenticate **every** HTTP route before routing,
  including the UI document, docs/schema, SSE, artifacts and unknown paths.
  Only `GET /health` (and the HEAD method's routing response) is exempt.
- Accept only one `Authorization: Bearer ...` header, compare in constant time,
  and never accept cookies, URL parameters or forwarded-address headers as auth.
  Tokens must be 32–512 visible ASCII characters. Generate high-entropy tokens
  with a secret manager; length validation alone does not prove entropy.
- Mark HTTP responses `no-store`, add `nosniff`, `no-referrer` and frame denial.
  Do not embed credentials in frontend code or a `VITE_` variable.
- Protect the Render Studio blueprint with required auth; move its public health
  probe to `/health`. Existing running deployments are **not** changed by editing
  the blueprint and require an operator-managed rollout.

No dependency was added, no kernel policy changed, and no provider was invoked.

## Consequences and limits

This protects a **single trusted owner API**, not multiple customers. Every
holder of the bearer token has the same authority. Tokens are startup snapshots:
rotate in the server's secret manager and restart; no session revocation UI or
per-user authorization is implemented. TLS termination, request/body limits,
rate limiting, an allowlisted ingress and log hygiene remain deployment duties.

The bundled Studio HTML and Workspace UI do **not** implement bearer login.
Opening a protected `/studio` in a normal browser will return 401. That is
intentional, not a claim of a completed browser product. A production identity
solution must be designed and tested separately; do not solve it by injecting
the owner token into a public frontend or exposing the loopback Vite bridge.

The `create_app()` factory remains usable without credentials for local tests
and embedded local clients. Launching it directly on a network socket without
`AI2027_REQUIRE_AUTH=1` bypasses the CLI's bind check and is unsupported. No
forwarded header is trusted to infer the deployment's security posture.

## Verification

`python-2027/tests/test_http_boundary.py` exercises defaults, refusal before
listening, token validation, duplicate/incorrect headers, private reads,
read-only enforcement after authentication and a real deterministic kernel
artifact/evidence lifecycle with a store reload. These are hermetic in-process
ASGI tests, not a browser test or live-provider proof.

`test_studio_deploy.py` checks the protected blueprint's auth variables and
public liveness endpoint. The protocol CI path filter includes `render.yaml`
and `scripts/studio_up.sh` so these deployment contracts trigger its suite.
