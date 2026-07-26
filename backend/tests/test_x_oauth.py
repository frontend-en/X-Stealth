from __future__ import annotations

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

    def _login(self):
        url = self.service.start_login()
        return self.service.complete(state=parse_qs(urlparse(url).query)["state"][0], code="login-code", error=None)


if __name__ == "__main__":
    unittest.main()
