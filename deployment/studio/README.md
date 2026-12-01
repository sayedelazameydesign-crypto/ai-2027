# Studio runtime bundle — pre-prod, no automatic hosting

This is the current Google/browser Studio application, **not** the legacy root
Dockerfile or the webhook-only `deployment/vm` bundle. Preparing this directory
creates no cloud resources and does not replace existing services.

The implementation decision is [ADR-0013](../../docs/adr/0013-preprod-studio-runtime-bundle.md).
Browser configuration/security limits remain in
[PREPROD-BROWSER-SETUP](../../docs/PREPROD-BROWSER-SETUP.md).

## What this provides

- Multi-stage UI + Python image. `npm ci --ignore-scripts` uses package-lock.json;
  `uv sync --locked --no-dev --no-editable` uses uv.lock. No Node/uv build tools
  in the final runtime. Official Node/Python/Caddy **index digests** were retrieved
  from docker-library/repo-info on 2026-11-30, not invented. Pinned is not a claim
  that an image is vulnerability-free; review/update digests before release.
- Only allowlisted source enters the build context; no `.git`, `.env`, credentials,
  local virtualenv, runtime database, user data or provider keys. The existing
  `projects/agi-system/core` bridge source is copied unchanged, not modified.
- Studio runs as UID/GID 10001, one process, no host-published API port, read-only
  root filesystem and capped tmpfs/CPU/memory/PIDs/log rotation. Only `/data` is
  writable persistent application storage. Kernel, code and UI stay read-only.
- Caddy is the only public listener (80/443). Fixed hostname, HTTPS, no access-log
  output and `flush_interval -1` for SSE. TLS state has its own persistent mount.
  Studio CLI likewise disables OAuth callback access logging. Error diagnostics
  still need operator review/redaction; do not enable debug/request-header logs.
- No secret appears in Compose environment, build arguments or the frontend.
  The launcher reads a private, owner-only file and then invokes the existing
  protocol CLI. It drops inherited provider/connector keys, proxy/endpoint
  overrides and spend switches. Initial bundle permits no provider credentials;
  admitting a live provider is separate work after host/storage acceptance.
- A stdlib controller: `check`, `build`, `start`, `status`, `stop`, `rollback`.
  A local lock prevents concurrent controller operations. No implicit migration,
  `down -v`, image pruning, bucket creation or deletion of application data.

These are not a DDoS defense, host-disk quota, cloud spend ceiling, multi-worker
session store, external backup, actual Google login or verified public TLS/SSE.

## Host prerequisites — still an external gate

Use only the already-agreed, approved zero-spend host path. No PAYG upgrade,
trial-credit workaround, domain purchase or unverified billable storage. A host
account is not a provisioned runtime. Docker memory/log limits cannot stop a
cloud invoice. Confirm hard prevention of spend and actual capacity separately.

Required: approved Linux host and persistent filesystem, rootful Docker on the
local `/var/run/docker.sock`, Compose v2 supporting `up --wait` and bind
`create_host_path: false`, and exclusive use of host ports 80/443. The controller
explicitly selects the local Docker socket and ignores inherited Compose/remote
Docker settings. Docker access is privileged; restrict it to the trusted owner.
No Docker socket is mounted into either service. Rootless/remote Docker is not
supported by this initial helper.

Configure DNS for an existing approved fixed hostname and allow inbound 80/443
only as required. No random Quick Tunnel callback. Caddy needs outbound ACME and
Google login later needs Google endpoints; network policy must be explicitly
approved. No outbound-policy workaround is provided.

## One-time operator setup (examples, NOT executed by this change)

All paths below are **on the approved host**, outside the checkout. The commands
create private directories only; they do not create a VM or prove durability.
Use a dedicated/quota-controlled filesystem and preserve free space on the host.

```sh
sudo install -d -m 0700 -o root -g root /etc/ai2027-studio
sudo install -d -m 0700 -o 10001 -g 10001 /srv/ai2027-studio/data /srv/ai2027-studio/tls
sudo install -d -m 0700 -o root -g root /var/lib/ai2027-studio-releases
```

Use `public.example.json` as the schema for
`/etc/ai2027-studio/public.json`; replace empty hostname and ACME contact. Mode
0600, owned by the operator running the controller (root in these examples).
Directories/data/auth/state must be absolute, existing, symlink-free, outside
this checkout and separate (not nested inside each other). The helper never
creates missing storage paths on an ephemeral root disk by accident.

Use `auth.example.json` as the schema for `/etc/ai2027-studio/auth.json`, populated
through an approved secret manager/editor **on the host**:

- Owner's exact verified Google email and Google web client ID/secret.
- Independent random CSRF secret (32–512 chars) and internal operator bearer
  (32–512 visible ASCII). Generate securely, not from examples, and never paste
  into chat, shell command arguments, CI variables for UI builds or Git.
- Optional `AI2027_OWNER_GOOGLE_SUB` pins the stable Google subject as well.
- Register `https://<public_host>/auth/callback` exactly in the Google client.

Empty template values intentionally fail startup. Final auth file ownership:
UID/GID **10001**, mode **0400**, regular non-symlink single-link file. The helper
checks its metadata without reading secret values; the container validates its
contents before opening a listener. Docker bind mounts preserve numeric UID,
so mode/ownership are important. Auth is outside both the application data and
release record; do not include it in ordinary data backups or image archives.

## Configuration check and build

From a clean committed checkout of the approved release (do not switch branches
inside an Arena coding session):

```sh
sudo python3 deployment/studio/studioctl.py check --config /etc/ai2027-studio/public.json
sudo python3 deployment/studio/studioctl.py build --config /etc/ai2027-studio/public.json
```

`check` validates metadata/configuration only; its output explicitly leaves cost,
Docker runtime, TLS and restore UNVERIFIED. `build` downloads pinned public images
and locked dependencies, builds **locally**, and returns an immutable
`sha256:...` image ID. It never pushes an image or opens a public port. Building
requires a clean Git revision. Record that revision and the image ID; the image
ID does not itself prove a reviewed source provenance or a safe migration.

## Explicit start, verify, update and rollback

**Do not run start until the host/cost/storage/security gates have been reviewed.**
The flag below is an explicit operator authorization, not an automatic test or
cryptographic proof of those gates. A staged hosted test is not general release.
No startup command has been executed against a real host by this change.

```sh
sudo python3 deployment/studio/studioctl.py start --config /etc/ai2027-studio/public.json \
  --image sha256:<actual-local-image-id> --approve-public-exposure
sudo python3 deployment/studio/studioctl.py status --config /etc/ai2027-studio/public.json
```

`start` checks the local image, calls Compose `up --detach --wait`, then atomically
records current/previous image IDs and the mount/host layout. A layout change is
refused, not silently treated as an update. Compose success means service startup,
**not** a successful certificate, browser login, disk restore or live model.

Before an update: stop/finish runs, take and independently verify a stopped-state
backup using the existing pre-prod snapshot/restore implementation on approved
storage, preserve the old image and assess schema compatibility. The backup
utilities still require stopped, owner-controlled state; this bundle does not
claim a concurrent online backup or upload it to a cloud service.
Build the new clean revision, then explicitly `start --image <new-id>` as above.
Data/TLS/auth mounts are retained; login sessions reset on process replacement.

```sh
sudo python3 deployment/studio/studioctl.py rollback --config /etc/ai2027-studio/public.json \
  --approve-public-exposure
sudo python3 deployment/studio/studioctl.py stop --config /etc/ai2027-studio/public.json
```

Rollback changes **code only**, swapping current/previous local IDs and keeping
the same data. It does not reverse a schema migration or undo a tool action.
Stop stops only this Compose project and does not delete containers' bind data.
If `up --wait` fails, the release record remains unchanged but Docker may have
partially replaced services. Investigate; use explicit `start --image` with the
recorded **current** known-good image to recover. Do not assume `rollback` targets
that image after a failed update: it targets the record's **previous** release.
If state-file persistence itself fails after startup, inspect actual container
images before any further operation. No automatic rollback/cleanup hides this.

## Tests and exact evidence boundaries

From repository root:

```sh
python3 -m unittest scripts.test_studio_bundle -v
python3 -m compileall -q deployment/studio
```

These are stdlib/hermetic tests, with **mocked Docker execution**, covering private
files, unsafe paths, config/credential filtering, explicit exposure, atomic release
records, concurrent-operation refusal, failed updates and non-destructive rollback.

The `Pre-prod Studio container` job added to Evidence-First CI is restricted to
this public repo on a standard Ubuntu runner; it receives no account/provider
secrets and never publishes an image or host port. It builds the image, runs the
actual launcher/deterministic task with `--network none`, then starts a new test
container on the same **fixture** directory and checks saved data/artifact hashes
and SQLite integrity. It also runs Caddy config validation without DNS/certificates.
A green job is container-fixture evidence, **not** real-host disk loss/off-disk
restore, public proxy/SSE, Google login or model evidence. If absent/not completed,
do not claim it passed. This sandbox has no Docker or Caddy engine available.

External launch acceptance still requires: hard spend prevention, actual host
restart/cold-start and off-disk restore, owner Google/browser flow, public SSE and
stop, and finally a gated zero-cost live provider probe. User authorization was
received, but no service has been deployed by preparing this bundle.


Measured result (2026-11-30): the image/Compose/isolated restart/Caddy CI job
[passed at 7bc43c9](https://github.com/sayedelazameydesign-crypto/ai-2027/actions/runs/46384479024/job/141731248713).
The [result report](../../docs/PREPROD-STUDIO-BUNDLE-RESULT-2026-11-30.md) separates
that actual container evidence from the still-blocked public hosting acceptance.
