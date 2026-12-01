from __future__ import annotations

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest.mock import patch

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
        self.store = store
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

    def test_concurrent_same_user_cache_misses_construct_once_and_preserve_other_users(self) -> None:
        app.state.pipeline_orchestrators = {}
        real_orchestrator = PipelineOrchestrator
        first_constructing = Event()
        second_constructing = Event()
        release_first = Event()
        counter_lock = Lock()
        construction_count = 0

        class DelayedPipelineOrchestrator(real_orchestrator):
            def __init__(self, *args, **kwargs) -> None:
                nonlocal construction_count
                with counter_lock:
                    construction_count += 1
                    ordinal = construction_count
                if ordinal == 1:
                    first_constructing.set()
                    if not release_first.wait(timeout=5):
                        raise TimeoutError("Timed out waiting to release the first cache construction")
                elif kwargs.get("user_id") == "user-42":
                    second_constructing.set()
                super().__init__(*args, **kwargs)

        def resolve(user_id: str) -> PipelineOrchestrator:
            return get_pipeline_orchestrator(Settings(), self.store, {"id": user_id})

        with patch("src.api.app.PipelineOrchestrator", DelayedPipelineOrchestrator):
            with ThreadPoolExecutor(max_workers=3) as executor:
                first_future = executor.submit(resolve, "user-42")
                self.assertTrue(first_constructing.wait(timeout=5))
                second_future = executor.submit(resolve, "user-42")
                other_future = executor.submit(resolve, "user-84")
                second_constructing.wait(timeout=2)
                release_first.set()
                first = first_future.result(timeout=5)
                second = second_future.result(timeout=5)
                other = other_future.result(timeout=5)

        self.assertIs(first, second)
        self.assertEqual(construction_count, 2)
        self.assertIsNot(first, other)
        self.assertEqual(set(app.state.pipeline_orchestrators), {"user-42", "user-84"})
        self.assertIs(app.state.pipeline_orchestrators["user-42"], first)
        self.assertIs(app.state.pipeline_orchestrators["user-84"], other)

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

    def test_custom_prompt_is_saved_on_the_run(self) -> None:
        conversation = self.orchestrator.create_conversation("Product campaign")
        endpoint = f"/api/v1/conversations/{conversation.id}/messages"
        content = "Draft a post about finding creators for a release."
        custom_prompt = "Write for independent musicians.\nMention Lumix."
        with patch.object(self.orchestrator, "_execute"):
            response = self.client.post(
                endpoint, json={"content": content, "customPrompt": f" {custom_prompt} "}, headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        run_id = response.json()["pipelineRunId"]

        detail = self.client.get(f"/api/v1/conversations/{conversation.id}", headers=self.headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["messages"][0]["content"], content)
        self.assertEqual(detail.json()["runs"][0]["id"], run_id)
        self.assertEqual(detail.json()["runs"][0]["customPrompt"], custom_prompt)

        invalid = self.client.post(endpoint, json={"content": content, "customPrompt": "x" * 6001}, headers=self.headers)
        self.assertEqual(invalid.status_code, 422)

    def test_product_briefs_are_account_scoped_and_snapshotted_in_session_history(self) -> None:
        catalog = "/api/v1/products"
        brief = {
            "name": "Lumix", "description": "Подбор TikTok-креаторов для релиза.",
            "audience": "Независимые музыканты", "guidance": "Пиши о конкретном релизе.",
            "targetUrl": "https://example.com/lumix",
        }
        created = self.client.post(catalog, json=brief, headers=self.headers)
        self.assertEqual(created.status_code, 201)
        product = created.json()
        product_endpoint = f"{catalog}/{product['id']}"
        self.assertEqual(self.client.get(catalog, headers=self.headers).json(), [product])
        self.assertEqual(self.client.get(product_endpoint, headers=self.headers).json(), product)
        self.assertEqual(self.client.get(catalog, headers=self.other_headers).json(), [])
        self.assertEqual(self.client.put(product_endpoint, json=brief, headers=self.other_headers).status_code, 404)

        session = self.orchestrator.create_conversation("Product campaign")
        endpoint = f"/api/v1/conversations/{session.id}/messages"
        message = {"content": "Write an X post.", "productId": product["id"], "customPrompt": "Make it concise."}
        other_session = self.other_orchestrator.create_conversation("Other account")
        other_endpoint = f"/api/v1/conversations/{other_session.id}/messages"
        self.assertEqual(self.client.post(other_endpoint, json=message, headers=self.other_headers).status_code, 404)
        self.assertEqual(self.other_orchestrator.get_conversation(other_session.id).runs, [])

        with patch.object(self.orchestrator, "_execute"):
            first = self.client.post(endpoint, json=message, headers=self.headers)
            updated = self.client.put(
                product_endpoint, json={**brief, "guidance": "Покажи пример подборки."}, headers=self.headers,
            )
            second = self.client.post(endpoint, json=message, headers=self.headers)
        self.assertEqual((first.status_code, updated.status_code, second.status_code), (200, 200, 200))

        detail = self.client.get(f"/api/v1/conversations/sessions/{session.sessionNumber}", headers=self.headers)
        self.assertEqual(detail.status_code, 200)
        runs = {run["id"]: run for run in detail.json()["runs"]}
        first_run = runs[first.json()["pipelineRunId"]]
        self.assertEqual(first_run["product"], product)
        self.assertEqual(first_run["customPrompt"], message["customPrompt"])
        self.assertEqual(runs[second.json()["pipelineRunId"]]["product"], updated.json())


if __name__ == "__main__":
    unittest.main()
