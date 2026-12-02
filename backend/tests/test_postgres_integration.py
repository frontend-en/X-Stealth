"""Opt-in PostgreSQL 16 migration and tenant-isolation integration gate.

Set TEST_POSTGRES_DSN to a disposable PostgreSQL database.  Each test uses and
removes a unique schema, so the configured database itself is not dropped.
"""

from __future__ import annotations

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from src.database import TENANT_STATE_TABLES, PostgresStore
from src.services.queue_service import QueueService, QueueTransitionError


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

    def test_x_radar_budget_leases_and_event_replays(self) -> None:
        store = PostgresStore(self.dsn)
        store.bootstrap()
        now = datetime.now(timezone.utc)
        with ThreadPoolExecutor(max_workers=8) as pool:
            reservations = list(pool.map(lambda _: store.reserve_x_radar_budget(now.date(), 5, 50), range(20)))
        self.assertEqual(sum(reservations), 10)
        self.assertEqual(store.x_radar_reserved_budget(now.date()), 50)
        self.assertTrue(store.claim_x_radar_lease("refresh", timedelta(minutes=5)))
        self.assertFalse(store.claim_x_radar_lease("refresh", timedelta(minutes=5)))
        event = ("event:activity:123", now, {"title": "Original"})
        store.save_x_radar_signals([event], immutable=True)
        store.save_x_radar_signals([(event[0], now, {"title": "Replay"})], immutable=True)
        rows = store.list_x_radar_signals("event:activity:", now - timedelta(minutes=1), 5)
        self.assertEqual(rows, [{"title": "Original"}])

    def test_ownerless_database_rolls_back_the_entire_bootstrap(self) -> None:
        self._seed_legacy_rows()
        store = PostgresStore(self.dsn)

        with self.assertRaisesRegex(RuntimeError, "Ownerless tenant data"):
            store.bootstrap()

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

    def test_payload_owner_cannot_bypass_ownerless_database_rejection(self) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO x_accounts (id, payload) VALUES ('account-ownerless', %s)",
                (
                    Jsonb(
                        {
                            "id": "account-ownerless",
                            "userId": "user-from-payload",
                            "xUserId": "x-ownerless",
                            "status": "inactive",
                        }
                    ),
                ),
            )

        store = PostgresStore(self.dsn)
        with self.assertRaisesRegex(RuntimeError, "Ownerless tenant data"):
            store.bootstrap()

        with psycopg.connect(self.dsn) as connection:
            persisted_payload_owner = connection.execute(
                "SELECT payload->>'userId' FROM x_accounts WHERE id = 'account-ownerless'"
            ).fetchone()[0]
            account_owner_column = connection.execute(
                """
                SELECT COUNT(*)
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'x_accounts'
                  AND column_name = 'user_id'
                """
            ).fetchone()[0]
            artifact_table = connection.execute(
                "SELECT to_regclass('artifact_records')"
            ).fetchone()[0]

        self.assertEqual(persisted_payload_owner, "user-from-payload")
        self.assertEqual(account_owner_column, 0)
        self.assertIsNone(artifact_table)
        self.assertFalse(store._schema_ready)

    def test_clean_database_enforces_tenant_contract(self) -> None:
        store = PostgresStore(self.dsn)
        store.bootstrap()

        now = datetime(2026, 9, 1, tzinfo=timezone.utc)
        owner = "user-a"
        item = {
            "id": "queue-clean",
            "text": "Tenant-owned queue item",
            "textLength": 23,
            "status": "draft",
            "risk": "low",
            "source": "integration",
            "userId": owner,
            "createdAt": now.isoformat(),
            "updatedAt": now.isoformat(),
        }
        store.upsert_queue_item(item)

        with psycopg.connect(self.dsn) as connection:
            artifact_table = connection.execute(
                "SELECT to_regclass('artifact_records')"
            ).fetchone()[0]
            owner_columns = dict(
                connection.execute(
                    """
                    SELECT table_name, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND column_name = 'user_id'
                    """
                ).fetchall()
            )
            ownerless = {
                table: connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id IS NULL OR btrim(user_id) = ''"
                ).fetchone()[0]
                for table in TENANT_STATE_TABLES
            }
            indexes = dict(
                connection.execute(
                    """
                    SELECT indexname, indexdef
                    FROM pg_indexes
                    WHERE schemaname = current_schema()
                    """
                ).fetchall()
            )
            migration_versions = {
                row[0]
                for row in connection.execute(
                    "SELECT version FROM schema_migrations"
                ).fetchall()
            }
            with self.assertRaises(psycopg.errors.NotNullViolation):
                with connection.transaction():
                    connection.execute(
                        """
                        INSERT INTO queue_items (id, payload, status, user_id)
                        VALUES ('ownerless-direct', %s, 'draft', NULL)
                        """,
                        (Jsonb({"id": "ownerless-direct", "status": "draft"}),),
                    )
            with self.assertRaises(psycopg.errors.CheckViolation):
                with connection.transaction():
                    connection.execute(
                        """
                        INSERT INTO queue_items (id, payload, status, user_id)
                        VALUES ('blank-owner-direct', %s, 'draft', '   ')
                        """,
                        (Jsonb({"id": "blank-owner-direct", "status": "draft"}),),
                    )

        self.assertEqual(artifact_table, "artifact_records")
        self.assertTrue(TENANT_STATE_TABLES <= set(owner_columns))
        self.assertTrue(
            all(owner_columns[table] == "NO" for table in TENANT_STATE_TABLES)
        )
        self.assertTrue(all(count == 0 for count in ownerless.values()), ownerless)
        self.assertTrue(
            {"004_tenant_ownership", "005_tenant_ownership_hardening", "006_pipeline_agent_config_ids", "007_product_catalog"}
            <= migration_versions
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
            "INDEX trend_reports_history_idx",
            indexes["trend_reports_history_idx"],
        )
        self.assertIn("(user_id, report_date)", indexes["trend_reports_history_idx"])

        owned_rows, owned_total = store.queue_items(limit=10, user_id=owner)
        foreign_rows, foreign_total = store.queue_items(limit=10, user_id="user-b")
        self.assertEqual([row["id"] for row in owned_rows], ["queue-clean"])
        self.assertEqual(owned_total, 1)
        self.assertEqual(foreign_rows, [])
        self.assertEqual(foreign_total, 0)

        with self.assertRaisesRegex(RuntimeError, "owner conflict"):
            store.upsert_queue_item({**item, "userId": "user-b", "text": "foreign overwrite"})
        self.assertEqual(store.queue_item("queue-clean", user_id=owner)["text"], item["text"])
        self.assertIsNone(store.queue_item("queue-clean", user_id="user-b"))

    def test_publication_lease_and_same_day_history_survive_concurrency(self) -> None:
        store = PostgresStore(self.dsn)
        store.bootstrap()
        queue = QueueService(store, "owner")
        with ThreadPoolExecutor(max_workers=4) as pool:
            items = list(pool.map(lambda _: queue.create_item(
                "How to test publish safety", idempotency_key="same-candidate",
            ), range(8)))
        self.assertEqual({item.id for item in items}, {"same-candidate"})
        self.assertEqual(queue.list_items()[1], 1)
        queue.skip_item(items[0].id)
        with self.assertRaises(QueueTransitionError):
            queue.mark_dry_run_passed(items[0], run_id="stale", quality_score=95, utm_url=None)

        self.assertTrue(store.claim_publish_lock("original"))
        self.assertFalse(store.claim_publish_lock("replacement"))
        with psycopg.connect(self.dsn) as connection:
            connection.execute("UPDATE publish_locks SET acquired_at = NOW() - INTERVAL '6 minutes'")
        self.assertTrue(store.claim_publish_lock("replacement"))
        store.release_publish_lock("original")
        self.assertTrue(store.publish_locked())
        store.release_publish_lock("replacement")
        self.assertFalse(store.publish_locked())

        now = datetime.now(timezone.utc)
        report = {"userId": "owner", "reportDate": now.date().isoformat(), "createdAt": now.isoformat(), "status": "running"}
        self.assertTrue(store.insert_trend_report({"id": "first", **report}))
        self.assertTrue(store.insert_trend_report({"id": "same-day", **report}))
        self.assertTrue(store.finish_trend_report({"id": "first", **report, "status": "completed"}))
        self.assertFalse(store.finish_trend_report({"id": "first", **report, "status": "failed"}))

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
