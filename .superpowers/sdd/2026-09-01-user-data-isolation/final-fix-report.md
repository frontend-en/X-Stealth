# Final fix report: user-data isolation

Date: 2026-09-01
Branch: `codex/user-data-isolation`
Starting revision: `e467acc`
Final commit subject: `fix: close final tenant isolation gaps` (the immutable hash is reported after this report is committed)
Result: all five Important findings are fixed and GREEN; the low-risk minor findings are also fixed.

## Scope and safety

- Work was confined to `.worktrees/user-data-isolation`.
- The pre-fix baseline was 79 passing backend tests.
- No `.env`, `backend/auth.json`, cookies, tokens, logs, screenshots, traces, or private runtime contents were read, copied, or committed.
- Verification used only fake publishers. No request was made to X and no real publishing occurred.
- Safe defaults remain `DRY_RUN=true`, `POSTING_ENABLED=false`, and `HEADLESS=true` in settings and deployment examples.

## Finding 1: transactional legacy pipeline-config normalization

### Change

- Added `PostgresStore._normalize_pipeline_agent_configs()` and invoke it from the real ownership migration inside the same `ensure_schema()` transaction.
- Logical legacy IDs and payload `agentId` values are normalized to `pipeline-agent-config:<user_id>:<agent_id>` while preserving the logical `agentId` and owner `userId` in the payload.
- Duplicate resolution is deterministic: an already owner-prefixed physical row ranks ahead of a stale logical-ID row, then `updated_at` and source ID break remaining ties. Losers are deleted before winners are renamed, avoiding primary-key conflicts.
- Registered migration marker `006_pipeline_agent_config_ids`.
- Added a real PostgreSQL regression starting from a `d62a926`-shaped schema. It proves the owner-prefixed override wins a partially migrated duplicate, a legacy-only trend override survives normalization, and a subsequent authenticated FastAPI `PUT` persists and reads back the new value.
- The missing-owner case proves the complete migration transaction rolls back, including additive schema work and the attempted removal of the legacy table.

### TDD evidence

- RED: the real PostgreSQL gate returned the built-in `Trend Researcher` template instead of the legacy customized name after migration.
- GREEN: `PostgresMigrationIntegrationTests.test_migration_normalizes_legacy_configs_and_enforces_tenant_contract` passes against PostgreSQL 16.15 and verifies both normalized rows and the later API update.
- GREEN rollback: `PostgresMigrationIntegrationTests.test_missing_legacy_owner_rolls_back_the_entire_migration` passes.

## Finding 2: foreign queue action routes fail closed before side effects

### Change

- Added one shared owner-scoped preflight, `_owned_queue_item_or_404()`.
- Applied it at the start of all four action endpoints:
  - `POST /api/v1/runs/dry-run`
  - `POST /api/v1/runs/publish`
  - `POST /api/v1/agent/runs/dry-run`
  - `POST /api/v1/agent/runs/publish-request`
- The lookup runs before configuration checks, confirmations, locks, policy evaluation, run creation, queue mutation, or audit/event writes.
- A/B API coverage snapshots the complete in-memory store and publish-lock state, asserts one B-scoped lookup per request, a 404 response, and no state change.

### TDD evidence

- RED: the four endpoints returned `200`, `400`, `400`, and `200` for a foreign queue ID.
- GREEN: `TenantIsolationTests.test_foreign_queue_actions_404_after_one_lookup_without_side_effects` passes for all four endpoints.

## Finding 3: scheduler due selection happens in SQL

### Change

- Added the separately named internal repository method `scheduler_due_queue_items(now, limit)`.
- Its SQL filters `status = 'approved'`, non-null `scheduled_for`, and `scheduled_for <= now`, orders oldest-due first, and applies the requested limit in PostgreSQL.
- `SchedulerWorker.run_cycle(limit=...)` consumes only that internal method and continues to construct owner-bound services for each returned item.
- The existing `(status, scheduled_for)` due index is checked by the PostgreSQL integration test.
- Malformed scalar rows are guarded with `collections.abc.Mapping`, so one bad row is isolated rather than aborting the cycle.

### TDD evidence

- RED: the repository lacked the named method, `run_cycle()` rejected the small `limit`, and scalar rows raised an attribute error on `.get()`.
- GREEN SQL contract: `PostgresTenantRepositoryTests.test_scheduler_due_queue_items_filters_and_orders_in_sql`.
- GREEN starvation/fairness: `SchedulerWorkerTests.test_due_selection_ignores_more_than_two_hundred_newer_decoys_and_progresses_by_limit` uses 225 newer mixed decoys plus three due rows and makes one-item progress over three cycles.
- GREEN malformed-row isolation: `SchedulerWorkerTests.test_scalar_malformed_row_isolated_without_aborting_valid_due_item`.

## Finding 4: Trend cron is explicitly multi-tenant

### Change

- Added the separately named internal repository API `trend_radar_tenant_user_ids()`; it enumerates persisted nonblank application user IDs.
- Added `TrendRadarWorker`, which constructs a fresh owner-scoped `TrendRadarService` for each tenant.
- A failing owner is logged and does not prevent later owners from running. The process returns nonzero if any owner failed.
- Runtime owner selection no longer uses `LEGACY_OWNER_X_USER_ID`; that setting remains migration input only.
- Render, environment examples, and deployment documentation now describe the cron's persisted-tenant enumeration model.

### TDD evidence

- RED: the internal repository method and worker type did not exist.
- GREEN repository contract: `PostgresTenantRepositoryTests.test_trend_radar_tenant_user_ids_is_a_named_internal_enumeration`.
- GREEN failure isolation: `TrendRadarWorkerTests.test_enumerates_tenants_and_continues_after_one_owner_fails` proves owner A can fail while owner B still runs, and proves the migration-only legacy identity is never constructed as a runtime owner.

## Finding 5: committed PostgreSQL 16 integration gate

### Change

- Added `backend/tests/test_postgres_integration.py`.
- Normal unit discovery skips it unless `TEST_POSTGRES_DSN` is explicitly set.
- Every test creates an isolated random schema and drops only that schema during cleanup; it never drops a database.
- The gate loads a legacy `d62a926`-shaped schema/data set and verifies:
  - missing migration owner causes full rollback;
  - configured migration succeeds;
  - blank and null owners map exactly to the configured owner;
  - existing nonblank owners remain unchanged;
  - legacy pipeline configs normalize without losing customization and later API updates stick;
  - every tenant owner column is non-null and nonblank;
  - tenant conversation-session and trend-date uniqueness are enforced;
  - public owner-scoped queue reads isolate users;
  - cross-owner same-ID writes raise and cannot overwrite an existing payload;
  - required tenant and scheduler indexes have the expected definitions.

### PostgreSQL container and gate evidence

Initial sandboxed Docker access failed with named-pipe permission denial. The same dedicated Docker commands were rerun with the required sandbox escalation; the test was not weakened or skipped.

Container creation:

```powershell
docker run --rm -d --name x-stealth-pg16-final-gate -e POSTGRES_DB=tenant_gate -e POSTGRES_USER=gate_user -e POSTGRES_PASSWORD=gate_password -p 127.0.0.1::5432 postgres:16-alpine
```

Output:

```text
318dd58c79f3b6eb0eec50c7adb85e069e91ca25306983bc66fd607e83ecf308
```

Runtime evidence:

```powershell
docker exec x-stealth-pg16-final-gate pg_isready -U gate_user -d tenant_gate
docker exec x-stealth-pg16-final-gate postgres --version
docker port x-stealth-pg16-final-gate 5432/tcp
```

```text
/var/run/postgresql:5432 - accepting connections
postgres (PostgreSQL) 16.15
127.0.0.1:64857
```

Exact opt-in integration command:

```powershell
$env:TEST_POSTGRES_DSN='postgresql://gate_user:gate_password@127.0.0.1:64857/tenant_gate'; & 'G:\AI\non-replace\X Stealth AutoPoster\backend\.venv\Scripts\python.exe' -m unittest tests.test_postgres_integration -v
```

Final output:

```text
test_migration_normalizes_legacy_configs_and_enforces_tenant_contract ... ok
test_missing_legacy_owner_rolls_back_the_entire_migration ... ok

Ran 2 tests in 2.151s
OK
```

The `--rm` container was cleaned up after verification:

```powershell
docker stop x-stealth-pg16-final-gate
```

```text
x-stealth-pg16-final-gate
```

## Minor findings

- Run IDs and pipeline-run IDs now include `uuid4().hex`; frozen-clock tests prove two successive IDs are distinct.
- Conditional tenant upserts now inspect `cursor.rowcount` and raise a clear owner-conflict error when PostgreSQL's `ON CONFLICT ... WHERE owner` branch writes nothing. Coverage includes queue items, runs, and the generic tenant upsert path, plus parity in the in-memory fake.
- Scheduler scalar-row exception handling now checks `Mapping` before field access.
- `DEPLOYMENT.md` contains exact API-only migration, scheduler worker start, verification, restore, and PostgreSQL gate commands.
- The Makefile exposes `backend-tests` and `backend-postgres-integration`; `verify` includes backend tests.
- `render.yaml` was corrected to valid YAML by quoting profile values containing colons.

## Focused RED/GREEN run

The final focused unit bundle covered the action preflight, scheduler SQL and starvation behavior, malformed-row isolation, Trend enumeration and failure isolation, explicit failed writes, and UUID IDs:

```powershell
& 'G:\AI\non-replace\X Stealth AutoPoster\backend\.venv\Scripts\python.exe' -m unittest -v `
  tests.test_tenant_isolation.TenantIsolationTests.test_foreign_queue_actions_404_after_one_lookup_without_side_effects `
  tests.test_tenant_isolation.PostgresTenantRepositoryTests.test_scheduler_due_queue_items_filters_and_orders_in_sql `
  tests.test_scheduler_worker.SchedulerWorkerTests.test_due_selection_ignores_more_than_two_hundred_newer_decoys_and_progresses_by_limit `
  tests.test_scheduler_worker.SchedulerWorkerTests.test_scalar_malformed_row_isolated_without_aborting_valid_due_item `
  tests.test_tenant_isolation.PostgresTenantRepositoryTests.test_trend_radar_tenant_user_ids_is_a_named_internal_enumeration `
  tests.test_trend_radar_worker.TrendRadarWorkerTests.test_enumerates_tenants_and_continues_after_one_owner_fails `
  tests.test_tenant_isolation.PostgresTenantRepositoryTests.test_all_conditional_tenant_upserts_report_owner_conflicts `
  tests.test_pipeline.PipelineTests.test_pipeline_run_ids_remain_unique_when_the_clock_is_frozen `
  tests.test_scheduler_worker.SchedulerWorkerTests.test_run_ids_remain_unique_when_the_clock_is_frozen
```

```text
Ran 9 tests
OK
```

Finding 1's two focused tests are the real PostgreSQL gate shown above. Together these give focused GREEN evidence for every Important finding.

## Full verification

Backend discovery with the opt-in PostgreSQL gate enabled (no skipped integration tests):

```powershell
$env:TEST_POSTGRES_DSN='postgresql://gate_user:gate_password@127.0.0.1:64857/tenant_gate'; & 'G:\AI\non-replace\X Stealth AutoPoster\backend\.venv\Scripts\python.exe' -m unittest discover -s tests -v
```

```text
Ran 89 tests in 6.915s
OK
```

Backend compilation:

```powershell
& 'G:\AI\non-replace\X Stealth AutoPoster\backend\.venv\Scripts\python.exe' -m compileall src
```

```text
Listing 'src'...
Listing 'src\\agent'...
Listing 'src\\api'...
Listing 'src\\services'...
exit code 0
```

Frontend production build:

```powershell
npm.cmd run build
```

```text
vite v7.3.1 building client environment for production...
2158 modules transformed.
built in 8.09s
exit code 0
```

Safe-default and deployment-YAML validation:

```text
SAFE_DEFAULTS_AND_YAML_OK
```

This check instantiated the settings defaults, asserted all three safe flags in `.env.example`, parsed `render.yaml` and `docker-compose.yml`, and asserted both Render services keep safe runtime values.

Final whitespace validation is run after this report is added and its result is recorded in the completion response; the pre-report tree already passed `git diff --check` with exit code 0 (Git emitted only line-ending conversion notices).

## Deployment and operator wiring

- `DEPLOYMENT.md` now provides the exact `docker compose run --rm --no-deps api python -m src.api.migrate` API-only migration command.
- It provides the exact scheduler worker command, direct Render worker start command, backup/restore commands, and the opt-in PG16 gate invocation.
- Render's cron invokes the tenant-enumerating Trend worker and retains `LEGACY_OWNER_X_USER_ID` only as migration configuration on services that can bootstrap schema.
- Compose explicitly sets safe headless/nonpublishing values and passes the legacy migration setting to the worker that may bootstrap.

## Files changed

- `.env.example`
- `.env.prod.example`
- `DEPLOYMENT.md`
- `Makefile`
- `backend/src/agent/pipeline.py`
- `backend/src/api/app.py`
- `backend/src/database.py`
- `backend/src/scheduler_worker.py`
- `backend/src/services/run_service.py`
- `backend/src/trend_radar_worker.py`
- `backend/tests/fakes.py`
- `backend/tests/test_pipeline.py`
- `backend/tests/test_postgres_integration.py` (new)
- `backend/tests/test_scheduler_worker.py`
- `backend/tests/test_tenant_isolation.py`
- `backend/tests/test_trend_radar_worker.py` (new)
- `docker-compose.yml`
- `render.yaml`
- `.superpowers/sdd/2026-09-01-user-data-isolation/final-fix-report.md` (new)

## Self-review

- Authenticated routes continue to use owner-scoped repository APIs; the only new cross-tenant reads are the separately named scheduler and Trend worker internals.
- Migration normalization is set-based, deterministic, idempotent, and inside the same transaction as ownership hardening.
- Foreign action preflight is early and singular, so not-found behavior cannot create runs/events or acquire the publish lock.
- Scheduler fairness no longer depends on an arbitrary global newest-row window.
- Trend work is isolated per owner and reports aggregate failure without stopping later tenants.
- Write-conflict checks fail loudly instead of reporting phantom success.
- UUID changes are local to internal record IDs and do not alter owner propagation or public schemas.
- The integration test uses a dynamic loopback port and test-only credentials, isolates state by schema, and leaves no running container.

## Concerns

- No blocker remains.
- The backend suite emits an existing Starlette `TestClient` deprecation warning; it does not affect correctness or the GREEN result.
- The PostgreSQL gate intentionally skips during ordinary discovery when `TEST_POSTGRES_DSN` is absent. CI/deployment verification must use the documented opt-in command (or `make backend-postgres-integration`) so the gate is actually exercised.
