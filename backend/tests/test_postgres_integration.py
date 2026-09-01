"""Opt-in PostgreSQL 16 migration and tenant-isolation integration gate.

Set TEST_POSTGRES_DSN to a disposable PostgreSQL database.  Each test uses and
removes a unique schema, so the configured database itself is not dropped.
"""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from src.agent.pipeline import PipelineStore
from src.api.app import (
    AUTH_COOKIE_NAME,
    PASSWORD_GATE_COOKIE_NAME,
    app,
    get_settings,
)
from src.api.auth import DashboardAuth
from src.config import Settings
from src.database import TENANT_STATE_TABLES, PostgresStore
from src.services.x_oauth import XOAuthService


POSTGRES_DSN = os.getenv("TEST_POSTGRES_DSN", "").strip()


@unittest.skipUnless(POSTGRES_DSN, "TEST_POSTGRES_DSN is not configured")
class PostgresMigrationIntegrationTests(unittest.TestCase):
    """Pressure-test the d62a926-shaped schema against a real PostgreSQL server."""

    def setUp(self) -> None:
        self.schema = f"tenant_gate_{uuid4().hex}"
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(f'CREATE SCHEMA "{self.schema}"')
        self.dsn = make_conninfo(
            POSTGRES_DSN,
            options=f"-csearch_path={self.schema}",
        )
        self._load_d62a926_schema()

    def tearDown(self) -> None:
        with psycopg.connect(POSTGRES_DSN, autocommit=True) as connection:
            connection.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')

    def test_missing_legacy_owner_rolls_back_the_entire_migration(self) -> None:
        self._seed_legacy_rows()
        store = PostgresStore(self.dsn)

        with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
            store.bootstrap(None)

        with psycopg.connect(self.dsn) as connection:
            artifact_table = connection.execute(
                "SELECT to_regclass('artifact_records') AS name"
            ).fetchone()[0]
            legacy_imports = connection.execute(
                "SELECT to_regclass('legacy_imports'), COUNT(*) FROM legacy_imports"
            ).fetchone()
            conversation_owner_column = connection.execute(
                """
                SELECT COUNT(*)
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'conversations'
                  AND column_name = 'user_id'
                """
            ).fetchone()[0]
            strategy = connection.execute(
                "SELECT id, user_id, payload->>'name' FROM pipeline_agent_configs WHERE id = 'strategy'"
            ).fetchone()
            recorded = connection.execute(
                "SELECT COUNT(*) FROM schema_migrations WHERE version = '004_tenant_ownership'"
            ).fetchone()[0]

        self.assertIsNone(artifact_table)
        self.assertEqual(legacy_imports, ("legacy_imports", 1))
        self.assertEqual(conversation_owner_column, 0)
        self.assertEqual(
            strategy,
            ("strategy", "user-legacy-x", "Stale legacy strategy"),
        )
        self.assertEqual(recorded, 0)
        self.assertFalse(store._schema_ready)

    def test_migration_normalizes_legacy_configs_and_enforces_tenant_contract(self) -> None:
        self._seed_legacy_rows()
        store = PostgresStore(self.dsn)

        store.bootstrap("  legacy-x  ")

        owner = "user-legacy-x"
        pipeline_store = PipelineStore(store, owner)
        strategy = pipeline_store.agent_config("strategy")
        trend = pipeline_store.agent_config("trend_research")
        self.assertIsNotNone(strategy)
        self.assertIsNotNone(trend)
        self.assertEqual(strategy.name, "Preferred migrated strategy")
        self.assertEqual(trend.name, "Legacy trend customization")

        update_payload = {
            "name": "Updated after migration",
            "russianName": strategy.russianName,
            "role": strategy.role,
            "description": strategy.description,
            "instructions": strategy.instructions,
        }
        dashboard_auth = DashboardAuth()
        gate = dashboard_auth.create_session(ttl_minutes=5)
        oauth = XOAuthService(Settings(), store).create_session(owner)
        headers = {
            "Cookie": (
                f"{PASSWORD_GATE_COOKIE_NAME}={gate}; "
                f"{AUTH_COOKIE_NAME}={oauth}"
            )
        }
        missing = object()
        previous_state = {
            state_name: getattr(app.state, state_name, missing)
            for state_name in ("dashboard_auth", "pipeline_orchestrators", "store")
        }
        app.state.store = store
        app.state.dashboard_auth = dashboard_auth
        app.state.pipeline_orchestrators = {}
        app.dependency_overrides[get_settings] = lambda: Settings(database_url=self.dsn)
        try:
            with TestClient(app) as client:
                updated = client.put(
                    "/api/v1/pipeline-agents/strategy",
                    json=update_payload,
                    headers=headers,
                )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["name"], "Updated after migration")
        finally:
            app.dependency_overrides.pop(get_settings, None)
            for state_name, previous in previous_state.items():
                if previous is missing and hasattr(app.state, state_name):
                    delattr(app.state, state_name)
                elif previous is not missing:
                    setattr(app.state, state_name, previous)
        self.assertEqual(
            PipelineStore(store, owner).agent_config("strategy").name,
            "Updated after migration",
        )

        with psycopg.connect(self.dsn) as connection:
            configs = connection.execute(
                """
                SELECT id, payload->>'id', payload->>'agentId', payload->>'userId', payload->>'name'
                FROM pipeline_agent_configs
                ORDER BY id
                """
            ).fetchall()
            ownerless = {
                table: connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id IS NULL OR btrim(user_id) = ''"
                ).fetchone()[0]
                for table in TENANT_STATE_TABLES
            }
            queue_owners = connection.execute(
                "SELECT id, user_id, payload->>'userId' FROM queue_items ORDER BY id"
            ).fetchall()
            indexes = dict(
                connection.execute(
                    """
                    SELECT indexname, indexdef
                    FROM pg_indexes
                    WHERE schemaname = current_schema()
                    """
                ).fetchall()
            )

        self.assertEqual(
            configs,
            [
                (
                    f"pipeline-agent-config:{owner}:strategy",
                    f"pipeline-agent-config:{owner}:strategy",
                    "strategy",
                    owner,
                    "Updated after migration",
                ),
                (
                    f"pipeline-agent-config:{owner}:trend_research",
                    f"pipeline-agent-config:{owner}:trend_research",
                    "trend_research",
                    owner,
                    "Legacy trend customization",
                ),
            ],
        )
        self.assertTrue(all(count == 0 for count in ownerless.values()), ownerless)
        self.assertEqual(
            queue_owners,
            [
                ("queue-blank", owner, owner),
                ("queue-null", owner, owner),
                ("queue-owned", "user-b", "user-b"),
            ],
        )
        self.assertIn("(status, scheduled_for)", indexes["queue_items_due_idx"])
        self.assertIn(
            "UNIQUE INDEX conversations_user_session_idx",
            indexes["conversations_user_session_idx"],
        )
        self.assertIn(
            "(user_id, session_number)",
            indexes["conversations_user_session_idx"],
        )
        self.assertIn(
            "UNIQUE INDEX trend_reports_user_date_idx",
            indexes["trend_reports_user_date_idx"],
        )
        self.assertIn("(user_id, report_date)", indexes["trend_reports_user_date_idx"])

        owner_queue, owner_total = store.queue_items(limit=10, user_id=owner)
        user_b_queue, user_b_total = store.queue_items(limit=10, user_id="user-b")
        self.assertEqual({row["id"] for row in owner_queue}, {"queue-null", "queue-blank"})
        self.assertEqual(owner_total, 2)
        self.assertEqual([row["id"] for row in user_b_queue], ["queue-owned"])
        self.assertEqual(user_b_total, 1)

        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO conversations (id, user_id, payload, session_number, updated_at)
                VALUES ('conversation-user-b', 'user-b', %s, 1, NOW())
                """,
                (Jsonb({"id": "conversation-user-b", "userId": "user-b"}),),
            )
            with self.assertRaises(psycopg.errors.UniqueViolation):
                with connection.transaction():
                    connection.execute(
                        """
                        INSERT INTO conversations (id, user_id, payload, session_number, updated_at)
                        VALUES ('conversation-owner-duplicate', %s, %s, 1, NOW())
                        """,
                        (owner, Jsonb({"id": "conversation-owner-duplicate", "userId": owner})),
                    )
            connection.execute(
                """
                INSERT INTO trend_reports
                    (id, user_id, payload, report_date, created_at, status)
                VALUES ('trend-user-b', 'user-b', %s, '2026-09-01', NOW(), 'completed')
                """,
                (
                    Jsonb(
                        {
                            "id": "trend-user-b",
                            "userId": "user-b",
                            "reportDate": "2026-09-01",
                            "status": "completed",
                        }
                    ),
                ),
            )
            with self.assertRaises(psycopg.errors.UniqueViolation):
                with connection.transaction():
                    connection.execute(
                        """
                        INSERT INTO trend_reports
                            (id, user_id, payload, report_date, created_at, status)
                        VALUES ('trend-owner-duplicate', %s, %s, '2026-09-01', NOW(), 'completed')
                        """,
                        (
                            owner,
                            Jsonb(
                                {
                                    "id": "trend-owner-duplicate",
                                    "userId": owner,
                                    "reportDate": "2026-09-01",
                                    "status": "completed",
                                }
                            ),
                        ),
                    )

        original = store.queue_item("queue-null", user_id=owner)
        with self.assertRaisesRegex(RuntimeError, "owner conflict"):
            store.upsert_queue_item({**original, "userId": "user-b", "text": "foreign overwrite"})
        self.assertEqual(store.queue_item("queue-null", user_id=owner)["text"], original["text"])
        self.assertIsNone(store.queue_item("queue-null", user_id="user-b"))

    def _load_d62a926_schema(self) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                CREATE TABLE schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE queue_items (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ,
                    status TEXT NOT NULL, scheduled_for TIMESTAMPTZ,
                    user_id TEXT, x_account_id TEXT
                );
                CREATE TABLE runs (
                    id TEXT PRIMARY KEY, queue_item_id TEXT, payload JSONB NOT NULL,
                    started_at TIMESTAMPTZ, status TEXT NOT NULL, mode TEXT NOT NULL,
                    user_id TEXT, x_account_id TEXT
                );
                CREATE TABLE users (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE auth_sessions (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE oauth_transactions (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE x_accounts (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE agent_events (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    event_time TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE funnel_events (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    event_time TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    session_number INTEGER NOT NULL UNIQUE,
                    updated_at TIMESTAMPTZ NOT NULL, deleted_at TIMESTAMPTZ
                );
                CREATE SEQUENCE conversation_session_number_seq;
                CREATE TABLE chat_messages (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    payload JSONB NOT NULL, created_at TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE pipeline_runs (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                    payload JSONB NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE pipeline_agent_configs (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL, user_id TEXT
                );
                CREATE TABLE trend_reports (
                    id TEXT PRIMARY KEY, payload JSONB NOT NULL,
                    report_date DATE NOT NULL UNIQUE,
                    created_at TIMESTAMPTZ NOT NULL, status TEXT NOT NULL
                );
                CREATE TABLE publish_locks (
                    name TEXT PRIMARY KEY,
                    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE legacy_imports (
                    id TEXT PRIMARY KEY
                );
                INSERT INTO legacy_imports (id) VALUES ('rollback-proof');
                INSERT INTO schema_migrations (version)
                VALUES ('001_postgresql_state'), ('002_remove_legacy_file_storage'),
                       ('003_pipeline_agent_configs');
                """
            )

    def _seed_legacy_rows(self) -> None:
        now = datetime(2026, 9, 1, tzinfo=timezone.utc)
        owner = "user-legacy-x"
        strategy_record_id = f"pipeline-agent-config:{owner}:strategy"
        with psycopg.connect(self.dsn) as connection:
            for item_id, user_id in (
                ("queue-null", None),
                ("queue-blank", " "),
                ("queue-owned", "user-b"),
            ):
                payload = {
                    "id": item_id,
                    "text": f"Text for {item_id}",
                    "textLength": 18,
                    "status": "draft",
                    "risk": "low",
                    "source": "integration",
                }
                if user_id and user_id.strip():
                    payload["userId"] = user_id
                connection.execute(
                    """
                    INSERT INTO queue_items
                        (id, payload, created_at, updated_at, status, user_id)
                    VALUES (%s, %s, %s, %s, 'draft', %s)
                    """,
                    (item_id, Jsonb(payload), now, now, user_id),
                )

            connection.execute(
                """
                INSERT INTO runs (id, queue_item_id, payload, started_at, status, mode, user_id)
                VALUES ('run-legacy', 'queue-null', %s, %s, 'completed', 'dry_run', NULL)
                """,
                (Jsonb({"id": "run-legacy", "status": "completed", "mode": "dry_run"}), now),
            )
            connection.execute(
                "INSERT INTO x_accounts (id, payload) VALUES ('account-legacy', %s)",
                (Jsonb({"id": "account-legacy", "status": "inactive"}),),
            )
            connection.execute(
                "INSERT INTO agent_events (id, payload, event_time) VALUES ('event-legacy', %s, %s)",
                (Jsonb({"id": "event-legacy"}), now),
            )
            connection.execute(
                "INSERT INTO funnel_events (id, payload, event_time) VALUES ('funnel-legacy', %s, %s)",
                (Jsonb({"id": "funnel-legacy"}), now),
            )
            connection.execute(
                """
                INSERT INTO conversations (id, payload, session_number, updated_at)
                VALUES ('conversation-legacy', %s, 1, %s)
                """,
                (Jsonb({"id": "conversation-legacy", "sessionNumber": 1}), now),
            )
            connection.execute(
                """
                INSERT INTO chat_messages (id, conversation_id, payload, created_at)
                VALUES ('message-legacy', 'conversation-legacy', %s, %s)
                """,
                (Jsonb({"id": "message-legacy", "conversationId": "conversation-legacy"}), now),
            )
            connection.execute(
                """
                INSERT INTO pipeline_runs
                    (id, conversation_id, payload, updated_at, status)
                VALUES ('pipeline-legacy', 'conversation-legacy', %s, %s, 'completed')
                """,
                (
                    Jsonb(
                        {
                            "id": "pipeline-legacy",
                            "conversationId": "conversation-legacy",
                            "messageId": "message-legacy",
                            "status": "completed",
                            "stages": [],
                            "createdAt": now.isoformat(),
                            "updatedAt": now.isoformat(),
                        }
                    ),
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO trend_reports
                    (id, payload, report_date, created_at, status)
                VALUES ('trend-legacy', %s, '2026-09-01', %s, 'completed')
                """,
                (Jsonb({"id": "trend-legacy", "reportDate": "2026-09-01", "status": "completed"}), now),
            )
            connection.execute(
                """
                INSERT INTO pipeline_agent_configs (id, payload, updated_at, user_id)
                VALUES
                    ('strategy', %s, %s, %s),
                    (%s, %s, %s, %s),
                    ('trend_research', %s, %s, NULL)
                """,
                (
                    Jsonb(self._agent_payload("strategy", "Stale legacy strategy")),
                    now,
                    owner,
                    strategy_record_id,
                    Jsonb(
                        {
                            **self._agent_payload("strategy", "Preferred migrated strategy"),
                            "id": strategy_record_id,
                            "agentId": "strategy",
                            "userId": owner,
                        }
                    ),
                    now,
                    owner,
                    Jsonb(self._agent_payload("trend_research", "Legacy trend customization")),
                    now,
                ),
            )

    @staticmethod
    def _agent_payload(agent_id: str, name: str) -> dict[str, object]:
        return {
            "id": agent_id,
            "sequence": 2 if agent_id == "strategy" else 1,
            "name": name,
            "russianName": name,
            "role": "Integration role",
            "description": "Integration description",
            "instructions": "Integration instructions",
            "usesWebSearch": agent_id == "trend_research",
            "updatedAt": "2026-09-01T00:00:00+00:00",
        }


if __name__ == "__main__":
    unittest.main()
