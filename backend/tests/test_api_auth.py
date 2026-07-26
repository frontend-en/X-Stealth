from __future__ import annotations

import os
import unittest

from fastapi.testclient import TestClient

os.environ["DASHBOARD_PASSWORD"] = "test-dashboard-password"
os.environ["AUTH_COOKIE_SECURE"] = "false"

from src.api.app import app, get_oauth_service  # noqa: E402
from src.api.auth import DashboardAuth  # noqa: E402


class FakeOAuth:
    def __init__(self) -> None:
        self.login_starts = 0
        self.revoked_tokens: list[str | None] = []

    def start_login(self) -> str:
        self.login_starts += 1
        return "https://x.example.test/authorize"

    def session_user(self, _: str | None):
        return None

    def revoke_session(self, token: str | None) -> None:
        self.revoked_tokens.append(token)


class DashboardAuthApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.oauth = FakeOAuth()
        app.state.dashboard_auth = DashboardAuth()
        app.dependency_overrides[get_oauth_service] = lambda: self.oauth
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_password_gate_must_complete_before_x_oauth_can_start(self) -> None:
        blocked = self.client.get("/api/v1/auth/x/login", follow_redirects=False)
        self.assertEqual(blocked.status_code, 401)
        self.assertEqual(self.oauth.login_starts, 0)

        wrong_password = self.client.post("/api/v1/auth/login", json={"password": "wrong"})
        self.assertEqual(wrong_password.status_code, 401)

        accepted = self.client.post("/api/v1/auth/login", json={"password": "test-dashboard-password"})
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json(), {"authenticated": False, "passwordAccepted": True, "user": None})

        oauth_start = self.client.get("/api/v1/auth/x/login", follow_redirects=False)
        self.assertEqual(oauth_start.status_code, 302)
        self.assertEqual(oauth_start.headers["location"], "https://x.example.test/authorize")
        self.assertEqual(self.oauth.login_starts, 1)

        logout = self.client.post("/api/v1/auth/logout")
        self.assertEqual(logout.status_code, 200)
        self.assertEqual(logout.json(), {"authenticated": False, "passwordAccepted": False, "user": None})

    def test_password_gate_blocks_x_oauth_before_its_dependencies_run(self) -> None:
        def unexpected_oauth_dependency():
            raise AssertionError("OAuth dependency should not run before the password gate.")

        app.dependency_overrides[get_oauth_service] = unexpected_oauth_dependency

        blocked = self.client.get("/api/v1/auth/x/login", follow_redirects=False)

        self.assertEqual(blocked.status_code, 401)


if __name__ == "__main__":
    unittest.main()
