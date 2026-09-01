from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

os.environ["DASHBOARD_PASSWORD"] = "test-dashboard-password"
os.environ["AUTH_COOKIE_SECURE"] = "false"

from src.agent.pipeline import PipelineOrchestrator, StageResult  # noqa: E402
from src.agent.events import AgentEventWriter  # noqa: E402
from src.agent.harness import AgentHarness  # noqa: E402
from src.api.app import (  # noqa: E402
    AUTH_COOKIE_NAME,
    PASSWORD_GATE_COOKIE_NAME,
    app,
    get_artifact_service,
    get_pipeline_orchestrator,
    get_settings,
    get_store,
    get_trend_radar_service,
)
from src.api.auth import DashboardAuth  # noqa: E402
from src.api.schemas import PostCandidate, QueueItem, RunRecord, TrendReport  # noqa: E402
from src.config import Settings  # noqa: E402
from src.database import PostgresStore  # noqa: E402
from src.services.artifact_service import ArtifactService  # noqa: E402
from src.services.funnel_service import FunnelService  # noqa: E402
from src.services.queue_service import QueueService  # noqa: E402
from src.services.trend_radar import TrendRadarService  # noqa: E402
from src.services.x_oauth import XOAuthService  # noqa: E402
from tests.fakes import InMemoryStore  # noqa: E402


class RecordingCursor:
    """Minimal psycopg cursor double that records the repository SQL boundary."""

    def __init__(
        self,
        *,
        one: list[dict] | None = None,
        many: list[list[dict]] | None = None,
        rowcount: int = 1,
    ) -> None:
        self.one = list(one or [])
        self.many = list(many or [])
        self.rowcount = rowcount
        self.executions: list[tuple[str, object]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def execute(self, query: str, parameters=None) -> None:
        self.executions.append((" ".join(query.split()), parameters))

    def fetchone(self) -> dict:
        return self.one.pop(0)

    def fetchall(self) -> list[dict]:
        return self.many.pop(0) if self.many else []


class RecordingConnection:
    def __init__(self, cursor: RecordingCursor) -> None:
        self.recording_cursor = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def cursor(self) -> RecordingCursor:
        return self.recording_cursor


class PostgresTenantRepositoryTests(unittest.TestCase):
    def _store(
        self, cursor: RecordingCursor, *, schema_ready: bool = True
    ) -> tuple[PostgresStore, RecordingConnection]:
        store = PostgresStore("postgresql://unused")
        store._schema_ready = schema_ready
        connection = RecordingConnection(cursor)
        return store, connection

    def test_bootstrap_refuses_legacy_rows_before_caching_or_destructive_ddl(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor, schema_ready=False)

        with patch.object(store, "_connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
                store.bootstrap(None)

        queries = [query for query, _ in cursor.executions]
        self.assertFalse(store._schema_ready)
        self.assertFalse(any(query.startswith("DROP INDEX") for query in queries))
        self.assertFalse(any("004_tenant_ownership" in query for query in queries))

    def test_bootstrap_replaces_named_tenant_definitions_before_recording(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": False}])
        store, connection = self._store(cursor, schema_ready=False)

        with patch.object(store, "_connect", return_value=connection):
            store.bootstrap(None)

        queries = [query for query, _ in cursor.executions]
        drop_position = next(
            index
            for index, query in enumerate(queries)
            if "DROP INDEX IF EXISTS conversations_user_session_idx" in query
        )
        create_position = next(
            index
            for index, query in enumerate(queries)
            if "CREATE UNIQUE INDEX conversations_user_session_idx" in query
        )
        record_position = next(
            index for index, query in enumerate(queries) if "005_tenant_ownership_hardening" in query
        )
        self.assertLess(drop_position, create_position)
        self.assertLess(create_position, record_position)
        self.assertTrue(
            any(
                "DROP CONSTRAINT IF EXISTS conversations_user_id_nonempty" in query
                for query in queries
            )
        )

    def test_blank_legacy_owners_are_detected_and_backfilled(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor, schema_ready=False)

        with patch.object(store, "_connect", return_value=connection):
            store.bootstrap("legacy-42")

        scan_query = next(
            query for query, _ in cursor.executions if query.startswith("SELECT EXISTS")
        )
        updates = [query for query, _ in cursor.executions if query.startswith("UPDATE ")]
        self.assertIn("btrim(user_id) = ''", scan_query)
        self.assertTrue(all("btrim(user_id) = ''" in query for query in updates))

    def test_x_oauth_account_reads_bind_the_authenticated_owner(self) -> None:
        cursor = RecordingCursor(one=[None], many=[[]])
        store, connection = self._store(cursor)
        service = XOAuthService(Settings(), store)

        with patch.object(store, "_connect", return_value=connection):
            self.assertEqual(service.list_accounts("user-a"), [])
            self.assertIsNone(service.account_for_user("user-a", "account-a"))

        account_queries = [
            (query, parameters)
            for query, parameters in cursor.executions
            if "FROM x_accounts" in query
        ]
        self.assertEqual(len(account_queries), 2)
        for query, parameters in account_queries:
            with self.subTest(query=query):
                self.assertIn("user_id = %s", query)
                self.assertIn("user-a", parameters)

    def test_cross_owner_upsert_conflict_cannot_overwrite_existing_payload(self) -> None:
        cursor = RecordingCursor()
        store, connection = self._store(cursor)
        payload = {"id": "conversation-shared", "userId": "user-b"}

        with patch.object(store, "_connect", return_value=connection):
            store.upsert(
                "conversations",
                payload,
                session_number=1,
                updated_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
            )

        query, parameters = cursor.executions[-1]
        self.assertIn("WHERE conversations.user_id = EXCLUDED.user_id", query)
        self.assertNotIn("user_id = EXCLUDED.user_id,", query)
        self.assertEqual(parameters["user_id"], "user-b")

    def test_all_conditional_tenant_upserts_report_owner_conflicts(self) -> None:
        """Catches silent rowcount-zero writes reported to callers as successful."""
        now = datetime(2026, 9, 1, tzinfo=timezone.utc)
        writes = (
            (
                "queue",
                lambda store: store.upsert_queue_item(
                    {"id": "shared", "userId": "user-b", "status": "draft"}
                ),
            ),
            (
                "run",
                lambda store: store.upsert_run(
                    {
                        "id": "shared",
                        "userId": "user-b",
                        "status": "completed",
                        "mode": "dry_run",
                    }
                ),
            ),
            (
                "generic",
                lambda store: store.upsert(
                    "conversations",
                    {"id": "shared", "userId": "user-b"},
                    session_number=1,
                    updated_at=now,
                ),
            ),
        )

        for label, write in writes:
            with self.subTest(write=label):
                cursor = RecordingCursor(rowcount=0)
                store, connection = self._store(cursor)
                with patch.object(store, "_connect", return_value=connection):
                    with self.assertRaisesRegex(RuntimeError, "owner conflict"):
                        write(store)

    def test_session_number_allocator_is_atomic_and_owner_local(self) -> None:
        cursor = RecordingCursor(one=[{"value": 1}, {"value": 2}])
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            first = store.next_conversation_session_number("user-a")
            second = store.next_conversation_session_number("user-a")

        self.assertEqual((first, second), (1, 2))
        for query, parameters in cursor.executions:
            with self.subTest(query=query):
                self.assertIn("INSERT INTO conversation_session_counters", query)
                self.assertIn("ON CONFLICT (user_id) DO UPDATE", query)
                self.assertIn("RETURNING", query)
                self.assertEqual(parameters, ("user-a",))

    def test_tenant_reads_reject_missing_or_blank_owner_before_querying(self) -> None:
        cursor = RecordingCursor()
        store, connection = self._store(cursor)
        calls = (
            lambda: store.queue_items(limit=10, user_id=""),
            lambda: store.queue_item("queue-a", user_id="   "),
            lambda: store.runs(user_id=""),
            lambda: store.get("conversations", "conversation-a", user_id=""),
            lambda: store.list("trend_reports", user_id="   "),
            lambda: store.count("funnel_events", user_id=""),
            lambda: store.next_conversation_session_number(" "),
        )

        with patch.object(store, "_connect", return_value=connection):
            for call in calls:
                with self.subTest(call=call):
                    with self.assertRaisesRegex(ValueError, "non-empty user_id"):
                        call()

        self.assertEqual(cursor.executions, [])

    def test_tenant_reads_always_bind_owner_predicates(self) -> None:
        cursor = RecordingCursor(
            one=[
                {"total": 1},
                {"payload": {"id": "queue-a"}},
                {"payload": {"id": "conversation-a"}},
                {"total": 1},
                {"value": 4},
            ],
            many=[
                [{"payload": {"id": "queue-a"}}],
                [{"payload": {"id": "run-a"}}],
                [{"payload": {"id": "trend-a"}}],
            ],
        )
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            store.queue_items(limit=10, user_id="user-a")
            store.queue_item("queue-a", user_id="user-a")
            store.runs(user_id="user-a")
            store.get("conversations", "conversation-a", user_id="user-a")
            store.list("trend_reports", user_id="user-a")
            store.count("funnel_events", user_id="user-a")
            store.next_conversation_session_number("user-a")

        owner_queries = [
            entry
            for entry in cursor.executions
            if any(
                f"FROM {table}" in entry[0]
                for table in (
                    "queue_items",
                    "runs",
                    "conversations",
                    "trend_reports",
                    "funnel_events",
                )
            )
        ]
        self.assertEqual(len(owner_queries), 7)
        for query, parameters in owner_queries:
            with self.subTest(query=query):
                self.assertIn("user_id = %s", query)
                self.assertIn("user-a", parameters)

    def test_scheduler_due_queue_items_filters_and_orders_in_sql(self) -> None:
        cursor = RecordingCursor(
            many=[[{"payload": {"id": "queue-a"}}, {"payload": {"id": "queue-b"}}]]
        )
        store, connection = self._store(cursor)
        now = datetime(2026, 9, 1, 12, tzinfo=timezone.utc)

        with patch.object(store, "_connect", return_value=connection):
            items = store.scheduler_due_queue_items(now=now, limit=2)

        self.assertEqual([item["id"] for item in items], ["queue-a", "queue-b"])
        query, parameters = cursor.executions[-1]
        self.assertNotIn("user_id =", query)
        self.assertIn("status = 'approved'", query)
        self.assertIn("scheduled_for <= %s", query)
        self.assertIn("ORDER BY scheduled_for ASC", query)
        self.assertEqual(parameters, (now, 2))

    def test_trend_radar_tenant_user_ids_is_a_named_internal_enumeration(self) -> None:
        cursor = RecordingCursor(many=[[{"id": "user-a"}, {"id": "user-b"}]])
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            owners = store.trend_radar_tenant_user_ids()

        self.assertEqual(owners, ["user-a", "user-b"])
        query, parameters = cursor.executions[-1]
        self.assertIn("SELECT id FROM users", query)
        self.assertIn("btrim(id) <> ''", query)
        self.assertIn("ORDER BY id", query)
        self.assertIsNone(parameters)

    def test_queue_creation_allocates_a_global_id_without_any_unscoped_count_query(self) -> None:
        """Catches authenticated queue ID allocation that queries all tenants."""
        cursor = RecordingCursor()
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            item = QueueService(store, "user-a").create_item("Owner-scoped draft.")

        self.assertTrue(item.id.startswith("queue-"))
        self.assertFalse(any("COUNT(" in query for query, _ in cursor.executions))
        query, parameters = cursor.executions[-1]
        self.assertIn("INSERT INTO queue_items", query)
        self.assertEqual(parameters["user_id"], "user-a")

    def test_legacy_rows_require_an_explicit_owner_before_any_update(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor, schema_ready=False)

        with patch.object(store, "_connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
                store.bootstrap(None)

        self.assertFalse(
            any("jsonb_build_object('userId'" in query for query, _ in cursor.executions)
        )

    def test_legacy_migration_assigns_one_owner_and_makes_all_owner_columns_mandatory(
        self,
    ) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor, schema_ready=False)

        with patch.object(store, "_connect", return_value=connection):
            store.bootstrap("legacy-42")

        owned_tables = {
            "queue_items",
            "runs",
            "conversations",
            "chat_messages",
            "pipeline_runs",
            "pipeline_agent_configs",
            "trend_reports",
            "funnel_events",
            "agent_events",
            "artifact_records",
            "x_accounts",
        }
        updated_tables = {
            query.split()[1]
            for query, parameters in cursor.executions
            if query.startswith("UPDATE ") and parameters == ("user-legacy-42", "user-legacy-42")
        }
        owner_updates = [
            query
            for query, parameters in cursor.executions
            if query.startswith("UPDATE ")
            and parameters == ("user-legacy-42", "user-legacy-42")
        ]
        mandatory_tables = {
            query.split()[2]
            for query, _ in cursor.executions
            if query.startswith("ALTER TABLE ") and "ALTER COLUMN user_id SET NOT NULL" in query
        }
        nonempty_tables = {
            table
            for table in owned_tables
            if any(
                f"ALTER TABLE {table}" in query and "CHECK (btrim(user_id) <> '')" in query
                for query, _ in cursor.executions
            )
        }
        self.assertEqual(updated_tables, owned_tables)
        self.assertTrue(all("%s::text" in query for query in owner_updates))
        self.assertEqual(mandatory_tables, owned_tables)
        self.assertEqual(nonempty_tables, owned_tables)

    def test_schema_registers_artifacts_and_tenant_unique_keys(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": False}])
        store = PostgresStore("postgresql://unused")
        connection = RecordingConnection(cursor)

        with patch.object(store, "_connect", return_value=connection):
            store.ensure_schema()

        applied_sql = " ".join(query for query, _ in cursor.executions)
        self.assertIn("CREATE TABLE IF NOT EXISTS artifact_records", applied_sql)
        self.assertIn(
            "conversations_user_session_idx ON conversations (user_id, session_number)",
            applied_sql,
        )
        self.assertIn(
            "trend_reports_user_date_idx ON trend_reports (user_id, report_date)",
            applied_sql,
        )
        for table in (
            "conversations",
            "chat_messages",
            "pipeline_runs",
            "pipeline_agent_configs",
            "trend_reports",
            "funnel_events",
            "agent_events",
            "artifact_records",
            "x_accounts",
        ):
            with self.subTest(table=table):
                self.assertIn(
                    f"{table}_user_id_id_idx ON {table} (user_id, id)",
                    applied_sql,
                )

    def test_blank_legacy_owner_setting_is_treated_as_absent(self) -> None:
        self.assertIsNone(Settings(legacy_owner_x_user_id="   ").legacy_owner_x_user_id)


class ApplicationBootstrapTests(unittest.TestCase):
    def test_health_first_request_cannot_cache_a_store_that_skipped_owner_migration(self) -> None:
        class RefusingStore:
            def __init__(self) -> None:
                self.ensure_calls = 0
                self.bootstrap_calls: list[str | None] = []

            def ensure_schema(self) -> None:
                self.ensure_calls += 1

            def bootstrap(self, legacy_owner_x_user_id: str | None) -> None:
                self.bootstrap_calls.append(legacy_owner_x_user_id)
                raise RuntimeError("LEGACY_OWNER_X_USER_ID is required")

        refusing_store = RefusingStore()
        app.dependency_overrides[get_settings] = lambda: Settings()
        if hasattr(app.state, "store"):
            del app.state.store

        try:
            with patch("src.api.app.PostgresStore", return_value=refusing_store):
                with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
                    TestClient(app).get("/api/v1/health")
            self.assertEqual(refusing_store.bootstrap_calls, [None])
            self.assertEqual(refusing_store.ensure_calls, 0)
            self.assertFalse(hasattr(app.state, "store"))
        finally:
            app.dependency_overrides.pop(get_settings, None)
            if hasattr(app.state, "store"):
                del app.state.store


def auth_headers(store, dashboard_auth, user_id: str, x_user_id: str) -> dict[str, str]:
    user = {"id": user_id, "xUserId": x_user_id, "username": user_id, "name": user_id}
    store.upsert("users", user)
    gate = dashboard_auth.create_session(ttl_minutes=5)
    oauth = XOAuthService(Settings(), store).create_session(user_id)
    return {"Cookie": f"{PASSWORD_GATE_COOKIE_NAME}={gate}; {AUTH_COOKIE_NAME}={oauth}"}


class FakeStageClient:
    async def run(self, stage_id: str, prompt: str, *, use_web_search: bool) -> StageResult:
        candidates = [PostCandidate(id="candidate-1", text="A safe draft for review.", score=80)] if stage_id == "ghostwriter" else []
        return StageResult(summary=f"{stage_id} complete", candidates=candidates)


class SafeTrendResearchClient:
    """Deterministic Trend Radar substitute for the no-network tenant smoke."""

    async def discover(self, *_args, **_kwargs) -> dict:
        return {"candidates": [{"topic": "Safe tenant smoke trend"}]}

    async def synthesize(self, *_args, **_kwargs) -> dict:
        return {
            "topic": "Safe tenant smoke trend",
            "summary": "A deterministic trend report used only to verify owner isolation.",
            "sources": [
                {"title": "Reddit source", "url": "https://www.reddit.com/r/example/comments/smoke"},
                {"title": "Web source", "url": "https://example.com/tenant-smoke"},
            ],
        }


class SafeTrendXClient:
    async def collect(self, *_args, **_kwargs) -> list[dict]:
        return []


class TenantIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.settings = Settings(
            logs_dir=root / "logs",
            screenshots_dir=root / "screenshots",
            traces_dir=root / "traces",
        )
        for directory in (self.settings.logs_dir, self.settings.screenshots_dir, self.settings.traces_dir):
            directory.mkdir()

        self.store = InMemoryStore()
        self.dashboard_auth = DashboardAuth()
        self.orchestrators = {
            user_id: PipelineOrchestrator(
                self.settings,
                self.store,
                user_id=user_id,
                client=FakeStageClient(),
            )
            for user_id in ("user-a", "user-b")
        }
        app.state.store = self.store
        app.state.pipeline_orchestrators = self.orchestrators
        app.state.trend_radar_services = {}
        app.state.dashboard_auth = self.dashboard_auth
        app.dependency_overrides[get_settings] = lambda: self.settings
        self.client = TestClient(app)
        self.user_a_headers = auth_headers(self.store, self.dashboard_auth, "user-a", "x-user-a")
        self.user_b_headers = auth_headers(self.store, self.dashboard_auth, "user-b", "x-user-b")

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        del app.state.pipeline_orchestrators
        del app.state.trend_radar_services
        del app.state.store
        self.temp_dir.cleanup()

    def test_user_b_list_endpoints_only_return_user_b_records(self) -> None:
        resources = self._create_resources_for_both_users()

        queue = self.client.get("/api/v1/queue", headers=self.user_b_headers)
        accounts = self.client.get("/api/v1/x-accounts", headers=self.user_b_headers)
        runs = self.client.get("/api/v1/runs", headers=self.user_b_headers)
        conversations = self.client.get("/api/v1/conversations", headers=self.user_b_headers)
        trends = self.client.get("/api/v1/trend-radar", headers=self.user_b_headers)
        artifacts = self.client.get("/api/v1/artifacts", headers=self.user_b_headers)
        funnel = self.client.get("/api/v1/funnel/export.csv", headers=self.user_b_headers)

        self.assertEqual(queue.status_code, 200)
        self.assertEqual(accounts.status_code, 200)
        self.assertEqual(runs.status_code, 200)
        self.assertEqual(conversations.status_code, 200)
        self.assertEqual(trends.status_code, 200)
        self.assertEqual(artifacts.status_code, 200)
        self.assertEqual(funnel.status_code, 200)

        with self.subTest("queue"):
            self.assertEqual([item["id"] for item in queue.json()["items"]], [resources["queue_b"]])
            self.assertEqual(queue.json()["total"], 1)
        with self.subTest("x_accounts"):
            self.assertEqual([item["id"] for item in accounts.json()], [resources["account_b"]])
        with self.subTest("runs"):
            self.assertEqual([item["id"] for item in runs.json()["items"]], [resources["run_b"]])
            self.assertEqual(runs.json()["total"], 1)
        with self.subTest("conversations"):
            self.assertEqual([item["id"] for item in conversations.json()["items"]], [resources["conversation_b"]])
            self.assertEqual(conversations.json()["total"], 1)
        with self.subTest("trend_reports"):
            self.assertEqual([item["id"] for item in trends.json()["items"]], [resources["trend_b"]])
            self.assertEqual(trends.json()["total"], 1)
        with self.subTest("artifacts"):
            self.assertEqual([item["id"] for item in artifacts.json()["items"]], [resources["artifact_b"]])
        with self.subTest("funnel_events"):
            rows = list(csv.DictReader(io.StringIO(funnel.text)))
            self.assertEqual([row["postId"] for row in rows], [resources["queue_b"]])

    def test_authenticated_queue_creation_works_with_fail_closed_store_and_unique_owner_ids(self) -> None:
        """Catches an authenticated API path that performs an ownerless queue read for its ID."""
        owner_a = self.client.post(
            "/api/v1/queue",
            json={"text": "Owner A safe draft."},
            headers=self.user_a_headers,
        )
        owner_b = self.client.post(
            "/api/v1/queue",
            json={"text": "Owner B safe draft."},
            headers=self.user_b_headers,
        )

        self.assertEqual(owner_a.status_code, 200)
        self.assertEqual(owner_b.status_code, 200)
        self.assertNotEqual(owner_a.json()["id"], owner_b.json()["id"])

    def test_safe_oauth_session_smoke_preserves_each_owner_data_after_logout_and_relogin(self) -> None:
        """Exercise the production login boundary without any real X publish or network call."""
        self.assertTrue(self.settings.dry_run)
        self.assertFalse(self.settings.posting_enabled)
        self.assertTrue(self.settings.headless)

        conversation_a = self._create_conversation(self.user_a_headers, "Owner A smoke conversation")
        queue_a = self._create_queue_item(self.user_a_headers, "Owner A smoke draft.")
        run_a = self._start_dry_run(self.user_a_headers, queue_a)
        self._install_safe_trend_service("user-a")
        trend_a = self.client.post("/api/v1/trend-radar/run", headers=self.user_a_headers)
        self.assertEqual(trend_a.status_code, 200)
        trend_a_id = trend_a.json()["id"]

        logout = self.client.post("/api/v1/auth/logout", headers=self.user_a_headers)
        self.assertEqual(logout.status_code, 200)
        self.assertFalse(logout.json()["authenticated"])
        expired_cookies = logout.headers.get_list("set-cookie")
        for cookie_name in (AUTH_COOKIE_NAME, PASSWORD_GATE_COOKIE_NAME):
            with self.subTest(revoked_cookie=cookie_name):
                self.assertTrue(any(cookie.startswith(f"{cookie_name}=") and "Max-Age=0" in cookie for cookie in expired_cookies))
        self.assertEqual(self.client.get("/api/v1/auth/session", headers=self.user_a_headers).json(), {"authenticated": False, "passwordAccepted": False, "user": None})
        self.assertEqual(self.client.get("/api/v1/queue", headers=self.user_a_headers).status_code, 401)
        stale_oauth_cookie = next(
            cookie for cookie in self.user_a_headers["Cookie"].split("; ")
            if cookie.startswith(f"{AUTH_COOKIE_NAME}=")
        )
        fresh_gate = self.dashboard_auth.create_session(ttl_minutes=5)
        stale_oauth_with_fresh_gate = {
            "Cookie": f"{PASSWORD_GATE_COOKIE_NAME}={fresh_gate}; {stale_oauth_cookie}"
        }
        self.assertEqual(
            self.client.get("/api/v1/auth/session", headers=stale_oauth_with_fresh_gate).json(),
            {"authenticated": False, "passwordAccepted": True, "user": None},
        )
        self.assertEqual(self.client.get("/api/v1/queue", headers=stale_oauth_with_fresh_gate).status_code, 401)

        for path in ("/api/v1/queue", "/api/v1/runs", "/api/v1/conversations", "/api/v1/trend-radar"):
            with self.subTest(owner_b_list=path):
                self.assertEqual(self.client.get(path, headers=self.user_b_headers).json()["total"], 0)
        for path in (
            f"/api/v1/queue/{queue_a}",
            f"/api/v1/runs/{run_a}",
            f"/api/v1/conversations/{conversation_a}",
        ):
            with self.subTest(owner_b_direct_id=path):
                self.assertEqual(self.client.get(path, headers=self.user_b_headers).status_code, 404)

        queue_b = self._create_queue_item(self.user_b_headers, "Owner B smoke draft.")
        conversation_b = self._create_conversation(self.user_b_headers, "Owner B smoke conversation")
        run_b = self._start_dry_run(self.user_b_headers, queue_b)
        self._install_safe_trend_service("user-b")
        trend_b = self.client.post("/api/v1/trend-radar/run", headers=self.user_b_headers)
        self.assertEqual(trend_b.status_code, 200)
        trend_b_id = trend_b.json()["id"]
        for path, expected_id in (
            ("/api/v1/queue", queue_b),
            ("/api/v1/runs", run_b),
            ("/api/v1/conversations", conversation_b),
            ("/api/v1/trend-radar", trend_b_id),
        ):
            with self.subTest(owner_b_created_data=path):
                response = self.client.get(path, headers=self.user_b_headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["total"], 1)
                self.assertEqual(response.json()["items"][0]["id"], expected_id)
        for path in (
            f"/api/v1/queue/{queue_a}",
            f"/api/v1/runs/{run_a}",
            f"/api/v1/conversations/{conversation_a}",
        ):
            with self.subTest(owner_b_after_create_foreign_id=path):
                self.assertEqual(self.client.get(path, headers=self.user_b_headers).status_code, 404)

        relogin_a_headers = auth_headers(self.store, self.dashboard_auth, "user-a", "x-user-a")
        self.assertTrue(self.client.get("/api/v1/auth/session", headers=relogin_a_headers).json()["authenticated"])
        for path, expected_id, foreign_id in (
            ("/api/v1/queue", queue_a, queue_b),
            ("/api/v1/runs", run_a, run_b),
            ("/api/v1/conversations", conversation_a, conversation_b),
            ("/api/v1/trend-radar", trend_a_id, trend_b_id),
        ):
            with self.subTest(owner_a_relogin_data=path):
                response = self.client.get(path, headers=relogin_a_headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["total"], 1)
                self.assertEqual(response.json()["items"][0]["id"], expected_id)
                self.assertNotIn(foreign_id, [item["id"] for item in response.json()["items"]])

    def test_user_b_cannot_read_or_change_user_a_queue_item(self) -> None:
        resources = self._create_resources_for_both_users()

        read = self.client.get(f"/api/v1/queue/{resources['queue_a']}", headers=self.user_b_headers)
        update = self.client.patch(
            f"/api/v1/queue/{resources['queue_a']}",
            json={"notes": "cross-user update"},
            headers=self.user_b_headers,
        )

        with self.subTest("read"):
            self.assertEqual(read.status_code, 404)
        with self.subTest("update"):
            self.assertEqual(update.status_code, 404)

    def test_foreign_queue_actions_404_after_one_lookup_without_side_effects(self) -> None:
        """Catches action routes that run config, policy, locks, or audit writes before ownership."""
        queue_a = self._create_queue_item(self.user_a_headers, "User A action target.")
        initial_tables = deepcopy(self.store.tables)
        initial_lock = self.store.locked
        actions = (
            ("runs_dry_run", "/api/v1/runs/dry-run", {"queueItemId": queue_a}),
            (
                "runs_publish_before_confirmation",
                "/api/v1/runs/publish",
                {"queueItemId": queue_a, "confirm": False},
            ),
            ("agent_dry_run", "/api/v1/agent/runs/dry-run", {"queueItemId": queue_a}),
            (
                "agent_publish_request",
                "/api/v1/agent/runs/publish-request",
                {"queueItemId": queue_a, "confirm": False},
            ),
        )

        for action, path, payload in actions:
            with self.subTest(action=action):
                self.store.tables = deepcopy(initial_tables)
                self.store.locked = initial_lock
                lookups: list[tuple[str, str | None]] = []
                real_queue_item = self.store.queue_item

                def recording_queue_item(item_id: str, user_id: str | None = None):
                    lookups.append((item_id, user_id))
                    return real_queue_item(item_id, user_id=user_id)

                with patch.object(self.store, "queue_item", side_effect=recording_queue_item):
                    response = self.client.post(path, json=payload, headers=self.user_b_headers)

                self.assertEqual(response.status_code, 404)
                self.assertEqual(lookups, [(queue_a, "user-b")])
                self.assertEqual(self.store.tables, initial_tables)
                self.assertEqual(self.store.locked, initial_lock)

    def test_user_b_cannot_read_or_delete_user_a_conversation(self) -> None:
        resources = self._create_resources_for_both_users()

        read = self.client.get(f"/api/v1/conversations/{resources['conversation_a']}", headers=self.user_b_headers)
        delete = self.client.delete(f"/api/v1/conversations/{resources['conversation_a']}", headers=self.user_b_headers)

        with self.subTest("read"):
            self.assertEqual(read.status_code, 404)
        with self.subTest("delete"):
            self.assertEqual(delete.status_code, 404)

    def test_user_b_cannot_access_user_a_pipeline_run_after_creating_own_pipeline_run(self) -> None:
        resources = self._create_resources_for_both_users()
        run_id = resources["pipeline_run_a"]

        owner_read = self.client.get(f"/api/v1/pipeline-runs/{resources['pipeline_run_b']}", headers=self.user_b_headers)
        read = self.client.get(f"/api/v1/pipeline-runs/{run_id}", headers=self.user_b_headers)
        retry = self.client.post(f"/api/v1/pipeline-runs/{run_id}/retry", headers=self.user_b_headers)
        events = self.client.get(f"/api/v1/pipeline-runs/{run_id}/events", headers=self.user_b_headers)
        draft = self.client.post(
            f"/api/v1/pipeline-runs/{run_id}/create-draft",
            json={"candidateId": "candidate-1"},
            headers=self.user_b_headers,
        )

        self.assertEqual(owner_read.status_code, 200)
        for action, response in (("read", read), ("retry", retry), ("events", events), ("create_draft", draft)):
            with self.subTest(action=action):
                self.assertEqual(response.status_code, 404)

    def test_user_b_latest_trend_read_does_not_return_user_a_report(self) -> None:
        """`/latest` is the only existing report-detail route; it has no report-ID endpoint."""
        resources = self._create_resources_for_both_users()

        owner_read = self.client.get("/api/v1/trend-radar/latest", headers=self.user_a_headers)
        foreign_read = self.client.get("/api/v1/trend-radar/latest", headers=self.user_b_headers)

        self.assertEqual(owner_read.status_code, 200)
        self.assertEqual(owner_read.json()["id"], resources["trend_a"])
        self.assertEqual(foreign_read.status_code, 200)
        self.assertEqual(foreign_read.json()["id"], resources["trend_b"])

    def test_user_b_cannot_download_user_a_artifact(self) -> None:
        resources = self._create_resources_for_both_users()

        owner_read = self.client.get(f"/api/v1/artifacts/{resources['artifact_a']}/download", headers=self.user_a_headers)
        foreign_read = self.client.get(f"/api/v1/artifacts/{resources['artifact_a']}/download", headers=self.user_b_headers)

        self.assertEqual(owner_read.status_code, 200)
        self.assertEqual(foreign_read.status_code, 404)

    def test_agent_audit_writes_inherit_the_service_owner_and_are_invisible_to_other_users(self) -> None:
        """Catches ownerless agent_events writes or an owner supplied by event details."""
        writer = AgentEventWriter(self.settings, self.store, "user-a")

        event = writer.write(
            "proposal_created",
            "Agent proposal created.",
            details={"userId": "user-b", "valid": True},
        )

        self.assertEqual(event.userId, "user-a")
        self.assertEqual(
            [row["id"] for row in self.store.list("agent_events", user_id="user-a")],
            [event.id],
        )
        self.assertEqual(self.store.list("agent_events", user_id="user-b"), [])

    def test_in_memory_special_upserts_match_postgres_cross_owner_conflict_behavior(self) -> None:
        """The test store must not hide an ID collision that PostgreSQL rejects as a no-op."""
        queue_a = QueueItem(
            id="shared-queue",
            text="Owner A queue item.",
            textLength=19,
            status="draft",
            risk="low",
            source="test",
            userId="user-a",
        ).model_dump(mode="json")
        queue_b = {**queue_a, "userId": "user-b", "text": "Owner B overwrite."}
        run_a = RunRecord(
            id="shared-run",
            queueItemId="shared-queue",
            mode="dry_run",
            status="completed",
            userId="user-a",
        ).model_dump(mode="json")
        run_b = {**run_a, "userId": "user-b", "message": "Owner B overwrite."}

        self.store.upsert_queue_item(queue_a)
        with self.assertRaisesRegex(RuntimeError, "owner conflict"):
            self.store.upsert_queue_item(queue_b)
        self.store.upsert_run(run_a)
        with self.assertRaisesRegex(RuntimeError, "owner conflict"):
            self.store.upsert_run(run_b)

        self.assertEqual(self.store.queue_item("shared-queue", user_id="user-a")["text"], queue_a["text"])
        self.assertIsNone(self.store.queue_item("shared-queue", user_id="user-b"))
        self.assertEqual(self.store.runs(user_id="user-a")[0]["userId"], "user-a")
        self.assertEqual(self.store.runs(user_id="user-b"), [])

    def test_artifact_registration_requires_allowlisted_path_before_owner_index_write(self) -> None:
        """Catches DB records for unsafe paths and directory-scan discovery of unregistered files."""
        owned_path = self.settings.traces_dir / "owned-proof.zip"
        owned_path.write_bytes(b"registered test artifact")
        legacy_path = self.settings.traces_dir / "legacy-proof.zip"
        legacy_path.write_bytes(b"unregistered test artifact")
        outside_path = Path(self.temp_dir.name) / "outside.zip"
        outside_path.write_bytes(b"outside allowlist")
        service = ArtifactService(self.settings, self.store, "user-a")

        artifact = service.register_artifact(owned_path, "trace")

        self.assertEqual([item.id for item in service.list_artifacts()], [artifact.id])
        self.assertIsNone(service.resolve_artifact_path("trace-legacy-proof__zip"))
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            service.register_artifact(outside_path, "trace")
        self.assertEqual(self.store.count("artifact_records", user_id="user-a"), 1)

    def test_artifact_ids_do_not_collide_across_owners_or_filename_transforms(self) -> None:
        """Catches filename-derived artifact IDs that overwrite another owner or filename."""
        shared = self.settings.traces_dir / "shared.zip"
        dotted = self.settings.traces_dir / "proof.one.zip"
        underscored = self.settings.traces_dir / "proof__one.zip"
        for path in (shared, dotted, underscored):
            path.write_bytes(path.name.encode("utf-8"))
        owner_a = ArtifactService(self.settings, self.store, "user-a")
        owner_b = ArtifactService(self.settings, self.store, "user-b")

        shared_a = owner_a.register_artifact(shared, "trace")
        shared_b = owner_b.register_artifact(shared, "trace")
        dotted_a = owner_a.register_artifact(dotted, "trace")
        underscored_a = owner_a.register_artifact(underscored, "trace")
        repeated_a = owner_a.register_artifact(shared, "trace")

        self.assertEqual(len({shared_a.id, shared_b.id, dotted_a.id, underscored_a.id}), 4)
        self.assertEqual(repeated_a.id, shared_a.id)
        self.assertEqual({item.id for item in owner_a.list_artifacts()}, {shared_a.id, dotted_a.id, underscored_a.id})
        self.assertEqual([item.id for item in owner_b.list_artifacts()], [shared_b.id])
        self.assertIsNone(owner_a.resolve_artifact_path(shared_b.id))
        self.assertIsNone(owner_b.resolve_artifact_path(shared_a.id))

    def test_append_only_event_ids_remain_distinct_at_the_same_timestamp(self) -> None:
        """Catches timestamp-only IDs that drop one owner's simultaneous audit/funnel event."""
        fixed = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)

        class FrozenDateTime:
            @classmethod
            def now(cls, _tz=None):
                return fixed

        with patch("src.agent.events.datetime", FrozenDateTime):
            audit_a = AgentEventWriter(self.settings, self.store, "user-a").write(
                "proposal_created", "Created."
            )
            audit_b = AgentEventWriter(self.settings, self.store, "user-b").write(
                "proposal_created", "Created."
            )
        item_a = self._event_item("queue-a", "user-a")
        item_b = self._event_item("queue-b", "user-b")
        with patch("src.services.funnel_service.datetime", FrozenDateTime):
            FunnelService(self.store, "user-a").log_event(item_a, status="dry_run_passed")
            FunnelService(self.store, "user-b").log_event(item_b, status="dry_run_passed")

        self.assertNotEqual(audit_a.id, audit_b.id)
        self.assertEqual(self.store.count("agent_events", user_id="user-a"), 1)
        self.assertEqual(self.store.count("agent_events", user_id="user-b"), 1)
        self.assertEqual(self.store.count("funnel_events", user_id="user-a"), 1)
        self.assertEqual(self.store.count("funnel_events", user_id="user-b"), 1)

    def test_agent_harness_rejects_a_missing_store_even_with_an_explicit_writer(self) -> None:
        """Catches a harness that defers a missing persistence dependency until an action writes."""
        queue = QueueService(self.store, "user-a")
        artifacts = ArtifactService(self.settings, self.store, "user-a")
        writer = AgentEventWriter(self.settings, self.store, "user-a")

        with self.assertRaisesRegex(ValueError, "store"):
            AgentHarness(
                self.settings,
                queue,
                object(),
                artifacts,
                event_writer=writer,
                store=None,
            )

    def _create_resources_for_both_users(self) -> dict[str, str]:
        self.store.upsert("x_accounts", self._x_account("account-a", "user-a", "x-user-a"))
        self.store.upsert("x_accounts", self._x_account("account-b", "user-b", "x-user-b"))

        queue_a = self._create_queue_item(self.user_a_headers, "User A safe draft.")
        queue_b = self._create_queue_item(self.user_b_headers, "User B safe draft.")
        run_a = self._start_dry_run(self.user_a_headers, queue_a)
        run_b = self._start_dry_run(self.user_b_headers, queue_b)
        conversation_a = self._create_conversation(self.user_a_headers, "User A conversation")
        conversation_b = self._create_conversation(self.user_b_headers, "User B conversation")
        pipeline_run_a = self._start_pipeline(self.user_a_headers, conversation_a)
        pipeline_run_b = self._start_pipeline(self.user_b_headers, conversation_b)
        self._save_trend_report("trend-b", "2026-08-31", "user-b", datetime(2026, 8, 31, 10, tzinfo=timezone.utc))
        self._save_trend_report("trend-a", "2026-08-30", "user-a", datetime(2026, 9, 1, 10, tzinfo=timezone.utc))
        (self.settings.traces_dir / "user-a-proof.zip").write_bytes(b"safe test artifact")
        (self.settings.traces_dir / "user-b-proof.zip").write_bytes(b"safe test artifact")
        artifact_a = ArtifactService(self.settings, self.store, "user-a").register_artifact(
            self.settings.traces_dir / "user-a-proof.zip", "trace"
        )
        artifact_b = ArtifactService(self.settings, self.store, "user-b").register_artifact(
            self.settings.traces_dir / "user-b-proof.zip", "trace"
        )

        return {
            "queue_a": queue_a,
            "queue_b": queue_b,
            "account_b": "account-b",
            "run_b": run_b,
            "conversation_a": conversation_a,
            "conversation_b": conversation_b,
            "pipeline_run_a": pipeline_run_a,
            "pipeline_run_b": pipeline_run_b,
            "trend_a": "trend-a",
            "trend_b": "trend-b",
            "artifact_a": artifact_a.id,
            "artifact_b": artifact_b.id,
        }

    @staticmethod
    def _event_item(item_id: str, user_id: str):
        from src.api.schemas import QueueItem

        return QueueItem(
            id=item_id,
            text="Safe event source.",
            textLength=18,
            status="draft",
            risk="low",
            source="test",
            userId=user_id,
        )

    def _create_queue_item(self, headers: dict[str, str], text: str) -> str:
        response = self.client.post("/api/v1/queue", json={"text": text}, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def _start_dry_run(self, headers: dict[str, str], queue_item_id: str) -> str:
        response = self.client.post("/api/v1/runs/dry-run", json={"queueItemId": queue_item_id}, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["runId"]

    def _create_conversation(self, headers: dict[str, str], title: str) -> str:
        response = self.client.post("/api/v1/conversations", json={"title": title}, headers=headers)
        self.assertEqual(response.status_code, 200)
        return response.json()["id"]

    def _start_pipeline(self, headers: dict[str, str], conversation_id: str) -> str:
        response = self.client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            json={"content": "Prepare a safe draft for review."},
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["pipelineRunId"]

    def _save_trend_report(self, report_id: str, report_date: str, user_id: str, created_at: datetime) -> None:
        report = TrendReport(
            id=report_id,
            userId=user_id,
            reportDate=report_date,
            status="completed",
            topic=f"Trend owned by {user_id}",
            createdAt=created_at,
            updatedAt=created_at,
        )
        self.store.upsert(
            "trend_reports",
            {**report.model_dump(mode="json"), "userId": user_id},
            report_date=report.reportDate,
            created_at=report.createdAt,
            status=report.status,
        )

    def _install_safe_trend_service(self, user_id: str) -> None:
        app.state.trend_radar_services[user_id] = TrendRadarService(
            self.settings,
            self.store,
            user_id,
            researcher=SafeTrendResearchClient(),
            x_client=SafeTrendXClient(),
        )

    @staticmethod
    def _x_account(account_id: str, user_id: str, x_user_id: str) -> dict[str, str]:
        return {
            "id": account_id,
            "userId": user_id,
            "xUserId": x_user_id,
            "username": user_id,
            "name": user_id,
            "status": "active",
            "connectedAt": "2026-09-01T00:00:00+00:00",
        }


if __name__ == "__main__":
    unittest.main()
