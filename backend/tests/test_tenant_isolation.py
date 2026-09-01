from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

os.environ["DASHBOARD_PASSWORD"] = "test-dashboard-password"
os.environ["AUTH_COOKIE_SECURE"] = "false"

from src.agent.pipeline import PipelineOrchestrator, StageResult  # noqa: E402
from src.api.app import (  # noqa: E402
    AUTH_COOKIE_NAME,
    PASSWORD_GATE_COOKIE_NAME,
    app,
    get_artifact_service,
    get_pipeline_orchestrator,
    get_settings,
    get_trend_radar_service,
)
from src.api.auth import DashboardAuth  # noqa: E402
from src.api.schemas import PostCandidate, TrendReport  # noqa: E402
from src.config import Settings  # noqa: E402
from src.database import PostgresStore  # noqa: E402
from src.services.artifact_service import ArtifactService  # noqa: E402
from src.services.trend_radar import TrendRadarService  # noqa: E402
from src.services.x_oauth import XOAuthService  # noqa: E402
from tests.fakes import InMemoryStore  # noqa: E402


class RecordingCursor:
    """Minimal psycopg cursor double that records the repository SQL boundary."""

    def __init__(
        self, *, one: list[dict] | None = None, many: list[list[dict]] | None = None
    ) -> None:
        self.one = list(one or [])
        self.many = list(many or [])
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
    def _store(self, cursor: RecordingCursor) -> tuple[PostgresStore, RecordingConnection]:
        store = PostgresStore("postgresql://unused")
        store._schema_ready = True
        connection = RecordingConnection(cursor)
        return store, connection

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
        self.assertEqual(len(owner_queries), 8)
        for query, parameters in owner_queries:
            with self.subTest(query=query):
                self.assertIn("user_id = %s", query)
                self.assertIn("user-a", parameters)

    def test_scheduler_queue_items_is_the_explicit_cross_tenant_read(self) -> None:
        cursor = RecordingCursor(
            many=[[{"payload": {"id": "queue-a"}}, {"payload": {"id": "queue-b"}}]]
        )
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            items = store.scheduler_queue_items(limit=2)

        self.assertEqual([item["id"] for item in items], ["queue-a", "queue-b"])
        query, parameters = cursor.executions[-1]
        self.assertNotIn("user_id =", query)
        self.assertEqual(parameters, (2,))

    def test_legacy_rows_require_an_explicit_owner_before_any_update(self) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
                store.migrate_legacy_owner(None)

        self.assertFalse(any(query.startswith("UPDATE ") for query, _ in cursor.executions))

    def test_legacy_migration_assigns_one_owner_and_makes_all_owner_columns_mandatory(
        self,
    ) -> None:
        cursor = RecordingCursor(one=[{"has_legacy": True}])
        store, connection = self._store(cursor)

        with patch.object(store, "_connect", return_value=connection):
            store.migrate_legacy_owner("legacy-42")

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
        }
        updated_tables = {
            query.split()[1]
            for query, parameters in cursor.executions
            if query.startswith("UPDATE ") and parameters == ("user-legacy-42", "user-legacy-42")
        }
        owner_updates = [
            query for query, _ in cursor.executions if query.startswith("UPDATE ")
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
        cursor = RecordingCursor()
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
        ):
            with self.subTest(table=table):
                self.assertIn(f"{table}_user_id_idx ON {table} (user_id", applied_sql)

    def test_blank_legacy_owner_setting_is_treated_as_absent(self) -> None:
        self.assertIsNone(Settings(legacy_owner_x_user_id="   ").legacy_owner_x_user_id)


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
        self.orchestrator = PipelineOrchestrator(self.settings, store=self.store, client=FakeStageClient())
        self.trend_radar = TrendRadarService(self.settings, self.store)
        app.state.store = self.store
        app.state.dashboard_auth = self.dashboard_auth
        app.dependency_overrides[get_settings] = lambda: self.settings
        app.dependency_overrides[get_pipeline_orchestrator] = lambda: self.orchestrator
        app.dependency_overrides[get_trend_radar_service] = lambda: self.trend_radar
        app.dependency_overrides[get_artifact_service] = lambda: ArtifactService(self.settings)
        self.client = TestClient(app)
        self.user_a_headers = auth_headers(self.store, self.dashboard_auth, "user-a", "x-user-a")
        self.user_b_headers = auth_headers(self.store, self.dashboard_auth, "user-b", "x-user-b")

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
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
            "artifact_a": "trace-user-a-proof__zip",
            "artifact_b": "trace-user-b-proof__zip",
        }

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
