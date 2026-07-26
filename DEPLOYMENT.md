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
