from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import unittest
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet

from src.config import Settings
from src.services.x_oauth import XOAuthError, XOAuthService, _pkce_challenge
from tests.fakes import InMemoryStore


class XOAuthServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = InMemoryStore()
        self.settings = Settings(
            x_oauth_client_id="client-id",
            x_oauth_client_secret="client-secret",
            x_oauth_redirect_uri="https://app.example.test/api/v1/auth/x/callback",
            x_token_encryption_key=Fernet.generate_key().decode("ascii"),
        )
        self.service = XOAuthService(self.settings, self.store)
        self.service._token_request = lambda _: {  # type: ignore[method-assign]
            "access_token": "access-secret", "refresh_token": "refresh-secret", "expires_in": 7200
        }
        self.service._profile = lambda _: {"id": "42", "username": "owner", "name": "Owner"}  # type: ignore[method-assign]

    def test_login_uses_s256_pkce_and_creates_a_server_session(self) -> None:
        url = self.service.start_login()
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["scope"], ["tweet.read users.read"])

        transaction = next(iter(self.store.tables["oauth_transactions"].values()))
        verifier = self.service._decrypt(transaction["verifier"])
        self.assertEqual(query["code_challenge"], [_pkce_challenge(verifier or "")])

        user, session = self.service.complete(state=query["state"][0], code="one-time-code", error=None)
        self.assertEqual(user["xUserId"], "42")
        self.assertTrue(session)
        self.assertEqual(self.service.session_user(session)["id"], user["id"])
        self.assertNotIn(session, str(self.store.tables["auth_sessions"]))

    def test_state_is_single_use_and_connect_tokens_are_encrypted(self) -> None:
        _, session = self._login()
        user = self.service.session_user(session)
        url = self.service.start_connect(user["id"])
        state = parse_qs(urlparse(url).query)["state"][0]
        self.service.complete(state=state, code="connect-code", error=None)

        account = next(iter(self.store.tables["x_accounts"].values()))
        self.assertEqual(account["userId"], user["id"])
        self.assertNotEqual(account["accessToken"], "access-secret")
        self.assertEqual(self.service.access_token(user["id"], account["id"]), "access-secret")
        with self.assertRaises(XOAuthError):
            self.service.complete(state=state, code="second-code", error=None)

    def test_accounts_are_owned_by_their_user(self) -> None:
        _, session = self._login()
        owner = self.service.session_user(session)
        url = self.service.start_connect(owner["id"])
        self.service.complete(state=parse_qs(urlparse(url).query)["state"][0], code="connect-code", error=None)
        account = self.service.list_accounts(owner["id"])[0]
        self.assertIsNone(self.service.account_for_user("user-other", account["id"]))

    def test_missing_refresh_token_marks_owned_account_for_reauthorization(self) -> None:
        owner, account = self._connected_account("user-owner")
        account["expiresAt"] = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat()
        account["refreshToken"] = None
        self.store.upsert("x_accounts", account)

        caught: Exception | None = None
        try:
            self.service.access_token(owner["id"], account["id"])
        except Exception as exc:  # The regression raises ValueError instead of XOAuthError.
            caught = exc

        self.assertIsInstance(caught, XOAuthError)
        self.assertRegex(str(caught), "Reconnect")
        stored = self.store.x_account(account["id"], user_id=owner["id"])
        self.assertEqual(stored["status"], "reauthorization_required")
        self.assertIsNone(stored["accessToken"])
        self.assertIsNone(stored["refreshToken"])
        self.assertIsNone(stored["expiresAt"])

    def test_refresh_failure_marks_owned_account_for_reauthorization(self) -> None:
        owner, account = self._connected_account("user-owner")
        account["expiresAt"] = datetime(2020, 1, 1, tzinfo=timezone.utc).isoformat()
        self.store.upsert("x_accounts", account)

        def refuse_refresh(_: dict[str, str]) -> dict[str, str]:
            raise XOAuthError("refresh rejected")

        self.service._token_request = refuse_refresh  # type: ignore[method-assign]
        caught: Exception | None = None
        try:
            self.service.access_token(owner["id"], account["id"])
        except Exception as exc:  # The regression raises ValueError instead of XOAuthError.
            caught = exc

        self.assertIsInstance(caught, XOAuthError)
        self.assertRegex(str(caught), "authorization expired")
        stored = self.store.x_account(account["id"], user_id=owner["id"])
        self.assertEqual(stored["status"], "reauthorization_required")
        self.assertIsNone(stored["accessToken"])
        self.assertIsNone(stored["refreshToken"])
        self.assertIsNone(stored["expiresAt"])

    def test_cross_owner_reconnect_rejects_active_and_inactive_accounts_without_mutation(
        self,
    ) -> None:
        for status in ("active", "reauthorization_required"):
            with self.subTest(status=status):
                self.store = InMemoryStore()
                self.service = XOAuthService(self.settings, self.store)
                self.service._token_request = lambda _: {  # type: ignore[method-assign]
                    "access_token": "access-secret",
                    "refresh_token": "refresh-secret",
                    "expires_in": 7200,
                }
                self.service._profile = lambda _: {  # type: ignore[method-assign]
                    "id": "42",
                    "username": "owner",
                    "name": "Owner",
                }
                self._store_user("user-b")
                existing = self._account("user-a", status=status)
                self.store.upsert("x_accounts", existing)
                before = deepcopy(existing)

                url = self.service.start_connect("user-b")
                state = parse_qs(urlparse(url).query)["state"][0]
                with self.assertRaisesRegex(
                    XOAuthError, "already connected to another user"
                ):
                    self.service.complete(state=state, code="connect-code", error=None)

                self.assertEqual(self.store.tables["x_accounts"][existing["id"]], before)
                self.assertEqual(self.service.list_accounts("user-b"), [])

    def test_same_owner_reconnect_reactivates_existing_account(self) -> None:
        self._store_user("user-a")
        existing = self._account("user-a", status="reauthorization_required")
        self.store.upsert("x_accounts", existing)

        url = self.service.start_connect("user-a")
        state = parse_qs(urlparse(url).query)["state"][0]
        user, session = self.service.complete(state=state, code="connect-code", error=None)

        self.assertEqual(user["id"], "user-a")
        self.assertEqual(session, "")
        stored = self.store.x_account(existing["id"], user_id="user-a")
        self.assertEqual(stored["id"], existing["id"])
        self.assertEqual(stored["status"], "active")
        self.assertEqual(self.service.access_token("user-a", existing["id"]), "access-secret")

    def _login(self):
        url = self.service.start_login()
        return self.service.complete(state=parse_qs(urlparse(url).query)["state"][0], code="login-code", error=None)

    def _connected_account(self, user_id: str) -> tuple[dict, dict]:
        self._store_user(user_id)
        url = self.service.start_connect(user_id)
        state = parse_qs(urlparse(url).query)["state"][0]
        user, _ = self.service.complete(state=state, code="connect-code", error=None)
        return user, deepcopy(self.store.x_accounts(user_id=user_id)[0])

    def _store_user(self, user_id: str) -> dict:
        user = {
            "id": user_id,
            "xUserId": f"x-{user_id}",
            "username": user_id,
            "name": user_id,
        }
        self.store.upsert("users", user)
        return user

    @staticmethod
    def _account(user_id: str, *, status: str) -> dict:
        return {
            "id": "x-account-42",
            "userId": user_id,
            "xUserId": "42",
            "username": "owner",
            "name": "Owner",
            "status": status,
            "connectedAt": "2026-09-01T00:00:00+00:00",
            "accessToken": None,
            "refreshToken": None,
            "expiresAt": None,
        }


if __name__ == "__main__":
    unittest.main()
