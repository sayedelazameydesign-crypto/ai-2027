# Self-hosted Supabase (optional replacement for the Postgres service)

The default `../docker-compose.yml` uses plain **Postgres**. If you want Supabase's
Auth, Realtime, and Storage-API on top of Postgres — without a Supabase *Cloud*
account — run the **official self-hosted Supabase** stack on the same host and
point the `app` container at it.

This is the validated path: it uses Supabase's own compose file rather than a
hand-rolled one, so it stays correct as Supabase evolves.

## 1. Fetch the official self-host stack

```bash
git clone --depth 1 https://github.com/supabase/supabase
cd supabase/docker
cp .env.example .env
```

Edit `supabase/docker/.env` and set at least:

- `POSTGRES_PASSWORD` / `SUPABASE_DB_PASSWORD` (use the same value you put in
  `../.env.example` for `POSTGRES_PASSWORD` so the app can connect)
- `JWT_SECRET` — generate one: `openssl rand -base64 32`
- `ANON_KEY` / `SERVICE_ROLE_KEY` — generate via the Supabase key script
- `SITE_URL`, `API_EXTERNAL_URL` — `http://localhost:8000` for local, or your host URL

## 2. Start Supabase

```bash
docker compose up -d
```

This brings up `db`, `kong`, `auth`, `rest`, `storage`, `realtime`, `studio`,
`meta`, `imgproxy`, … on ports `8000` (API gateway) and `3000` (Studio).

## 3. Point the ai-2027 app at it

In `infra/self-host/.env` (or export in the `app` service environment), set:

```dotenv
SUPABASE_URL=http://supabase-kong:8000
SUPABASE_ANON_KEY=<ANON_KEY from supabase/docker/.env>
SUPABASE_SERVICE_ROLE_KEY=<SERVICE_ROLE_KEY from supabase/docker/.env>
SUPABASE_DB_PASSWORD=<same as POSTGRES_PASSWORD>
```

Then instead of the `postgres` service in `../docker-compose.yml`, let the app
use the Supabase `db` container as its `DATABASE_URL` target:

```dotenv
DATABASE_URL=postgres://postgres:<SUPABASE_DB_PASSWORD>@supabase-db:5432/postgres
```

Bring the two stacks up on the same Docker network (or `docker network connect`
them) and `./up.sh` as usual.

## 4. Storage

Supabase Storage now serves the same role as MinIO above. You can keep MinIO for
raw S3 workloads or migrate buckets into Supabase Storage via its Studio
(http://localhost:3000).

## Security

Self-hosted Supabase is only as safe as its host. Put Kong/Studio behind TLS and
your reverse proxy, never expose `:8000`/`:3000` to the public internet, and keep
`JWT_SECRET`/`SERVICE_ROLE_KEY` out of version control. The `scripts/setup_rdp.sh`
firewall allow-list (ADR 0007) applies to the host running this stack.
