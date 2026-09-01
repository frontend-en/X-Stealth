from __future__ import annotations

import os
import unittest

from fastapi.testclient import TestClient

os.environ["DASHBOARD_PASSWORD"] = "test-dashboard-password"

from src.agent.pipeline import PipelineOrchestrator  # noqa: E402
from src.api.app import AUTH_COOKIE_NAME, PASSWORD_GATE_COOKIE_NAME, app, get_pipeline_orchestrator  # noqa: E402
from src.api.auth import DashboardAuth  # noqa: E402
from src.config import Settings  # noqa: E402
from src.services.x_oauth import XOAuthService  # noqa: E402
from tests.fakes import InMemoryStore  # noqa: E402


class PipelineAgentApiTests(unittest.TestCase):
    def setUp(self) -> None:
        store = InMemoryStore()
        self.orchestrator = PipelineOrchestrator(Settings(), store, user_id="user-42")
        self.other_orchestrator = PipelineOrchestrator(Settings(), store, user_id="user-84")
        app.state.pipeline_orchestrators = {
            "user-42": self.orchestrator,
            "user-84": self.other_orchestrator,
        }
        app.state.store = store
        app.state.dashboard_auth = DashboardAuth()
        self.client = TestClient(app)
        gate_token = app.state.dashboard_auth.create_session(ttl_minutes=5)
        user = {"id": "user-42", "xUserId": "42", "username": "owner", "name": "Owner"}
        store.upsert("users", user)
        oauth_token = XOAuthService(Settings(), store).create_session(user["id"])
        self.headers = {"Cookie": f"{PASSWORD_GATE_COOKIE_NAME}={gate_token}; {AUTH_COOKIE_NAME}={oauth_token}"}
        other_user = {"id": "user-84", "xUserId": "84", "username": "other", "name": "Other"}
        store.upsert("users", other_user)
        other_oauth_token = XOAuthService(Settings(), store).create_session(other_user["id"])
        self.other_headers = {
            "Cookie": f"{PASSWORD_GATE_COOKIE_NAME}={gate_token}; {AUTH_COOKIE_NAME}={other_oauth_token}"
        }

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        del app.state.pipeline_orchestrators
        del app.state.store

    def test_authenticated_users_resolve_distinct_cached_orchestrators(self) -> None:
        owner = self.client.get("/api/v1/pipeline-agents", headers=self.headers)
        other = self.client.get("/api/v1/pipeline-agents", headers=self.other_headers)

        self.assertEqual(owner.status_code, 200)
        self.assertEqual(other.status_code, 200)
        self.assertIs(app.state.pipeline_orchestrators["user-42"], self.orchestrator)
        self.assertIs(app.state.pipeline_orchestrators["user-84"], self.other_orchestrator)

    def test_lists_and_updates_pipeline_agent_configurations(self) -> None:
        listed = self.client.get("/api/v1/pipeline-agents", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()), 7)

        payload = {
            "name": "Custom Ghostwriter",
            "russianName": "Автор идей",
            "role": "Готовит проверяемые варианты",
            "description": "Создаёт варианты для выбора редактором.",
            "instructions": "Пиши конкретно и не добавляй неподтверждённые факты.",
        }
        updated = self.client.put("/api/v1/pipeline-agents/ghostwriter", json=payload, headers=self.headers)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["name"], payload["name"])
        self.assertFalse(updated.json()["usesWebSearch"])

        other = self.client.get("/api/v1/pipeline-agents", headers=self.other_headers)
        self.assertEqual(other.status_code, 200)
        other_ghostwriter = next(item for item in other.json() if item["id"] == "ghostwriter")
        self.assertNotEqual(other_ghostwriter["name"], payload["name"])

        unknown = self.client.put("/api/v1/pipeline-agents/missing", json=payload, headers=self.headers)
        self.assertEqual(unknown.status_code, 404)

        invalid = self.client.put("/api/v1/pipeline-agents/ghostwriter", json={**payload, "name": ""}, headers=self.headers)
        self.assertEqual(invalid.status_code, 422)


if __name__ == "__main__":
    unittest.main()
