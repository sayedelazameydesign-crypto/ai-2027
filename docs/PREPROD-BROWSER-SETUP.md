# Pre-prod browser integration — operator configuration (not deployment approval)

Read [the acceptance result](PREPROD-BROWSER-ACCEPTANCE-2026-11-30.md) first.
This slice is disabled by default and is **not approved for public exposure**.
It does not provision hosting, configure a Google project, enable billing, upload
backups or execute live models. Root requirements and stdlib layers are unchanged.

## Configuration contract

Provide these settings only through an approved server configuration/secret store,
never in chat, Git, frontend environment variables, logs or browser storage.

| Setting | Requirement |
|---|---|
| `AI2027_BROWSER_AUTH` | Exactly `1` to opt in; default `0`; other values fail startup. |
| `AI2027_PUBLIC_ORIGIN` | Exact fixed `https://host` (optional explicit port), no trailing slash/path/query/userinfo. |
| `AI2027_OWNER_EMAIL` | Exact owner's verified Google email; no domain-wide allowance or public signup. |
| `AI2027_OWNER_GOOGLE_SUB` | Optional stable Google subject pin, in addition to the email check. |
| `GOOGLE_CLIENT_ID` | Operator-configured Google OAuth **web application** client. |
| `GOOGLE_CLIENT_SECRET` | Its server-only secret; never a `VITE_*` variable. |
| `AI2027_CSRF_SECRET` | Independent, cryptographically random server secret, 32–512 characters. |
| `AI2027_API_TOKEN` | Existing separate server/operator bearer credential, 32–512 visible ASCII characters. Browser mode requires it even on loopback. Never supply it to UI. |
| `AI2027_REQUIRE_AUTH` | Keep `1` for protected/network operation. Browser mode independently requires the operator token. |
| `AI2027_WORKSPACE_DIST` | Trusted built UI directory containing `index.html` and `assets/`; defaults to `<workspace_root>/workspace-ui/dist`. |

Register **exactly** `AI2027_PUBLIC_ORIGIN` plus `/auth/callback` in the Google
client's authorized redirect URIs. Do not infer the redirect from Host or forwarded
headers. No random Quick Tunnel hostname: besides SSE constraints, changing the
hostname invalidates the preregistered Google redirect URI. No domain purchase.
Request only `openid email`; no Drive/Gmail or offline-access scopes are granted.
The configured owner must complete the actual Google flow on the approved host.

Authentication endpoints:

- `GET /auth/session`: public boolean status and relative login URL; no email/token.
- `GET /auth/login`: Authlib-managed state, nonce and S256 PKCE authorization.
- `GET /auth/callback`: one-shot, five-minute pending-login lifetime, validation,
  exact verified-owner check and session rotation. No Google tokens retained.
- `POST /auth/logout`: authenticated server-side revocation; requires signed CSRF
  cookie/header plus exact Origin for browser requests.

Cookie-free bearer clients retain their existing route authorization. A bearer
header does **not** exempt a cookie-bearing browser mutation from CSRF/Origin.
Health, built root/assets and the public auth GET endpoints are the only anonymous
browser surfaces. `/docs`, `/openapi.json` and artifact routes remain protected.
No CORS permission is added.

## Runtime boundaries

- **One process / one worker only.** Starsessions handles session middleware;
  `BrowserSessions` implements its storage interface with a bounded memory map,
  expiry and revocation tombstones. This is not the library's unbounded default
  InMemoryStore. Do not substitute the latter without re-proving the invariants.
- Session idle timeout: 1,800s. Absolute timeout: 28,800s. Restart destroys login
  state, not Studio data. It is safe reauthentication, not persistent login.
- Capacity: 512 IDs including revoked records; payload cap: 32 KiB. Capacity
  exhaustion refuses new logins. Tombstones are not automatically evicted because
  an in-flight response could otherwise recreate a revoked ID. Plan a controlled
  pre-prod restart and owner reauthentication if capacity is reached.
- Revocation blocks later requests and stale saves, not already-authorized work.
  Stop active work before logout when termination is intended. Stop is cooperative;
  the next tool batch is refused after an awaiting planner returns, but an already
  executing external operation is not promised to be interruptible.
- Body cap: 1 MiB, enforced incrementally including chunked bodies. Normal request
  budget: 120/minute/process. Stop/logout reserve: 30/minute/process. Health is
  exempt. One active Studio `/run` or `/stream` per process; busy returns 409.
  Existing Pydantic limits still apply (task 16,000 characters, max_steps 1–12).
- Built UI and API share the fixed origin. Only `/studio-api/v1/studio/...` is
  rewritten internally. The local Vite credential bridge is **not** the deployment
  server; `/api` and `/ops` are explicitly unavailable in browser mode. Other UI
  sections are not thereby promoted to live integrations.
- Preserve the configured Host through the approved reverse proxy; do not blindly
  trust client-supplied forwarded headers. TLS termination, body/connection/time
  limits, SSE buffering disabled and real restart/restore tests are still operator
  acceptance obligations. These tests do not prove a real proxy configuration.
- CLI disables uvicorn access logging in browser mode to avoid recording callback
  query codes. Any alternate ASGI launcher/proxy must likewise avoid logging query
  strings, cookies, Authorization, OAuth responses or secrets. No debug mode on a
  publicly reachable service.
- Public root includes no secrets. Session cookie is `__Host-ai2027-session`,
  Secure/HttpOnly/host-only/Path=/, SameSite=Lax. The signed CSRF cookie is separate,
  readable and SameSite=Strict. Security headers are applied to normal and refusal
  responses; artifact-specific CSP sandbox headers are preserved.

## Reproduce local checks only

From the repository root (uses mock Google HTTP; no real credentials needed):

```sh
.venv/bin/uv sync --project python-2027 --locked --group dev
python-2027/.venv/bin/pytest -q python-2027/tests/test_browser_auth.py --no-cov
python-2027/.venv/bin/pytest -q python-2027/tests
python-2027/.venv/bin/ruff check --target-version py313 python-2027/src python-2027/tests python-2027/workers/python-worker/src
python-2027/.venv/bin/ruff format --check python-2027/src python-2027/tests python-2027/workers/python-worker/src
(cd python-2027 && .venv/bin/mypy src tests)
(cd workspace-ui && npm ci --ignore-scripts && npm test && npm run build)
```

Do not set production secrets to run these tests. The UI tests execute the actual
TypeScript HTTP/SSE helpers, but do not automate Google login in a real browser.
The remaining external acceptance steps and explicit user approval are mandatory
before any deployment. Free allowance, alerts, trial credit or a provider key do
not establish hard prevention of spend.
