# Production deployment

This project is designed for a Linux host with Docker Engine and the Docker
Compose plugin. PostgreSQL runs as an internal Compose service backed by the
named `postgres_data` volume; it is never published in production. The dashboard is exposed on `FRONTEND_PORT`; Nginx proxies
`/api/*` to the API container. The API port is bound only to the server's
loopback interface by default. Compose also starts a scheduler worker that only
processes approved queue items whose `scheduledFor` time has passed.

## First deployment

From the computer that has the private SSH key authorised on the VPS, you can
upload the source and start both the frontend and API when `.env.prod` has
already been configured:

```sh
make prod-first-deploy VPS_HOST=YOUR_SERVER_IP VPS_USER=root
```

For a non-standard SSH port or key file, add `VPS_PORT=2222` and/or
`VPS_SSH_KEY=/path/to/private_key`. The command transfers source over SSH,
creates `/root/X-Stealth` by default (override it with `VPS_PATH`), and runs the production build
there. It deliberately never uploads or overwrites `.env.prod`; the first run
creates the safe template and stops so an operator can configure it before the
stack starts. Run the command again after that configuration.

Alternatively, deploy manually:

1. Clone the repository on the server and change into its directory.
2. Create the production environment file:

   ```sh
   make env-prod
   ```

3. Edit `.env.prod`. Set a long, unique `DASHBOARD_PASSWORD` and
   `POSTGRES_PASSWORD` before starting. Set `DOCKER_DATABASE_URL` to the
   PostgreSQL URL that uses the Compose hostname `postgres`; URL-encode its
   password. Configure `FRONTEND_BASE_URL` with the public HTTPS dashboard
   URL, and set `X_OAUTH_CLIENT_ID`, `X_OAUTH_CLIENT_SECRET`,
   `X_OAUTH_REDIRECT_URI`, and a stable `X_TOKEN_ENCRYPTION_KEY`. The redirect
   URI must exactly match the URI registered in the X Developer Console.
   `DATABASE_URL` is only needed for backend commands run directly on the
   host. Keep `AUTH_COOKIE_SECURE=true` when TLS is terminated in front of the
   dashboard. Keep `DRY_RUN=true` and `POSTING_ENABLED=false` until an
   owned-account dry run has been verified.
   `VITE_API_BASE_URL` is only used for local Vite development. Docker uses
   Nginx's same-origin `/api` proxy by default; set
   `DOCKER_VITE_API_BASE_URL` only when the API must be hosted separately.
4. Open the dashboard, pass the password screen, then authenticate with X.
   Connect the owned X account inside the application; its OAuth credentials
   are encrypted before being stored in PostgreSQL.
5. Build, validate, and start the stack:

   ```sh
   make prod-config
   make prod-build
   make prod-up
   make prod-ps
   make prod-health
   ```

The dashboard will be available at `http://SERVER_IP:${FRONTEND_PORT}`.
The `bot` service is a persistent scheduler, not a one-shot command. It uses a
connected X OAuth account only when `DRY_RUN=false`, `POSTING_ENABLED=true`,
the item is approved, its dry run is current, and `scheduledFor` is due. Set
`SCHEDULER_POLL_SECONDS` in `.env.prod` to adjust the polling interval
(30 seconds by default). `SCHEDULER_MAX_PUBLISH_ATTEMPTS` limits retries per
queue item (3 by default). Use `make prod-logs` to inspect worker lifecycle and
failed publish runs.
For a public deployment, terminate TLS in a reverse proxy in front of the
dashboard and expose only ports 80/443. Do not expose `API_PORT` publicly.

## Tenant-ownership migration

The deployment must assign a real X identity to every pre-existing business
row before the API or scheduler is allowed to start. If the database contains
legacy rows with a missing or blank `user_id`, set
`LEGACY_OWNER_X_USER_ID` in `.env.prod` to the one existing owner's X user ID.
This setting is a migration input only: it is mandatory while ownerless rows
exist, but it is never used as the runtime identity for the scheduler or Trend
Radar. Never use it to make legacy data shared between dashboard users. A
database without legacy ownerless rows does not need the setting. The migration
also normalizes legacy pipeline-agent override IDs; if both a stale logical-ID
row and a newer owner-prefixed row exist, the owner-prefixed row wins.

Perform the migration in this order:

1. Stop only application processes, then take a PostgreSQL backup while the
   database remains running. These are the exact production Compose commands:

   ```sh
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml stop api bot
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres sh -ec 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > before-tenant-ownership.sql
   test -s before-tenant-ownership.sql
   ```

2. Copy the non-empty backup off-host. Set `LEGACY_OWNER_X_USER_ID` to the
   explicit legacy owner's X user ID in `.env.prod`.
3. Start the API alone. Startup applies the migration in one transaction before
   serving requests; do not run multiple API instances for this first startup:

   ```sh
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps api
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml logs --tail=200 api
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=10).read().decode())"
   ```

4. Run the ownership checks below. Only after every count is zero, start the
   scheduler with the exact worker-only command:

   ```sh
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps bot
   docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml logs --tail=200 bot
   ```

Retain the explicit legacy setting until the checks and rollback window are
complete. On Render, set the same migration-only value on the API and cron for
that window; it is not a tenant selector.

Run this query in PostgreSQL after migration. Every value in `ownerless_rows`
must be `0`:

```sql
SELECT 'queue_items' AS table_name, COUNT(*) AS ownerless_rows FROM queue_items WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'runs', COUNT(*) FROM runs WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'agent_events', COUNT(*) FROM agent_events WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'funnel_events', COUNT(*) FROM funnel_events WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'conversations', COUNT(*) FROM conversations WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'chat_messages', COUNT(*) FROM chat_messages WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'pipeline_runs', COUNT(*) FROM pipeline_runs WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'pipeline_agent_configs', COUNT(*) FROM pipeline_agent_configs WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'trend_reports', COUNT(*) FROM trend_reports WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'artifact_records', COUNT(*) FROM artifact_records WHERE user_id IS NULL OR btrim(user_id) = ''
UNION ALL SELECT 'x_accounts', COUNT(*) FROM x_accounts WHERE user_id IS NULL OR btrim(user_id) = '';
```

### Restore the pre-migration backup

If validation fails, keep API and workers stopped, restore the non-empty backup,
then deploy the previous known-good application revision before restarting it:

```sh
test -s before-tenant-ownership.sql
docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml stop api bot
docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres sh -ec 'dropdb --if-exists --force -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres sh -ec 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < before-tenant-ownership.sql
docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps api
docker compose --env-file .env.prod --project-name x-stealth-autoposter-prod -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps bot
```

## PostgreSQL 16 integration gate

Normal unit discovery skips this gate unless `TEST_POSTGRES_DSN` is present.
Run it before deployment against a disposable PostgreSQL 16 instance. This
exact Linux command sequence uses test-only credentials and a dynamic loopback
port; it never reads `.env.prod`, `.env`, or browser session state:

```sh
docker run --rm -d --name x-stealth-postgres-gate -e POSTGRES_DB=tenant_gate -e POSTGRES_USER=gate_user -e POSTGRES_PASSWORD=gate_password -p 127.0.0.1::5432 postgres:16-alpine
until docker exec x-stealth-postgres-gate pg_isready -U gate_user -d tenant_gate; do sleep 1; done
PG_GATE_PORT="$(docker port x-stealth-postgres-gate 5432/tcp | awk -F: 'END {print $NF}')"
TEST_POSTGRES_DSN="postgresql://gate_user:gate_password@127.0.0.1:${PG_GATE_PORT}/tenant_gate" make backend-postgres-integration
docker stop x-stealth-postgres-gate
```

The gate loads a `d62a926`-shaped schema, verifies missing-owner rollback,
configured migration and config normalization, non-empty ownership constraints,
tenant-local uniqueness and reads, direct API config updates, and cross-owner
write-conflict detection.

## Trend Radar cron ownership

The Render cron enumerates application users through a dedicated internal
repository method, constructs one owner-scoped `TrendRadarService` per tenant,
and continues with remaining tenants if one run fails. It never derives a
runtime owner from `LEGACY_OWNER_X_USER_ID`. Keep `DRY_RUN=true`,
`POSTING_ENABLED=false`, and `HEADLESS=true` on both Render services.

## Safe tenant smoke test

Keep `DRY_RUN=true`, `POSTING_ENABLED=false`, and `HEADLESS=true` during this
check. Use two controlled X identities and do not publish to X:

1. Sign in as A; create an AI Studio conversation, a queue draft, a dry run,
   and a Trend Radar report. Save their IDs.
2. Log out completely. Confirm the dashboard remounts before another user
   signs in; AI Studio closes its active event stream on unmount.
3. Sign in as B. Lists must be empty (or contain only B's existing data), and
   direct requests to A's queue, run, and conversation IDs must return `404`.
4. Create B data, log out, and sign in as A again. A must recover only A's
   original records and never see B's records.

The backend authorization checks, rather than frontend filtering, enforce
this boundary. The automated TestClient smoke covers the same A → logout → B
→ A flow for each build.

## Updating

```sh
git pull
make prod-build
make prod-up
make prod-health
```

Use `make prod-logs` to inspect logs. The production Compose file rotates
container logs; runtime artifacts remain under `backend/` and are ignored by
Git.
