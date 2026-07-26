"""PostgreSQL persistence for application state.

The application deliberately keeps browser session state and generated artifacts on
disk.  Everything that represents business state is stored in PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


STATE_TABLES = frozenset(
    {
        "queue_items",
        "runs",
        "agent_events",
        "funnel_events",
        "conversations",
        "chat_messages",
        "pipeline_runs",
        "pipeline_agent_configs",
        "trend_reports",
        "users",
        "auth_sessions",
        "oauth_transactions",
        "x_accounts",
    }
)


class PostgresStore:
    """Small synchronous repository shared by the API and scheduler services."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self._schema_ready = False

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._connect() as connection, connection.cursor() as cursor:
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
                CREATE INDEX IF NOT EXISTS queue_items_created_at_idx ON queue_items (created_at DESC);
                CREATE INDEX IF NOT EXISTS queue_items_due_idx ON queue_items (status, scheduled_for);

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
                CREATE INDEX IF NOT EXISTS runs_queue_item_idx ON runs (queue_item_id, started_at DESC);
                CREATE INDEX IF NOT EXISTS runs_publish_idx ON runs (mode, status, started_at DESC);

                CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, payload JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
                CREATE UNIQUE INDEX IF NOT EXISTS users_x_user_id_idx ON users ((payload->>'xUserId'));
                CREATE TABLE IF NOT EXISTS auth_sessions (id TEXT PRIMARY KEY, payload JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
                CREATE INDEX IF NOT EXISTS auth_sessions_token_hash_idx ON auth_sessions ((payload->>'tokenHash'));
                CREATE TABLE IF NOT EXISTS oauth_transactions (id TEXT PRIMARY KEY, payload JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
                CREATE INDEX IF NOT EXISTS oauth_transactions_state_hash_idx ON oauth_transactions ((payload->>'stateHash'));
                CREATE TABLE IF NOT EXISTS x_accounts (id TEXT PRIMARY KEY, payload JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());
                CREATE UNIQUE INDEX IF NOT EXISTS x_accounts_x_user_id_active_idx ON x_accounts ((payload->>'xUserId')) WHERE (payload->>'status') = 'active';

                CREATE TABLE IF NOT EXISTS agent_events (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    event_time TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE IF NOT EXISTS funnel_events (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    event_time TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    session_number INTEGER NOT NULL UNIQUE,
                    updated_at TIMESTAMPTZ NOT NULL,
                    deleted_at TIMESTAMPTZ
                );
                CREATE SEQUENCE IF NOT EXISTS conversation_session_number_seq;
                CREATE INDEX IF NOT EXISTS conversations_updated_idx ON conversations (updated_at DESC);
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS chat_messages_conversation_idx ON chat_messages (conversation_id, created_at);
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS pipeline_runs_conversation_idx ON pipeline_runs (conversation_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS pipeline_agent_configs (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL
                );
                CREATE INDEX IF NOT EXISTS pipeline_agent_configs_updated_idx ON pipeline_agent_configs (updated_at DESC);
                CREATE TABLE IF NOT EXISTS trend_reports (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    report_date DATE NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS trend_reports_created_idx ON trend_reports (created_at DESC);
                CREATE TABLE IF NOT EXISTS publish_locks (
                    name TEXT PRIMARY KEY,
                    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                DROP TABLE IF EXISTS legacy_imports;
                """
            )
            cursor.execute("ALTER TABLE queue_items ADD COLUMN IF NOT EXISTS user_id TEXT")
            cursor.execute("ALTER TABLE queue_items ADD COLUMN IF NOT EXISTS x_account_id TEXT")
            cursor.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS user_id TEXT")
            cursor.execute("ALTER TABLE runs ADD COLUMN IF NOT EXISTS x_account_id TEXT")
            cursor.execute("CREATE INDEX IF NOT EXISTS queue_items_user_idx ON queue_items (user_id, created_at DESC)")
            cursor.execute("CREATE INDEX IF NOT EXISTS runs_user_idx ON runs (user_id, started_at DESC)")
            cursor.execute(
                "INSERT INTO schema_migrations (version) VALUES ('001_postgresql_state') ON CONFLICT DO NOTHING"
            )
            cursor.execute(
                "INSERT INTO schema_migrations (version) VALUES ('002_remove_legacy_file_storage') ON CONFLICT DO NOTHING"
            )
            cursor.execute(
                "INSERT INTO schema_migrations (version) VALUES ('003_pipeline_agent_configs') ON CONFLICT DO NOTHING"
            )
        self._schema_ready = True

    def ensure_trend_reports_schema(self) -> None:
        """Apply the additive Trend Radar table independently of an already warmed schema cache."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS trend_reports (
                    id TEXT PRIMARY KEY,
                    payload JSONB NOT NULL,
                    report_date DATE NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS trend_reports_created_idx ON trend_reports (created_at DESC);
                """
            )

    def migrate_legacy_owner(self, x_user_id: str | None) -> None:
        """Assign pre-OAuth queue and run rows to the explicitly configured owner."""
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM queue_items WHERE user_id IS NULL) OR EXISTS (SELECT 1 FROM runs WHERE user_id IS NULL) AS has_legacy")
            if not cursor.fetchone()["has_legacy"]:
                return
            if not x_user_id:
                raise RuntimeError("LEGACY_OWNER_X_USER_ID is required before migrating shared legacy data.")
            user_id = f"user-{x_user_id}"
            cursor.execute(
                "INSERT INTO users (id, payload) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING",
                (user_id, Jsonb({"id": user_id, "xUserId": x_user_id, "username": "legacy-owner", "name": "Legacy owner"})),
            )
            cursor.execute("UPDATE queue_items SET user_id = %s, payload = payload || jsonb_build_object('userId', %s) WHERE user_id IS NULL", (user_id, user_id))
            cursor.execute("UPDATE runs SET user_id = %s, payload = payload || jsonb_build_object('userId', %s) WHERE user_id IS NULL", (user_id, user_id))

    def upsert_queue_item(self, payload: dict[str, Any]) -> None:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO queue_items (id, payload, created_at, updated_at, status, scheduled_for, user_id, x_account_id)
                VALUES (%(id)s, %(payload)s, %(created)s, %(updated)s, %(status)s, %(scheduled)s, %(user_id)s, %(x_account_id)s)
                ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, updated_at = EXCLUDED.updated_at,
                    status = EXCLUDED.status, scheduled_for = EXCLUDED.scheduled_for, user_id = EXCLUDED.user_id, x_account_id = EXCLUDED.x_account_id
                """,
                self._queue_params(payload),
            )

    def queue_items(self, limit: int, offset: int = 0, user_id: str | None = None) -> tuple[list[dict[str, Any]], int]:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            where = " WHERE user_id = %s" if user_id else ""
            params: list[Any] = [user_id] if user_id else []
            cursor.execute(f"SELECT COUNT(*) AS total FROM queue_items{where}", params)
            total = int(cursor.fetchone()["total"])
            cursor.execute(
                f"SELECT payload FROM queue_items{where} ORDER BY created_at DESC NULLS LAST, id DESC LIMIT %s OFFSET %s",
                (*params, limit, offset),
            )
            return [row["payload"] for row in cursor.fetchall()], total

    def queue_item(self, item_id: str, user_id: str | None = None) -> dict[str, Any] | None:
        if not user_id:
            return self.get("queue_items", item_id)
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT payload FROM queue_items WHERE id = %s AND user_id = %s", (item_id, user_id))
            row = cursor.fetchone()
            return row["payload"] if row else None

    def upsert_run(self, payload: dict[str, Any]) -> None:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO runs (id, queue_item_id, payload, started_at, status, mode, user_id, x_account_id)
                VALUES (%(id)s, %(queue_item_id)s, %(payload)s, %(started_at)s, %(status)s, %(mode)s, %(user_id)s, %(x_account_id)s)
                ON CONFLICT (id) DO UPDATE SET payload = EXCLUDED.payload, status = EXCLUDED.status""",
                {
                    "id": payload["id"], "queue_item_id": payload.get("queueItemId"), "payload": Jsonb(payload),
                    "started_at": payload.get("startedAt"), "status": payload["status"], "mode": payload["mode"],
                    "user_id": payload.get("userId"), "x_account_id": payload.get("xAccountId"),
                },
            )

    def runs(self, limit: int | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            query = "SELECT payload FROM runs"
            params: list[Any] = []
            if user_id:
                query += " WHERE user_id = %s"
                params.append(user_id)
            query += " ORDER BY started_at DESC NULLS LAST, id DESC"
            if limit is not None:
                query += " LIMIT %s"
                params.append(limit)
            cursor.execute(query, params)
            return [row["payload"] for row in cursor.fetchall()]

    def claim_publish_lock(self) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("INSERT INTO publish_locks (name) VALUES ('publisher') ON CONFLICT DO NOTHING RETURNING name")
            return cursor.fetchone() is not None

    def release_publish_lock(self) -> None:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM publish_locks WHERE name = 'publisher'")

    def publish_locked(self) -> bool:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT EXISTS (SELECT 1 FROM publish_locks WHERE name = 'publisher') AS locked")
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
        column_names = ["id", "payload", *columns]
        values = {"id": payload["id"], "payload": Jsonb(payload), **columns}
        updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in column_names if name != "id")
        placeholders = ", ".join(f"%({name})s" for name in column_names)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} ({', '.join(column_names)}) VALUES ({placeholders}) "
                f"ON CONFLICT (id) DO UPDATE SET {updates}",
                values,
            )

    def get(self, table: str, record_id: str) -> dict[str, Any] | None:
        self.ensure_schema()
        self._validate_table(table)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT payload FROM {table} WHERE id = %s", (record_id,))
            row = cursor.fetchone()
            return row["payload"] if row else None

    def list(self, table: str, *, limit: int | None = None, offset: int = 0, order_by: str = "id") -> list[dict[str, Any]]:
        self.ensure_schema()
        self._validate_table(table)
        query = f"SELECT payload FROM {table} ORDER BY {order_by}"
        parameters: list[Any] = []
        if limit is not None:
            query += " LIMIT %s OFFSET %s"
            parameters = [limit, offset]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(query, parameters)
            return [row["payload"] for row in cursor.fetchall()]

    def count(self, table: str, *, where: str = "", parameters: Iterable[Any] = ()) -> int:
        self.ensure_schema()
        self._validate_table(table)
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(f"SELECT COUNT(*) AS total FROM {table} {where}", list(parameters))
            return int(cursor.fetchone()["total"])

    def next_conversation_session_number(self) -> int:
        self.ensure_schema()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT GREATEST(nextval('conversation_session_number_seq'), "
                "COALESCE((SELECT MAX(session_number) + 1 FROM conversations), 1)) AS value"
            )
            return int(cursor.fetchone()["value"])

    def _connect(self):
        return psycopg.connect(self.database_url, row_factory=dict_row)

    @staticmethod
    def _queue_params(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": payload["id"], "payload": Jsonb(payload), "created": payload.get("createdAt"),
            "updated": payload.get("updatedAt"), "status": payload["status"], "scheduled": payload.get("scheduledFor"),
            "user_id": payload.get("userId"), "x_account_id": payload.get("xAccountId"),
        }

    @staticmethod
    def _validate_table(table: str) -> None:
        if table not in STATE_TABLES:
            raise ValueError(f"Unsupported persistence table: {table}")
