# Self-hosting ai-2027 (no paid services)

This directory runs the **entire** `ai-2027` stack on **your own hardware** —
no Vercel, no Supabase Cloud, no Dropbox/Google Drive, no paid LLM API.
Everything is local: the app, the database, the models, and the storage.

```
infra/self-host/
├── docker-compose.yml   # app + postgres + ollama + minio  (the default stack)
├── .env.example         # all tunable variables
├── up.sh                # bring it up / down without leaving the repo
├── SELF-HOST.md         # this guide
└── supabase/            # optional: replace Postgres with self-hosted Supabase
```

## What replaces what

| Paid default            | Self-hosted here                        |
|-------------------------|-----------------------------------------|
| Vercel / Render / Fly   | the `app` container on your Linux server (see sudo+RDP below) |
| Gemini / OpenAI / Groq  | **Ollama** local models (`OLLAMA_MODEL`) — no keys, no cost |
| Supabase Cloud          | local **Postgres** (or self-hosted Supabase, see `supabase/`) |
| Dropbox / Google Drive  | **MinIO** S3-compatible storage on your host |
| Hosted connectors hub   | local connectors hub (`CONNECTORS_HUB_URL=http://connectors-hub:8765`) |

The two provisioner scripts we added — `scripts/setup_linux_sudo.sh` and
`scripts/setup_rdp.sh` (ADR 0007) — are exactly what you use to turn a bare
Linux box into the server that runs this stack with GUI access.

## Prerequisites

- Docker + Compose v2 (`docker compose version`).
- ~4 GB RAM minimum; more for larger models. Optional NVIDIA GPU for fast local LLMs.
- For remote access: a Linux server with `sudo` (use `scripts/setup_linux_sudo.sh`),
  and optionally RDP via `scripts/setup_rdp.sh` (TLS + firewall allow-list).

## Quick start

```bash
cd infra/self-host
cp .env.example .env          # edit secrets if you like; defaults are local-safe
./up.sh                       # build + start (app, postgres, ollama, minio)
./up.sh --ollama-pull qwen3.5:0.8b   # fetch a local model
```

Then open:

- App / agent UI:  http://localhost:7860
- Ollama API:     http://localhost:11434
- MinIO S3 API:   http://localhost:9000  (console: http://localhost:9001)

The app is configured to use **Ollama as the default provider** (`DEFAULT_PROVIDER=ollama`)
and **MinIO** for storage (`AWS_ENDPOINT_URL=http://minio:9000`), so no external
credentials are required.

## Local LLM (Ollama)

`OLLAMA_MODEL` selects the model. Small models run on CPU; for serious use,
uncomment the GPU `deploy.resources` block in `docker-compose.yml` and install the
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/).
Pull more models with `./up.sh --ollama-pull <tag>`. Because the model runs on your
machine, prompts never leave the host.

## Storage (MinIO → replaces Dropbox / Google Drive)

MinIO speaks the S3 API, so any S3-compatible client in the app works unchanged
by pointing it at:

```
AWS_ACCESS_KEY_ID=ai2027storage
AWS_SECRET_ACCESS_KEY=ai2027_storage_dev
AWS_REGION=us-east-1
AWS_ENDPOINT_URL=http://minio:9000
S3_BUCKET=ai2027
```

Create the bucket once from the MinIO console (`:9001`) or with `mc`. Stop using
the Dropbox/Google Drive connectors and the data stays on your disk.

## Database: Postgres now, Supabase later

The default stack uses plain **Postgres** — enough for the kernel/agent state.
If you want Supabase's Auth, Realtime, and Storage-API on top of Postgres,
see [`supabase/README.md`](./supabase/README.md): it walks through running the
official self-hosted Supabase stack and wiring the app's `SUPABASE_*` variables
to it. You never need the Supabase *Cloud* account.

## Running on your own server (remote, secure)

1. Provision a Linux box (any VPS / bare metal).
2. `sudo ./scripts/setup_linux_sudo.sh --user agent --create-user --passwordless`
   to create the operator and grant controlled `sudo`.
3. Optional GUI: `sudo ./scripts/setup_rdp.sh --user agent --allow <YOUR_SUBNET> --self-signed`
   (TLS + firewall allow-list — see ADR 0007).
4. Clone the repo, `cd infra/self-host`, `cp .env.example .env`, `./up.sh`.
5. Put it behind your reverse proxy / VPN. Do **not** expose `:7860`, `:11434`,
   or `:9000` to the public internet without TLS + authentication.

## Notes / limitations

- The `app` image is built from the repo-root `Dockerfile`; on first `./up.sh` it
  pulls `python:3.11-slim`, so the **build host needs image-registry network
  access** (a one-time pull — not a runtime paid dependency).
- Some channel connectors (WhatsApp/Telegram/Google) inherently require those
  external services; simply don't enable those channels to stay fully self-hosted.
- CI for the provisioner scripts lives in `.github/workflows/linux-sudo-tools.yml`.

## Teardown

```bash
./up.sh --down     # stops containers (volumes persist)
```
