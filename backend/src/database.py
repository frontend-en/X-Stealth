"""PostgreSQL persistence for application state.

The application deliberately keeps browser session state on disk. Business state
and the ownership index for downloadable artifacts live in PostgreSQL.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Iterable

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


TENANT_STATE_TABLES = frozenset(
    {
        "queue_items",
        "runs",
        "agent_events",
        "funnel_events",
        "conversations",
        "chat_messages",
        "pipeline_runs",
        "pipeline_agent_configs",
        "products",
        "trend_reports",
        "artifact_records",
        "x_accounts",
    }
)
SYSTEM_STATE_TABLES = frozenset(
    {"users", "auth_sessions", "oauth_transactions"}
)
STATE_TABLES = TENANT_STATE_TABLES | SYSTEM_STATE_TABLES
PUBLISH_LEASE = timedelta(minutes=5)


class PostgresStore:
    """Small synchronous repository shared by the API and scheduler services."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._schema_ready = False

    def bootstrap(self) -> None:
        """Apply schema and ownership migration atomically before the store is cached."""
        if self._schema_ready:
            return
        with self._connect() as connection, connection.cursor() as cursor:
            self._create_additive_schema(cursor)
            self._apply_tenant_ownership(cursor)
        self._schema_ready = True

    def ensure_schema(self) -> None:
        """Bootstrap an empty or already tenant-owned database."""
        self.bootstrap()

    def ensure_trend_reports_schema(self) -> None:
        """Trend Radar uses the same atomic application schema bootstrap."""
        self.ensure_schema()

    @staticmethod
    def _create_additive_schema(cursor) -> None:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS queue_items (
                id TEXT PRIMARY KEY,
                payload JSONB NOT NULL,
                created_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ,
                status TEXT NOT NULL,
                scheduled_for TIMESTAMPTZ,
                user_id TEXT,
                x_account_id TEXT
            );
            CREATE INDEX IF NOT EXISTS queue_items_created_at_idx
                ON queue_items (created_at DESC);
            CREATE INDEX IF NOT EXISTS queue_items_due_idx
                ON queue_items (status, scheduled_for);

            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                queue_item_id TEXT,
                payload JSONB NOT NULL,
                started_at TIMESTAMPTZ,
                status TEXT NOT NULL,
                mode TEXT NOT NULL,
                user_id TEXT,
                x_account_id TEXT
            );
            CREATE INDEX IF NOT EXISTS runs_queue_item_idx
                ON runs (queue_item_id, started_at DESC);
            CREATE INDEX IF NOT EXISTS runs_publish_idx
                ON runs (mode, status, started_at DESC);

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE UNIQUE INDEX IF NOT EXISTS users_x_user_id_idx
                ON users ((payload->>'xUserId'));
            CREATE TABLE IF NOT EXISTS auth_sessions (
                id TEXT PRIMARY KEY,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS auth_sessions_token_hash_idx
                ON auth_sessions ((payload->>'tokenHash'));
            CREATE TABLE IF NOT EXISTS oauth_transactions (
                id TEXT PRIMARY KEY,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS oauth_transactions_state_hash_idx
                ON oauth_transactions ((payload->>'stateHash'));
            CREATE TABLE IF NOT EXISTS x_accounts (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS agent_events (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                event_time TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS funnel_events (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                event_time TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                session_number INTEGER NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                deleted_at TIMESTAMPTZ
            );
            CREATE TABLE IF NOT EXISTS conversation_session_counters (
                user_id TEXT PRIMARY KEY,
                last_value INTEGER NOT NULL CHECK (last_value >= 1)
            );
            CREATE INDEX IF NOT EXISTS conversations_updated_idx
                ON conversations (updated_at DESC);
            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                conversation_id TEXT NOT NULL
                    REFERENCES conversations(id) ON DELETE CASCADE,
                payload JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );
            CREATE INDEX IF NOT EXISTS chat_messages_conversation_idx
                ON chat_messages (conversation_id, created_at);
            CREATE TABLE IF NOT EXISTS pipeline_runs (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                conversation_id TEXT NOT NULL
                    REFERENCES conversations(id) ON DELETE CASCADE,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS pipeline_runs_conversation_idx
                ON pipeline_runs (conversation_id, updated_at DESC);
            CREATE TABLE IF NOT EXISTS pipeline_agent_configs (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            );
            CREATE INDEX IF NOT EXISTS pipeline_agent_configs_updated_idx
                ON pipeline_agent_configs (updated_at DESC);
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                payload JSONB NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trend_reports (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                report_date DATE NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS trend_reports_created_idx
                ON trend_reports (created_at DESC);
            CREATE TABLE IF NOT EXISTS x_radar_signals (
                id TEXT PRIMARY KEY,
                observed_at TIMESTAMPTZ NOT NULL,
                payload JSONB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS x_radar_signals_observed_idx ON x_radar_signals (observed_at DESC);
            CREATE TABLE IF NOT EXISTS x_radar_budget (
                day DATE PRIMARY KEY,
                reserved_milliusd INTEGER NOT NULL CHECK (reserved_milliusd >= 0)
            );
            CREATE TABLE IF NOT EXISTS x_radar_leases (
                name TEXT PRIMARY KEY,
                expires_at TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS artifact_records (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payload JSONB NOT NULL,
                artifact_type TEXT NOT NULL,
                path TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );
            CREATE TABLE IF NOT EXISTS publish_locks (
                name TEXT PRIMARY KEY,
                acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            DROP TABLE IF EXISTS legacy_imports;
            """
        )
        for table in TENANT_STATE_TABLES:
            cursor.execute(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS user_id TEXT"
            )
        cursor.execute(
            "ALTER TABLE queue_items ADD COLUMN IF NOT EXISTS x_account_id TEXT"
        )
        cursor.execute("ALTER TABLE queue_items ADD COLUMN IF NOT EXISTS studio_draft_key TEXT")
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS queue_items_studio_draft_idx "
            "ON queue_items (user_id, studio_draft_key) WHERE studio_draft_key IS NOT NULL"
        )
        cursor.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS x_account_id TEXT")
        cursor.execute("ALTER TABLE publish_locks ADD COLUMN IF NOT EXISTS owner TEXT")
        cursor.execute(
            """
            INSERT INTO schema_migrations (version)
            VALUES ('001_postgresql_state'), ('002_remove_legacy_file_storage'),
                   ('003_pipeline_agent_configs')
            ON CONFLICT DO NOTHING
            """
        )

    @staticmethod
    def _apply_tenant_ownership(cursor) -> None:
        ownerless = "(user_id IS NULL OR btrim(user_id) = '')"
        legacy_checks = " OR ".join(
            f"EXISTS (SELECT 1 FROM {table} WHERE {ownerless})"
            for table in sorted(TENANT_STATE_TABLES)
        )
        cursor.execute(f"SELECT {legacy_checks} AS has_legacy")
        has_legacy = bool(cursor.fetchone()["has_legacy"])
        if has_legacy:
            raise RuntimeError(
                "Ownerless tenant data cannot be reassigned automatically; "
                "start with a clean database."
            )

        PostgresStore._normalize_pipeline_agent_configs(cursor)

        cursor.execute(
            """
            INSERT INTO conversation_session_counters (user_id, last_value)
            SELECT user_id, MAX(session_number)
            FROM conversations
            GROUP BY user_id
            ON CONFLICT (user_id) DO UPDATE
            SET last_value = GREATEST(
                conversation_session_counters.last_value,
                EXCLUDED.last_value
            )
            """
        )

        for table in sorted(TENANT_STATE_TABLES):
            cursor.execute(
                f"ALTER TABLE {table} "
                f"DROP CONSTRAINT IF EXISTS {table}_user_id_nonempty"
            )
            cursor.execute(
                f"ALTER TABLE {table} ALTER COLUMN user_id SET NOT NULL"
            )
            cursor.execute(
                f"ALTER TABLE {table} "
                f"ADD CONSTRAINT {table}_user_id_nonempty "
                "CHECK (btrim(user_id) <> '')"
            )
            cursor.execute(
                f"ALTER TABLE {table} "
                f"DROP CONSTRAINT IF EXISTS {table}_user_id_id_idx"
            )
            cursor.execute(f"DROP INDEX IF EXISTS {table}_user_id_idx")
            cursor.execute(f"DROP INDEX IF EXISTS {table}_user_id_id_idx")
            cursor.execute(
                f"CREATE UNIQUE INDEX {table}_user_id_id_idx "
                f"ON {table} (user_id, id)"
            )

        cursor.execute(
            "ALTER TABLE conversations "
            "DROP CONSTRAINT IF EXISTS conversations_session_number_key"
        )
        cursor.execute(
            "ALTER TABLE conversations "
            "DROP CONSTRAINT IF EXISTS conversations_user_session_idx"
        )
        cursor.execute("DROP INDEX IF EXISTS conversations_user_session_idx")
        cursor.execute(
            "CREATE UNIQUE INDEX conversations_user_session_idx "
            "ON conversations (user_id, session_number)"
        )
        cursor.execute(
            "ALTER TABLE trend_reports "
            "DROP CONSTRAINT IF EXISTS trend_reports_report_date_key"
        )
        cursor.execute(
            "ALTER TABLE trend_reports "
            "DROP CONSTRAINT IF EXISTS trend_reports_user_date_idx"
        )
        cursor.execute("DROP INDEX IF EXISTS trend_reports_user_date_idx")
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS trend_reports_history_idx "
            "ON trend_reports (user_id, report_date)"
        )
        cursor.execute(
            "ALTER TABLE x_accounts "
            "DROP CONSTRAINT IF EXISTS x_accounts_x_user_id_active_idx"
        )
        cursor.execute("DROP INDEX IF EXISTS x_accounts_x_user_id_active_idx")
        cursor.execute(
            "CREATE UNIQUE INDEX x_accounts_x_user_id_active_idx "
            "ON x_accounts ((payload->>'xUserId')) "
            "WHERE (payload->>'status') = 'active'"
        )
        cursor.execute(
            """
            WITH migration AS (
                INSERT INTO schema_migrations (version) VALUES ('008_hold_unconfirmed_publications')
                ON CONFLICT DO NOTHING RETURNING version
            )
            UPDATE queue_items AS item SET status = 'publish_unknown', updated_at = NOW(),
                payload = jsonb_set(
                    jsonb_set(item.payload, '{status}', to_jsonb('publish_unknown'::text)),
                    '{updatedAt}', to_jsonb(NOW())
                )
            WHERE item.status = 'approved' AND EXISTS (SELECT 1 FROM migration)
                AND EXISTS (
                    SELECT 1 FROM runs AS run
                    WHERE run.queue_item_id = item.id AND run.user_id = item.user_id
                        AND run.mode = 'publish'
                        AND (item.updated_at IS NULL OR run.started_at >= item.updated_at)
                        AND (
                            (run.status = 'failed' AND run.payload->>'message' LIKE 'X did not confirm%%')
                            OR (run.status = 'running' AND run.started_at <= NOW() - %s)
                        )
                )
            """,
            (PUBLISH_LEASE,),
        )
        cursor.execute(
            """
            INSERT INTO schema_migrations (version)
            VALUES ('004_tenant_ownership'),
                   ('005_tenant_ownership_hardening'),
                   ('006_pipeline_agent_config_ids'),
                   ('007_product_catalog')
            ON CONFLICT DO NOTHING
            """
        )

    @staticmethod
    def _normalize_pipeline_agent_configs(cursor) -> None:
        """Normalize legacy logical IDs while deterministically retiring duplicates.

        A partially migrated owner-prefixed row is authoritative over its stale
        logical-ID predecessor.  Both statements run inside the bootstrap
        transaction, so a later constraint or schema failure restores every row.
        """
        normalized_rows = """
            SELECT
                id AS source_id,
                user_id,
                updated_at,
                CASE
                    WHEN NULLIF(btrim(payload->>'agentId'), '') IS NOT NULL THEN
                        CASE
                            WHEN btrim(payload->>'agentId') LIKE
                                 'pipeline-agent-config:' || user_id || ':%'
                            THEN substring(
                                btrim(payload->>'agentId')
                                FROM char_length('pipeline-agent-config:' || user_id || ':') + 1
                            )
                            ELSE btrim(payload->>'agentId')
                        END
                    WHEN id LIKE 'pipeline-agent-config:' || user_id || ':%'
                    THEN substring(
                        id FROM char_length('pipeline-agent-config:' || user_id || ':') + 1
                    )
                    ELSE id
                END AS agent_id
            FROM pipeline_agent_configs
        """
        cursor.execute(
            f"""
            WITH normalized AS ({normalized_rows}),
            targets AS (
                SELECT *, 'pipeline-agent-config:' || user_id || ':' || agent_id AS target_id
                FROM normalized
            ),
            ranked AS (
                SELECT *, row_number() OVER (
                    PARTITION BY user_id, target_id
                    ORDER BY (source_id = target_id) DESC, updated_at DESC, source_id DESC
                ) AS preference
                FROM targets
            )
            DELETE FROM pipeline_agent_configs AS config
            USING ranked
            WHERE config.id = ranked.source_id
              AND ranked.preference > 1
            """
        )
        cursor.execute(
            f"""
            WITH normalized AS ({normalized_rows}),
            targets AS (
                SELECT *, 'pipeline-agent-config:' || user_id || ':' || agent_id AS target_id
                FROM normalized
            )
            UPDATE pipeline_agent_configs AS config
            SET id = targets.target_id,
                payload = config.payload || jsonb_build_object(
                    'id', targets.target_id,
                    'agentId', targets.agent_id,
                    'userId', targets.user_id
                )
            FROM targets
            WHERE config.id = targets.source_id
              AND (
                  config.id <> targets.target_id
                  OR config.payload->>'id' IS DISTINCT FROM targets.target_id
                  OR config.payload->>'agentId' IS DISTINCT FROM targets.agent_id
                  OR config.payload->>'userId' IS DISTINCT FROM targets.user_id
              )
            """
        )

    def upsert_queue_item(self, payload: dict[str, Any]) -> None:
        user_id = self._require_user_id(payload.get("userId"))
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO queue_items (id, payload, created_at, updated_at, status, scheduled_for, user_id, x_account_id)
                VALUES (%(id)s, %(payload)s, %(created)s, %(updated)s, %(status)s, %(scheduled)s, %(user_id)s, %(x_account_id)s)
                ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at,
                    status = EXCLUDED.status, scheduled_for = EXCLUDED.scheduled_for,
                    x_account_id = EXCLUDED.x_account_id
                WHERE queue_items.user_id = EXCLUDED.user_id
                """,
                self._queue_params(payload, user_id),
            )
            self._require_tenant_write(cursor, "queue_items", payload["id"])

    def insert_queue_item(self, payload: dict[str, Any]) -> bool:
        user_id = self._require_user_id(payload.get("userId"))
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO queue_items (id, payload, created_at, updated_at, status, scheduled_for, user_id, x_account_id)
                VALUES (%(id)s, %(payload)s, %(created)s, %(updated)s, %(status)s, %(scheduled)s, %(user_id)s, %(x_account_id)s)
                ON CONFLICT (id) DO NOTHING
                """,
                self._queue_params(payload, user_id),
            )
            return cursor.rowcount == 1

    def claim_studio_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Return the original draft, adopting a matching legacy row when possible."""
        user_id = self._require_user_id(payload.get("userId"))
        self.ensure_schema()
        values = self._queue_params(payload, user_id)
        values.update(source=payload["source"], text=payload["text"])
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (payload["id"],))
            cursor.execute(
                "SELECT payload FROM queue_items WHERE user_id = %(user_id)s AND studio_draft_key = %(id)s",
                values,
            )
            existing = cursor.fetchone()
            if existing:
                return existing["payload"]
            if payload["source"].startswith("ai_studio:"):
                cursor.execute(
                    """
                    UPDATE queue_items SET studio_draft_key = %(id)s
                    WHERE id = (
                        SELECT id FROM queue_items WHERE user_id = %(user_id)s AND studio_draft_key IS NULL
                            AND payload->>'source' = %(source)s AND payload->>'text' = %(text)s
                        ORDER BY created_at, id LIMIT 1 FOR UPDATE
                    ) RETURNING payload
                    """,
                    values,
                )
                legacy = cursor.fetchone()
                if legacy:
                    return legacy["payload"]
            cursor.execute(
                """
                INSERT INTO queue_items (
                    id, payload, created_at, updated_at, status, scheduled_for, user_id, x_account_id, studio_draft_key
                )
                VALUES (%(id)s, %(payload)s, %(created)s, %(updated)s, %(status)s, %(scheduled)s,
                    %(user_id)s, %(x_account_id)s, %(id)s)
                """,
                values,
            )
            return payload

    def replace_queue_item(self, payload: dict[str, Any], previous: dict[str, Any]) -> bool:
        user_id = self._require_user_id(payload.get("userId"))
        self.ensure_schema()
        params = self._queue_params(payload, user_id)
        params.update(previous_status=previous["status"], previous_updated=previous["updatedAt"])
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE queue_items SET payload = %(payload)s, updated_at = %(updated)s, status = %(status)s,
                    scheduled_for = %(scheduled)s, x_account_id = %(x_account_id)s
                WHERE id = %(id)s AND user_id = %(user_id)s
                    AND status = %(previous_status)s
                    AND updated_at IS NOT DISTINCT FROM %(previous_updated)s::timestamptz
                """,
                params,
            )
            return cursor.rowcount == 1

    def queue_items(
        self, limit: int, offset: int = 0, *, user_id: str
    ) -> tuple[list[dict[str, Any]], int]:
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) AS total FROM queue_items WHERE user_id = %s", (owner,))
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                "SELECT payload FROM queue_items WHERE user_id = %s "
                "ORDER BY created_at DESC NULLS LAST, id DESC LIMIT %s OFFSET %s",
                (owner, limit, offset),
            )
            return [row["payload"] for row in cursor.fetchall()], total

    def queue_item(self, item_id: str, *, user_id: str) -> dict[str, Any] | None:
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM queue_items WHERE id = %s AND user_id = %s",
                (item_id, owner),
            )
            row = cursor.fetchone()
            return row["payload"] if row else None

    def scheduler_due_queue_items(
        self, *, now: datetime, limit: int
    ) -> list[dict[str, Any]]:
        """Internal worker-only cross-tenant read of approved, due work."""
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM queue_items "
                "WHERE status = 'approved' "
                "AND scheduled_for IS NOT NULL AND scheduled_for <= %s "
                "ORDER BY scheduled_for ASC, created_at ASC NULLS LAST, id ASC "
                "LIMIT %s",
                (now, limit),
            )
            return [row["payload"] for row in cursor.fetchall()]

    def trend_radar_tenant_user_ids(self) -> list[str]:
        """Internal worker-only enumeration of application tenant IDs."""
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM users WHERE btrim(id) <> '' ORDER BY id"
            )
            return [str(row["id"]) for row in cursor.fetchall()]

    def reserve_x_radar_budget(self, day: date, amount: int, maximum: int) -> bool:
        if not 0 < amount <= maximum:
            return False
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO x_radar_budget AS budget (day, reserved_milliusd) VALUES (%s, %s)
                ON CONFLICT (day) DO UPDATE SET reserved_milliusd = budget.reserved_milliusd + EXCLUDED.reserved_milliusd
                WHERE budget.reserved_milliusd + EXCLUDED.reserved_milliusd <= %s""",
                (day, amount, maximum),
            )
            return cursor.rowcount == 1

    def x_radar_reserved_budget(self, day: date) -> int:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT reserved_milliusd FROM x_radar_budget WHERE day = %s", (day,))
            row = cursor.fetchone()
            return row["reserved_milliusd"] if row else 0

    def claim_x_radar_lease(self, name: str, duration: timedelta) -> bool:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO x_radar_leases AS lease (name, expires_at) VALUES (%s, NOW() + %s)
                ON CONFLICT (name) DO UPDATE SET expires_at = EXCLUDED.expires_at WHERE lease.expires_at <= NOW()""",
                (name, duration),
            )
            return cursor.rowcount == 1

    def save_x_radar_signals(self, signals: list[tuple[str, datetime, dict[str, Any]]], *, immutable: bool = False) -> None:
        if not signals:
            return
        with self._connect() as connection, connection.cursor() as cursor:
            insert = "INSERT INTO x_radar_signals AS signal (id, observed_at, payload) VALUES (%s, %s, %s)"
            conflict = "ON CONFLICT (id) DO NOTHING" if immutable else (
                "ON CONFLICT (id) DO UPDATE SET observed_at = EXCLUDED.observed_at, payload = EXCLUDED.payload "
                "WHERE signal.observed_at <= EXCLUDED.observed_at"
            )
            cursor.executemany(f"{insert} {conflict}", [(key, timestamp, Jsonb(payload)) for key, timestamp, payload in signals])

    def list_x_radar_signals(self, prefix: str, since: datetime, limit: int) -> list[dict[str, Any]]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT payload FROM x_radar_signals WHERE starts_with(id, %s) AND observed_at >= %s
                ORDER BY observed_at DESC, id LIMIT %s""", (prefix, since, limit),
            )
            return [row["payload"] for row in cursor.fetchall()]

    def prune_x_radar_signals(self, before: datetime) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM x_radar_signals WHERE observed_at < %s", (before,))

    def insert_trend_report(self, payload: dict[str, Any]) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO trend_reports (id, user_id, payload, report_date, created_at, status)
                VALUES (%s, %s, %s, %s, %s, 'running') ON CONFLICT (id) DO NOTHING
                """,
                (payload["id"], self._require_user_id(payload["userId"]), Jsonb(payload),
                 payload["reportDate"], payload["createdAt"]),
            )
            return cursor.rowcount == 1

    def finish_trend_report(self, payload: dict[str, Any]) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE trend_reports SET payload = %s, status = %s
                WHERE id = %s AND user_id = %s AND status = 'running'
                """,
                (Jsonb(payload), payload["status"], payload["id"], self._require_user_id(payload["userId"])),
            )
            return cursor.rowcount == 1

    def latest_trend_result(self, *, user_id: str, report_date: str | None = None) -> dict[str, Any] | None:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT payload FROM trend_reports WHERE user_id = %s
                    AND status = ANY(%s) AND (%s::date IS NULL OR report_date = %s::date)
                ORDER BY (status = 'completed') DESC, created_at DESC, id DESC LIMIT 1
                """,
                (self._require_user_id(user_id),
                 ["completed"] if report_date else ["completed", "insufficient_data"], report_date, report_date),
            )
            row = cursor.fetchone()
            return row["payload"] if row else None

    def upsert_run(self, payload: dict[str, Any]) -> None:
        user_id = self._require_user_id(payload.get("userId"))
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO runs (id, queue_item_id, payload, started_at, status, mode, user_id, x_account_id)
                VALUES (%(id)s, %(queue_item_id)s, %(payload)s, %(started_at)s, %(status)s, %(mode)s, %(user_id)s, %(x_account_id)s)
                ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, status = EXCLUDED.status,
                    x_account_id = EXCLUDED.x_account_id
                WHERE runs.user_id = EXCLUDED.user_id""",
                {
                    "id": payload["id"],
                    "queue_item_id": payload.get("queueItemId"),
                    "payload": Jsonb(payload),
                    "started_at": payload.get("startedAt"),
                    "status": payload["status"],
                    "mode": payload["mode"],
                    "user_id": user_id,
                    "x_account_id": payload.get("xAccountId"),
                },
            )
            self._require_tenant_write(cursor, "runs", payload["id"])

    def runs(self, *, user_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            query = (
                "SELECT payload FROM runs WHERE user_id = %s "
                "ORDER BY started_at DESC NULLS LAST, id DESC"
            )
            params: list[Any] = [owner]
            if limit is not None:
                query += " LIMIT %s"
                params.append(limit)
            cursor.execute(query, params)
            return [row["payload"] for row in cursor.fetchall()]

    def x_accounts(self, *, user_id: str) -> list[dict[str, Any]]:
        """Return only X accounts owned by one authenticated user."""
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM x_accounts WHERE user_id = %s ORDER BY id",
                (owner,),
            )
            return [row["payload"] for row in cursor.fetchall()]

    def x_account(self, account_id: str, *, user_id: str) -> dict[str, Any] | None:
        """Return one X account only when its persisted owner matches."""
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT payload FROM x_accounts WHERE id = %s AND user_id = %s",
                (account_id, owner),
            )
            row = cursor.fetchone()
            return row["payload"] if row else None

    def auth_oauth_transaction_by_state_hash(self, state_hash: str) -> dict[str, Any] | None:
        """Internal OAuth callback lookup; no authenticated owner exists yet."""
        return self._auth_payload_lookup("oauth_transactions", "stateHash", state_hash)

    def auth_session_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        """Internal session lookup; resolves the owner from an opaque cookie hash."""
        return self._auth_payload_lookup("auth_sessions", "tokenHash", token_hash)

    def auth_user_by_x_user_id(self, x_user_id: str) -> dict[str, Any] | None:
        """Internal login lookup used before the application user ID is known."""
        return self._auth_payload_lookup("users", "xUserId", x_user_id)

    def auth_x_account_by_x_user_id(self, x_user_id: str) -> dict[str, Any] | None:
        """Internal OAuth callback-only cross-tenant account lookup."""
        return self._auth_payload_lookup("x_accounts", "xUserId", x_user_id)

    def claim_publish_lock(self, owner: str) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO publish_locks (name, owner) VALUES ('publisher', %s)
                ON CONFLICT (name) DO UPDATE SET owner = EXCLUDED.owner, acquired_at = NOW()
                WHERE publish_locks.acquired_at <= NOW() - %s
                RETURNING name
                """,
                (owner, PUBLISH_LEASE),
            )
            return cursor.fetchone() is not None

    def release_publish_lock(self, owner: str) -> None:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM publish_locks WHERE name = 'publisher' AND owner = %s", (owner,))

    def renew_publish_lock(self, owner: str) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE publish_locks SET acquired_at = NOW()
                WHERE name = 'publisher' AND owner = %s AND acquired_at > NOW() - %s
                """,
                (owner, PUBLISH_LEASE),
            )
            return cursor.rowcount == 1

    def publish_locked(self) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM publish_locks
                    WHERE name = 'publisher' AND acquired_at > NOW() - %s
                ) AS locked
                """,
                (PUBLISH_LEASE,),
            )
            return bool(cursor.fetchone()["locked"])

    def upsert(self, table: str, payload: dict[str, Any], **columns: Any) -> None:
        self.ensure_schema()
        self._validate_table(table)
        if table == "queue_items":
            self.upsert_queue_item(payload)
            return
        if table == "runs":
            self.upsert_run(payload)
            return

        if table in TENANT_STATE_TABLES:
            column_owner = columns.pop("user_id", None)
            payload_owner = payload.get("userId")
            if column_owner and payload_owner and column_owner != payload_owner:
                raise ValueError("user_id column does not match payload userId")
            columns = {"user_id": self._require_user_id(payload_owner or column_owner), **columns}

        column_names = ["id", "payload", *columns]
        values = {"id": payload["id"], "payload": Jsonb(payload), **columns}
        updates = ", ".join(
            f"{name} = EXCLUDED.{name}" for name in column_names if name not in {"id", "user_id"}
        )
        placeholders = ", ".join(f"%({name})s" for name in column_names)
        conflict = f"ON CONFLICT (id) DO UPDATE SET {updates}"
        if table in TENANT_STATE_TABLES:
            conflict += f" WHERE {table}.user_id = EXCLUDED.user_id"
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} ({', '.join(column_names)}) VALUES ({placeholders}) {conflict}",
                values,
            )
            if table in TENANT_STATE_TABLES:
                self._require_tenant_write(cursor, table, payload["id"])

    def get(
        self, table: str, record_id: str, *, user_id: str | None = None
    ) -> dict[str, Any] | None:
        self.ensure_schema()
        self._validate_table(table)
        scope, parameters = self._read_scope(table, user_id)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"SELECT payload FROM {table} WHERE id = %s{scope}",
                (record_id, *parameters),
            )
            row = cursor.fetchone()
            return row["payload"] if row else None

    def list(
        self,
        table: str,
        *,
        user_id: str | None = None,
        limit: int | None = None,
        offset: int = 0,
        order_by: str = "id",
    ) -> list[dict[str, Any]]:
        self.ensure_schema()
        self._validate_table(table)
        scope, owner_parameters = self._read_scope(table, user_id, where_prefix=True)
        query = f"SELECT payload FROM {table}{scope} ORDER BY {order_by}"
        parameters: list[Any] = list(owner_parameters)
        if limit is not None:
            query += " LIMIT %s OFFSET %s"
            parameters.extend((limit, offset))
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(query, parameters)
            return [row["payload"] for row in cursor.fetchall()]

    def count(
        self,
        table: str,
        *,
        user_id: str | None = None,
        where: str = "",
        parameters: Iterable[Any] = (),
    ) -> int:
        self.ensure_schema()
        self._validate_table(table)
        scope, owner_parameters = self._read_scope(table, user_id, where_prefix=True)
        extra_where = where.strip()
        if extra_where:
            if extra_where.upper().startswith("WHERE "):
                extra_where = extra_where[6:]
            scope += (" AND " if scope else " WHERE ") + f"({extra_where})"
        query_parameters = [*owner_parameters, *parameters]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) AS total FROM {table}{scope}", query_parameters)
            return int(cursor.fetchone()["total"])

    def next_conversation_session_number(self, user_id: str) -> int:
        owner = self._require_user_id(user_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO conversation_session_counters (user_id, last_value)
                VALUES (%s, 1)
                ON CONFLICT (user_id) DO UPDATE
                SET last_value = conversation_session_counters.last_value + 1
                RETURNING last_value AS value
                """,
                (owner,),
            )
            return int(cursor.fetchone()["value"])

    def _auth_payload_lookup(
        self, table: str, payload_key: str, value: str
    ) -> dict[str, Any] | None:
        if table not in {"oauth_transactions", "auth_sessions", "users", "x_accounts"}:
            raise ValueError(f"Unsupported internal auth lookup table: {table}")
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"SELECT payload FROM {table} WHERE payload->>%s = %s LIMIT 1",
                (payload_key, value),
            )
            row = cursor.fetchone()
            return row["payload"] if row else None

    def _connect(self):
        return psycopg.connect(self.database_url, row_factory=dict_row)

    @staticmethod
    def _queue_params(payload: dict[str, Any], user_id: str) -> dict[str, Any]:
        return {
            "id": payload["id"],
            "payload": Jsonb(payload),
            "created": payload.get("createdAt"),
            "updated": payload.get("updatedAt"),
            "status": payload["status"],
            "scheduled": payload.get("scheduledFor"),
            "user_id": user_id,
            "x_account_id": payload.get("xAccountId"),
        }

    @classmethod
    def _read_scope(
        cls, table: str, user_id: str | None, *, where_prefix: bool = False
    ) -> tuple[str, tuple[str, ...]]:
        if table in TENANT_STATE_TABLES:
            owner = cls._require_user_id(user_id)
            prefix = " WHERE" if where_prefix else " AND"
            return f"{prefix} user_id = %s", (owner,)
        if user_id is not None:
            raise ValueError(f"System table {table} does not accept a tenant user_id scope")
        return "", ()

    @staticmethod
    def _require_user_id(user_id: str | None) -> str:
        if not user_id or not user_id.strip():
            raise ValueError("A non-empty user_id is required for tenant-owned state")
        return user_id

    @staticmethod
    def _require_tenant_write(cursor, table: str, record_id: str) -> None:
        if getattr(cursor, "rowcount", 1) != 1:
            raise RuntimeError(
                f"Tenant owner conflict prevented write to {table} for id {record_id}"
            )

    @staticmethod
    def _validate_table(table: str) -> None:
        if table not in STATE_TABLES:
            raise ValueError(f"Unsupported persistence table: {table}")
