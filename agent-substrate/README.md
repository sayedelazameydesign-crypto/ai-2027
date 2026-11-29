# Agent Substrate — Kubernetes lifecycle MVP

**Agent Substrate** is a small, runnable control plane for isolated, stateful AI actors on Kubernetes. This first cut turns the idea in the design reference into working primitives: an `Agent` custom resource, a namespace-scoped controller, a bearer-authenticated gateway, per-actor Pods with a persistent workspace PVC, checkpoint-before-suspend, and request-triggered wake-up.

> **Scope honesty:** this is a single-controller MVP, not a production platform for millions of agents. It creates one Pod per active actor; it does **not** yet pool warm worker Pods or provide Firecracker/microVM isolation. It requires an installed gVisor or Kata `RuntimeClass` for the advertised container sandbox boundary. It persists files on a PVC and asks the actor to checkpoint logical state; it cannot snapshot arbitrary process memory. Do not use it with untrusted tenants until you have reviewed and tested the cluster runtime, CNI, storage, ingress/authentication, and operational controls.

## What is implemented

- `Agent` CRD with desired state (`Running` / `Sleeping`), OCI image, RuntimeClass, workspace size and idle timeout.
- A stdlib-only Python controller/gateway that reconciles namespaced Agents through the Kubernetes API.
- One restricted Pod per active actor: non-root UID, read-only root filesystem, dropped Linux capabilities, `RuntimeDefault` seccomp, no service-account token, bounded CPU/memory, and an explicit sandbox RuntimeClass.
- One persistent `ReadWriteOnce` PVC per actor. The controller calls `POST /checkpoint` before deleting a Pod. If checkpointing fails, it **keeps the Pod running** rather than discard the actor's live state.
- Idle suspension and wake-on-`invoke`; actor state remains on the PVC across Pod recreation.
- A namespace NetworkPolicy that denies actor egress and only permits the control plane to reach actors on port 8080. The cluster CNI must enforce NetworkPolicy.
- A counter example with atomic durable writes and bounded request-ID deduplication.
- Local CLI commands for status, suspend, resume and invoke.

## Requirements

- Kubernetes 1.27+ with CRDs, a dynamic default `StorageClass`, and a CNI that enforces `NetworkPolicy`.
- An installed `RuntimeClass` named `gvisor` (or change each Agent's `runtimeClassName` to an installed Kata/gVisor class). The controller does not install a runtime handler on nodes.
- Docker/BuildKit and a registry reachable by the cluster, for the controller and counter images.
- `kubectl` access to create the namespace/CRD and to apply Agent resources.

Check the cluster before deploying:

```sh
kubectl get storageclass
kubectl get runtimeclass gvisor
kubectl get nodes
```

If `gvisor` is absent, install and validate the runtime handler on every eligible node first; alternatively use a configured Kata RuntimeClass. Setting `runtimeClassName` to an ordinary container runtime is **not** equivalent isolation.

## Build and deploy

From the repository root, build and push both images. Replace `REGISTRY/OWNER` with a registry your cluster can pull from:

```sh
docker build -t REGISTRY/OWNER/agent-substrate:0.1.0 \
  -f agent-substrate/Dockerfile agent-substrate
docker push REGISTRY/OWNER/agent-substrate:0.1.0

docker build -t REGISTRY/OWNER/agent-substrate-counter:0.1.0 \
  -f agent-substrate/examples/counter/Dockerfile agent-substrate/examples/counter
docker push REGISTRY/OWNER/agent-substrate-counter:0.1.0
```

Edit `agent-substrate/manifests/controller.yaml` to use the first image, and `agent-substrate/examples/counter/agent.yaml` to use the counter image (prefer an immutable `@sha256:...` digest in real clusters).

Create the namespace and the gateway token, then install the controller resources:

```sh
kubectl apply -f agent-substrate/manifests/namespace.yaml
API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
ACTOR_MASTER="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
kubectl -n agent-substrate create secret generic agent-substrate-api \
  --from-literal=token="$API_TOKEN" --from-literal=actor-master="$ACTOR_MASTER"
unset API_TOKEN ACTOR_MASTER
kubectl apply -k agent-substrate/manifests
kubectl wait -n agent-substrate --for=condition=Available deployment/agent-substrate-controller --timeout=120s
```

Wait for the CRD to become established, then create the example actor:

```sh
kubectl wait --for=condition=Established crd/agents.substrate.ai --timeout=60s
kubectl apply -f agent-substrate/examples/counter/agent.yaml
kubectl -n agent-substrate get agents
```

The example manifest defaults to `gvisor`. Its image reference is a placeholder until you edit it as described above.

## Try it locally

Use a loopback-only port-forward. The gateway token is read from the Kubernetes Secret into the shell environment; do not paste it into source control or chat.

```sh
kubectl -n agent-substrate port-forward svc/agent-substrate 8080:8080
```

In a second terminal:

```sh
export SUBSTRATE_GATEWAY_URL=http://127.0.0.1:8080
export SUBSTRATE_API_TOKEN="$(kubectl -n agent-substrate get secret agent-substrate-api \
  -o jsonpath='{.data.token}' | base64 -d)"

python3 agent-substrate/substrate/cli.py status counter
python3 agent-substrate/substrate/cli.py invoke counter --by 3 --request-id demo-001
python3 agent-substrate/substrate/cli.py suspend counter
# The next invoke wakes the Pod, waits for readiness, then proxies the request.
python3 agent-substrate/substrate/cli.py invoke counter --by 2 --request-id demo-002
python3 agent-substrate/substrate/cli.py status counter
unset SUBSTRATE_API_TOKEN
```

The counter should report `5` after the wake. Its state file is on the actor's PVC, not in the container's writable layer. The `requestId` is required so callers can safely retry the counter example; the sample remembers the most recent 4,096 IDs.

## Measure wake latency on a test Agent

After deploying the counter example and opening the loopback port-forward, run this from the repository root. The benchmark suspends the Agent before every sample and invokes the counter with `by: 0`, so use a staging/test Agent rather than one serving real requests.

```sh
export SUBSTRATE_GATEWAY_URL=http://127.0.0.1:8080
export SUBSTRATE_API_TOKEN="$(kubectl -n agent-substrate get secret agent-substrate-api \
  -o jsonpath='{.data.token}' | base64 -d)"
PYTHONPATH=agent-substrate python3 -m substrate.benchmark counter --cycles 50 --json
unset SUBSTRATE_API_TOKEN
```

It waits until status reports both `desiredState=Sleeping` and `phase=Sleeping`, then measures from the `/invoke` request start through the actor's response. The report includes min, mean, P50, P95, P99, max, and individual sample latencies. These are end-to-end wake/invocation measurements—not just Pod startup time—and include controller polling, scheduling, image/storage startup, and actor response. After the final sample it suspends the Agent again. The tool does not assert a 500 ms target or million-Agent capacity; use the results to establish a baseline before making such claims.

## Gateway API

The Service is `ClusterIP` only. The example port-forward binds to loopback; there is no public Ingress in this MVP.

- `GET /healthz` — liveness; no actor data.
- `GET /readyz` — readiness against the Kubernetes API.
- `GET /v1/agents/{name}` — status; bearer token required.
- `POST /v1/agents/{name}/invoke` — wakes if needed, then proxies JSON to the actor's `/invoke` endpoint.
- `POST /v1/agents/{name}/suspend` — requests checkpoint and suspension.
- `POST /v1/agents/{name}/resume` — requests resume; the controller starts the Pod asynchronously.

All `/v1` routes require `Authorization: Bearer $SUBSTRATE_API_TOKEN`. Requests and actor responses are limited to 64 KiB. The gateway accepts only actor names, not caller-provided URLs, and forwards only the fixed `/invoke` and `/checkpoint` paths to Kubernetes-assigned Pod IPs.

## Actor contract

An actor image must:

1. Listen on `0.0.0.0:8080`.
2. Return success from `GET /healthz` only when it can accept work.
3. Accept `POST /invoke` with a JSON object and return a JSON object. The controller injects a per-Agent bearer credential as `SUBSTRATE_ACTOR_TOKEN`; require it on mutation endpoints.
4. Accept authenticated `POST /checkpoint` and durably flush all **logical** state needed to continue from `/workspace` before returning 2xx.
5. Treat retries safely. The gateway does not promise exactly-once delivery; the example uses a `requestId` dedupe window.

The persistent workspace is mounted at `/workspace`. Keep transient caches under `/tmp` (memory-backed, 64 MiB). Root filesystem is read-only. On Agent deletion, Kubernetes garbage-collects the owned PVC too; export any state you need before deleting the CR.

## Security boundaries and current limitations

- **Isolation:** one Pod per actor and a configured gVisor/Kata RuntimeClass. The software cannot prove that node handlers or the CNI are configured correctly. Verify them independently.
- **Network:** actor egress is denied by the supplied NetworkPolicy. Model/provider access and external callbacks are intentionally not implemented; a future egress broker is required. A CNI that ignores NetworkPolicy invalidates this control.
- **Credentials:** one shared gateway bearer token is a bootstrap mechanism, not multi-tenant identity. A separate control-plane-only master key derives a different HMAC credential for each Kubernetes Agent UID; the controller stores it in an owner-scoped immutable Kubernetes Secret, and the actor receives it through a Secret reference rather than in its Pod spec. Keep the master key stable; automatic actor-token rotation is not implemented. Keep the Service internal and use a properly authenticated TLS ingress before remote use. Actor Pods receive no Kubernetes token and no provider secrets.
- **State:** the PVC preserves files, not RAM. The checkpoint endpoint is an actor contract and must be tested for each runtime. A failed checkpoint leaves the Pod up and reports `CheckpointFailed`.
- **Scale/availability:** the controller currently polls all Agents every two seconds, runs one replica, and has no leader election, queue, sharding, warm worker pool, billing, per-tenant quotas, or HA. It is a small-cluster MVP, not evidence for “millions of agents.”
- **Supply chain:** pin actor images by digest, scan/sign them, restrict registry access, and set cluster admission policy before production.

## Development and tests

The control plane and tests use only Python's standard library:

```sh
python3 -m unittest discover -s agent-substrate/tests -v
python3 -m compileall -q agent-substrate/substrate agent-substrate/examples/counter
```

No live Kubernetes cluster is required for unit tests. A passing unit suite proves the local controller/gateway contracts, not a production cluster, sandbox runtime, or NetworkPolicy enforcement.

## Zero-additional-spend path for 2027 (within free quotas)

This repository can avoid an added SaaS bill when development uses an existing computer and the repository/usage fit GitHub's current free quotas. It cannot make always-on compute, persistent disks, bandwidth, electricity, or model-provider API calls universally free.

### Build and distribute with GitHub

The `Agent Substrate images` workflow runs on version tags, reruns the unit suite, and publishes both images to GitHub Container Registry (GHCR). It uses the short-lived `GITHUB_TOKEN` supplied by Actions; do not create or commit a personal access token for this workflow.

```sh
git tag agent-substrate-v0.1.0
git push origin agent-substrate-v0.1.0
```

The resulting tags are `ghcr.io/<owner>/agent-substrate:v0.1.0` and `ghcr.io/<owner>/agent-substrate-counter:v0.1.0`. After the first publish, set each package's visibility to **Public** in GitHub's package settings if the cluster should pull without registry credentials. Private packages need a separate image-pull credential, which the deploy workflow does not configure. GHCR and Actions remain subject to GitHub's plan, quotas, and terms.

### Deploy to an existing cluster using Actions Secrets

The `Agent Substrate manual deploy` workflow is manual and targets a Linux x64 **self-hosted GitHub Actions runner**. Put that runner on a computer that can securely reach the Kubernetes API; this avoids exposing a home/lab cluster API to GitHub-hosted runners. On the repository's **Settings → Secrets and variables → Actions**, add:

- `AGENT_SUBSTRATE_KUBECONFIG` — the kubeconfig file contents for the target cluster, with permissions to create the namespace, CRD, RBAC, Deployment, Service, NetworkPolicy, and Secrets.
- `SUBSTRATE_API_TOKEN` — a random value of at least 32 characters.
- `SUBSTRATE_ACTOR_MASTER_KEY` — a separate random value of at least 32 characters; keep it stable.

Generate the two application secrets independently with `python3 -c 'import secrets; print(secrets.token_urlsafe(48))'`, then store them directly in GitHub Secrets. Never print them in CI logs or commit them. From **Actions → Agent Substrate manual deploy → Run workflow**, provide the published image tag such as `v0.1.0`; the counter example is optional. The target cluster still needs the requirements listed above, including persistent storage, an installed gVisor/Kata RuntimeClass for the counter, and a NetworkPolicy-enforcing CNI.

GitHub Secrets only store credentials—they do not provide a Kubernetes cluster or pay for its runtime. A $0 cloud invoice therefore requires existing hardware or a provider whose current free tier genuinely supports the required runtime, persistent storage, and network policy. Free tiers and quotas can change; a public, always-on service cannot be promised free indefinitely.

### The published Agent Studio (`/studio`)

`render.yaml` defines a second free service, `ai-2027-studio`, that publishes the Agent Studio web UI and its API **from one origin**. `studio.html` is served by the FastAPI application itself at `/studio`, and it calls `/v1/studio/*` with relative paths. That single fact is what keeps the deployment free of a proxy, of CORS headers, and of any credential in a browser bundle: the browser's default same-origin policy applies unchanged, and nothing sensitive is ever shipped to the client.

Two services, deliberately kept apart:

| | `ai-2027-live-agent` | `ai-2027-studio` |
|---|---|---|
| Serves | the bounded Live Agent file workspace | the Studio UI at `/studio` and `/v1/studio/*` |
| Build | none — the path is stdlib-only | `pip install -e python-2027` |
| Health | `/api/health` | `/v1/studio/status` |
| Needs | no third-party package | fastapi, httpx, uvicorn, pydantic |

The live-agent service installs nothing because that path is stdlib-only by construction, and `scripts/ci_guard.py` fails CI if that ever changes. The Studio service needs its declared dependencies, so the two are never mixed.

#### The published instance spends nothing

The blueprint sets `AI2027_READ_ONLY=1` and `AI2027_MAX_SPEND_USD=0`. The first refuses writes; the second authorises no paid request at all. Together they mean a public instance can show real provider and budget state while being unable to spend anything. `AI2027_MAX_SPEND_USD` is an authorisation, not a financial ceiling — for a provider whose cost is unknown, the ceiling that matters here is zero, so nothing is authorised.

#### Credentials are presence-only

`OPENROUTER_API_KEY` and `CONNECTORS_HUB_API_TOKEN` are declared with `sync: false`, so they are entered once in the Render dashboard and are never stored in Git. Neither value ever reaches a response: the status route reports `configured: true` or `false` per provider, and the connectors route reports `token_missing` when its token is absent. `python-2027/tests/test_studio_deploy.py` proves this — it sets a fixture credential, then asserts the value appears nowhere in the response and that the payload matches no credential-shaped text.

#### Bringing it up

Render reads `render.yaml` as a Blueprint: connect the repository, apply the blueprint, then fill in the secret values under **Environment**. The first request after an idle period can take 30–50 seconds, because a free instance sleeps after roughly 15 minutes of inactivity.

The steps below are deliberately manual. Provisioning a Render service needs a
Render account and an API credential that CI must not hold, so it is not
automated here; `scripts/render_deploy.py` deploys an *existing* service and
cannot create one.

##### Runbook: activating the Studio on Render

0. **Preflight the checkout.** Before touching the dashboard, confirm the
   local checkout is coherent:

   ```bash
   python3 scripts/doctor.py
   ```

   This is offline by default, prints no secret value (only secret *names*),
   and exits `0` when everything passed, `1` when a check failed, `2` when it
   could not run at all, and `3` when some optional checks were skipped.
   It checks the interpreter version, the checkout layout, the protocol
   import, the fail-closed budget posture, the read-only posture, the
   provider credentials by presence only, and the `render.yaml` Studio
   service posture (`AI2027_READ_ONLY=1`, `AI2027_MAX_SPEND_USD=0`, every
   secret `sync: false`).

   To verify an instance that is already up, add its URL:

   ```bash
   python3 scripts/doctor.py --studio "$STUDIO_URL"
   ```

   The environment variables the project reads are listed by name in
   `.env.example`; `docs/SECRETS.md` is the registry of record for who
   consumes each one and how to rotate it.

1. **Create the Blueprint.** In the Render dashboard choose **New + → Blueprint**,
   then select `sayedelazameydesign-crypto/ai-2027` on branch `main`. Render reads
   `render.yaml` and proposes both services, `ai-2027-live-agent` and
   `ai-2027-studio`. Confirm the region (Frankfurt) and the free plan.

2. **Fill in the environment values.** For `ai-2027-studio`, every value marked
   `sync: false` must be supplied here; none of them is stored in Git.

   | Variable | Value | Notes |
   |---|---|---|
   | `OPENROUTER_API_KEY` | your OpenRouter key | Presence only — the value never leaves the server |
   | `OPENROUTER_MODEL` | `openrouter/free` | Only a free id is safe; see below |
   | `CONNECTORS_HUB_API_TOKEN` | your token, or leave blank | Blank yields `token_missing`, not an error |

   `OPENROUTER_MODEL` accepts only ids that are genuinely free:
   `openrouter/free` (the dynamic free router — recommended) or a pinned
   `<vendor>/<model>:free`. A paid id, `openrouter/auto`, or a `~latest` alias
   is classified `UNKNOWN_COST` and is refused while `AI2027_MAX_SPEND_USD=0`.
   Leaving the field blank is also safe: the provider falls back to the
   `openrouter/free` default.

   Do **not** try to widen this with `AI2027_FREE_MODELS`. That allowlist is
   deliberately ignored for OpenRouter: key presence does not prove $0, and
   admitting a paid id that way would reopen a hole the budget policy closes.

3. **Apply and wait for Live.** Press **Apply**. The Studio build runs
   `pip install -e python-2027`; the service becomes **Live** when the health
   check at `/v1/studio/status` passes.

4. **Smoke test the public instance.** Copy the service URL from the dashboard
   (it is *not* guaranteed to be `ai-2027-studio.onrender.com`):

   ```bash
   export STUDIO_URL="<the URL shown in your Render dashboard>"

   # readiness, budget posture and credential presence — no values are printed
   curl -sS "$STUDIO_URL/v1/studio/status" | python3 -m json.tool

   # the UI itself
   curl -sS -o /dev/null -w "%{http_code}\n" "$STUDIO_URL/studio"
   ```

   Expect `200` for both, and in the status payload:

   - `"read_only": true`
   - `"max_spend_usd": 0.0` and `"spent_usd": 0.0`
   - `configured: true` for the `openrouter` provider **only if** its key was set
   - no `Access-Control-Allow-Origin` header — the UI and API are same-origin,
     so the browser's own policy is the protection

   If a provider shows `configured: false`, its key is absent or still a
   placeholder. If the connectors route reports `token_missing`, that token was
   left blank. Neither is an error state.

5. **Open the UI.** Visit `$STUDIO_URL/studio` in a browser. The UI and the API
   are the same origin, so no credential is ever present in the browser.

The deployed instance is write-refused and spend-free by construction. Opening
writes or a non-zero budget is a separate, explicit change to
`AI2027_READ_ONLY` / `AI2027_MAX_SPEND_USD` — do it deliberately, and never
together with a paid model id.

#### The published UI versus `workspace-ui`

They are different frontends for different jobs, and the difference is structural rather than cosmetic:

- **`/studio` (published)** — served by the FastAPI application itself, same origin as the API, no build step, no proxy, no CORS.
- **`workspace-ui` (local)** — a React/Vite workspace for development. Its credential proxy is bound to `127.0.0.1` on purpose, and it talks to three backends (`/studio-api`, `/api`, `/ops`). It is not a static site: without a proxy it cannot reach those backends, so publishing it as static files would not work.

### Browser-only Kubernetes connectivity preflight (read-only)

The manual `Agent Substrate connectivity preflight` runs on GitHub-hosted `ubuntu-latest` from `main`; it does not require a runner on your device. Give it a **separate YAML kubeconfig** in the `AGENT_SUBSTRATE_PREFLIGHT_KUBECONFIG` Actions Secret. The associated Kubernetes identity needs only `list` access to Nodes. Use static credentials; kubeconfigs containing an `exec` plugin or `insecure-skip-tls-verify` are rejected. The workflow makes one read-only GET request, discards response and error details, prints only `CONNECTED` or `FAILED`, and deletes its temporary kubeconfig. It does not apply, patch, create, or delete resources and does not deploy Agent Substrate. It only tests whether GitHub's hosted runner can reach the cluster API with that read-only identity.

The kubeconfig is checked by **structure, not by text**. The workflow renders it with `kubectl config view --raw -o json` and inspects the parsed result, so a key written as `"insecure-skip-tls-verify"`, `'insecure-skip-tls-verify'` or in YAML Flow style is rejected exactly like the plain spelling — YAML resolves all of them to the same key, and a text search would have missed them. The rendered JSON still contains credential material, so it is piped straight into the checker and never printed or written to the job summary. The check itself lives in `scripts/kubeconfig_preflight_check.py` and is covered by adversarial tests in `scripts/test_kubeconfig_preflight_check.py`.

The job needs that checker file in its workspace, so it performs a **sparse checkout of exactly one file** (`scripts/kubeconfig_preflight_check.py`) with `persist-credentials: false`, leaving no token in `.git/config` and nothing else from the repository on the runner. The workflow token therefore holds `contents: read` and no other permission — no write scope, no packages, no deployments. The preflight secret is read only by the connectivity step; the checkout never sees it. `scripts/test_preflight_workflow_runtime.py` runs the workflow's own shell body against a modelled runner, so a workflow that references a file the checkout does not provide fails the suite instead of failing only in production.

### Choosing the kubectl version

The preflight takes a required `kubectl_version` input and has **no default**. The Kubernetes version-skew policy supports `kubectl` within one minor version (older or newer) of `kube-apiserver`, so the client has to be chosen for the cluster that is actually being probed. A hardcoded version can sit outside that window and turn a reachable cluster into a `FAILED` result, which reads as "the cluster is unreachable" when it is not.

The current maintenance branches are 1.37, 1.36 and 1.35. To find the version your cluster reports, run this from an administrative environment — no credentials are shared with anyone:

```
kubectl version -o json
```

Read `serverVersion.gitVersion` (for example `v1.37.3`) and pass the matching client version to the workflow. The chosen client is then **verified against the cluster at run time**: the workflow reads the server's own minor version and refuses a client more than one minor away, so an incorrect input fails as a version mismatch rather than as a false connectivity failure. Only the two version numbers are read; the API address and the credentials are never printed. `scripts/test_preflight_kubectl_version.py` covers the input rules and the skew boundaries.

Do not put the deployment kubeconfig in this preflight secret. Keep TLS verification enabled in the kubeconfig, and ensure GitHub Actions debug logging is not enabled for the repository. A `FAILED` result does not print the API address or explain whether the cause was network reachability or read authorization. Passing this check does **not** change the manual deployment workflow, which still requires its configured self-hosted Linux x64 runner.
