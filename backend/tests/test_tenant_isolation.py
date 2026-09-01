from __future__ import annotations

import csv
import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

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
from src.services.artifact_service import ArtifactService  # noqa: E402
from src.services.trend_radar import TrendRadarService  # noqa: E402
from src.services.x_oauth import XOAuthService  # noqa: E402
from tests.fakes import InMemoryStore  # noqa: E402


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
