"""Server-side X OAuth 2.0 PKCE and encrypted account credentials."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken
from loguru import logger

from src.config import Settings

if TYPE_CHECKING:
    from src.database import PostgresStore


class XOAuthError(RuntimeError):
    """Expected OAuth or X API failure safe to show to a dashboard user."""


class XOAuthConfigurationError(XOAuthError):
    """Required server-side OAuth configuration is missing."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class XOAuthService:
    """Own OAuth transitions; raw X access credentials never leave this class."""

    LOGIN_SCOPES = "tweet.read users.read"
    CONNECT_SCOPES = "tweet.read tweet.write users.read offline.access"

    def __init__(self, settings: Settings, store: PostgresStore) -> None:
        self.settings = settings
        self.store = store
        self.log = logger.bind(component="x_oauth")

    def start_login(self) -> str:
        return self._start("login", None)

    def start_connect(self, user_id: str) -> str:
        return self._start("connect", user_id)

    def _start(self, purpose: str, user_id: str | None) -> str:
        self._require_config()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        now = _now()
        transaction = {
            "id": f"oauth-{secrets.token_urlsafe(18)}",
            "stateHash": _sha256(state),
            "verifier": self._cipher().encrypt(verifier.encode("utf-8")).decode("ascii"),
            "purpose": purpose,
            "userId": user_id,
            "createdAt": now.isoformat(),
            "expiresAt": (now + timedelta(minutes=self.settings.x_oauth_transaction_ttl_minutes)).isoformat(),
            "usedAt": None,
        }
        self.store.upsert("oauth_transactions", transaction)
        params = {
            "response_type": "code",
            "client_id": self.settings.x_oauth_client_id,
            "redirect_uri": self.settings.x_oauth_redirect_uri,
            "scope": self.LOGIN_SCOPES if purpose == "login" else self.CONNECT_SCOPES,
            "state": state,
            "code_challenge": _pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        return f"https://x.com/i/oauth2/authorize?{urlencode(params)}"

    def complete(self, *, state: str | None, code: str | None, error: str | None) -> tuple[dict[str, Any], str]:
        if error:
            raise XOAuthError("X authorization was cancelled or rejected.")
        if not state or not code:
            raise XOAuthError("X did not return a complete authorization response.")
        transaction = self.store.auth_oauth_transaction_by_state_hash(_sha256(state))
        if not transaction or transaction.get("usedAt"):
            raise XOAuthError("OAuth state is invalid or has already been used.")
        expires = datetime.fromisoformat(transaction["expiresAt"])
        if expires <= _now():
            raise XOAuthError("OAuth state has expired. Start authorization again.")
        transaction["usedAt"] = _now().isoformat()
        self.store.upsert("oauth_transactions", transaction)
        try:
            verifier = self._cipher().decrypt(transaction["verifier"].encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise XOAuthError("OAuth transaction could not be verified.") from exc
        token = self._token_request(
            {
                "code": code,
                "grant_type": "authorization_code",
                "redirect_uri": self.settings.x_oauth_redirect_uri or "",
                "code_verifier": verifier,
            }
        )
        profile = self._profile(token["access_token"])
        if transaction["purpose"] == "login":
            user = self._upsert_user(profile)
            return user, self.create_session(user["id"])
        user_id = transaction.get("userId")
        if not user_id:
            raise XOAuthError("OAuth connection has no authenticated owner.")
        self._save_account(user_id, profile, token)
        user = self.store.get("users", user_id)
        if not user:
            raise XOAuthError("Authenticated user no longer exists.")
        return user, ""

    def create_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = _now()
        self.store.upsert(
            "auth_sessions",
            {
                "id": f"session-{secrets.token_urlsafe(18)}",
                "tokenHash": _sha256(token),
                "userId": user_id,
                "createdAt": now.isoformat(),
                "expiresAt": (now + timedelta(minutes=self.settings.auth_session_ttl_minutes)).isoformat(),
            },
        )
        return token

    def session_user(self, token: str | None) -> dict[str, Any] | None:
        if not token:
            return None
        session = self.store.auth_session_by_token_hash(_sha256(token))
        if not session or datetime.fromisoformat(session["expiresAt"]) <= _now():
            return None
        return self.store.get("users", session["userId"])

    def revoke_session(self, token: str | None) -> None:
        if not token:
            return
        session = self.store.auth_session_by_token_hash(_sha256(token))
        if session:
            session["expiresAt"] = _now().isoformat()
            self.store.upsert("auth_sessions", session)

    def list_accounts(self, user_id: str) -> list[dict[str, Any]]:
        return [
            self._public_account(account)
            for account in self.store.x_accounts(user_id=user_id)
        ]

    def account_for_user(self, user_id: str, account_id: str) -> dict[str, Any] | None:
        return self.store.x_account(account_id, user_id=user_id)

    def disconnect(self, user_id: str, account_id: str) -> None:
        account = self.account_for_user(user_id, account_id)
        if not account:
            raise XOAuthError("X account was not found.")
        refresh_token = self._decrypt(account.get("refreshToken"))
        if refresh_token:
            try:
                self._token_request({"token": refresh_token}, endpoint="/2/oauth2/revoke")
            except XOAuthError:
                self.log.warning("X token revoke failed", account_id=account_id)
        account.update({"status": "reauthorization_required", "accessToken": None, "refreshToken": None, "expiresAt": None})
        self.store.upsert("x_accounts", account)

    def access_token(self, user_id: str, account_id: str) -> str:
        account = self.account_for_user(user_id, account_id)
        if not account or account.get("status") != "active":
            raise XOAuthError("Reconnect the selected X account before publishing.")
        expiry = datetime.fromisoformat(account["expiresAt"])
        if expiry <= _now() + timedelta(seconds=30):
            account = self._refresh_account(account)
        access_token = self._decrypt(account.get("accessToken"))
        if not access_token:
            raise XOAuthError("Reconnect the selected X account before publishing.")
        return access_token

    def mark_reauthorization_required(self, user_id: str, account_id: str) -> None:
        account = self.account_for_user(user_id, account_id)
        if account:
            account.update({"status": "reauthorization_required", "accessToken": None, "refreshToken": None, "expiresAt": None})
            self.store.upsert("x_accounts", account)

    def _refresh_account(self, account: dict[str, Any]) -> dict[str, Any]:
        refresh_token = self._decrypt(account.get("refreshToken"))
        if not refresh_token:
            self.mark_reauthorization_required(account["userId"], account["id"])
            raise XOAuthError("Reconnect the selected X account before publishing.")
        try:
            token = self._token_request({"refresh_token": refresh_token, "grant_type": "refresh_token"})
        except XOAuthError:
            self.mark_reauthorization_required(account["userId"], account["id"])
            raise XOAuthError("X authorization expired. Reconnect the selected account.")
        account.update(self._encrypted_token_fields(token))
        account["status"] = "active"
        self.store.upsert("x_accounts", account)
        return account

    def _upsert_user(self, profile: dict[str, str]) -> dict[str, Any]:
        existing = self.store.auth_user_by_x_user_id(profile["id"])
        user = {
            "id": existing["id"] if existing else f"user-{profile['id']}",
            "xUserId": profile["id"],
            "username": profile["username"],
            "name": profile["name"],
            "updatedAt": _now().isoformat(),
        }
        self.store.upsert("users", user)
        return user

    def _save_account(self, user_id: str, profile: dict[str, str], token: dict[str, Any]) -> None:
        existing = self.store.auth_x_account_by_x_user_id(profile["id"])
        if existing and existing.get("userId") != user_id:
            raise XOAuthError("This X account is already connected to another user.")
        now = _now()
        account = {
            "id": existing["id"] if existing else f"x-account-{profile['id']}",
            "userId": user_id,
            "xUserId": profile["id"],
            "username": profile["username"],
            "name": profile["name"],
            "status": "active",
            "connectedAt": existing.get("connectedAt") if existing else now.isoformat(),
            **self._encrypted_token_fields(token),
        }
        self.store.upsert("x_accounts", account)

    def _encrypted_token_fields(self, token: dict[str, Any]) -> dict[str, Any]:
        expires_in = int(token.get("expires_in", 7200))
        return {
            "accessToken": self._cipher().encrypt(token["access_token"].encode("utf-8")).decode("ascii"),
            "refreshToken": self._cipher().encrypt(token["refresh_token"].encode("utf-8")).decode("ascii") if token.get("refresh_token") else None,
            "expiresAt": (_now() + timedelta(seconds=expires_in)).isoformat(),
        }

    def _profile(self, access_token: str) -> dict[str, str]:
        payload = self._json_request(
            f"{self.settings.x_api_base_url.rstrip('/')}/2/users/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        data = payload.get("data") or {}
        if not all(data.get(key) for key in ("id", "username", "name")):
            raise XOAuthError("X did not return a usable user profile.")
        return {"id": str(data["id"]), "username": str(data["username"]), "name": str(data["name"])}

    def _token_request(self, values: dict[str, str], endpoint: str = "/2/oauth2/token") -> dict[str, Any]:
        self._require_config()
        payload = urlencode({"client_id": self.settings.x_oauth_client_id, **values}).encode("utf-8")
        credentials = f"{self.settings.x_oauth_client_id}:{self.settings.x_oauth_client_secret}".encode("utf-8")
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Authorization": f"Basic {base64.b64encode(credentials).decode('ascii')}",
        }
        return self._json_request(f"{self.settings.x_api_base_url.rstrip('/')}{endpoint}", payload, headers)

    @staticmethod
    def _json_request(url: str, payload: bytes | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        request = Request(url, data=payload, headers=headers or {}, method="POST" if payload is not None else "GET")
        try:
            with urlopen(request, timeout=20) as response:  # nosec B310: configured X HTTPS endpoints only
                body = response.read().decode("utf-8")
                return json.loads(body) if body else {}
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                message = detail.get("detail") or detail.get("title") or "X API request failed."
            except Exception:
                message = "X API request failed."
            raise XOAuthError(str(message)) from exc
        except (URLError, TimeoutError) as exc:
            raise XOAuthError("X API is temporarily unavailable.") from exc

    def _require_config(self) -> None:
        require_oauth_cipher(self.settings)

    def _cipher(self) -> Fernet:
        return require_oauth_cipher(self.settings)

    @staticmethod
    def is_configured(settings: Settings) -> bool:
        try:
            require_oauth_cipher(settings)
        except XOAuthConfigurationError:
            return False
        return True

    @staticmethod
    def _decrypt(value: str | None) -> str | None:
        if not value:
            return None
        # The bound instance is needed for key access; this helper is rebound below.
        raise AssertionError("Use _decrypt_value")

    def _decrypt(self, value: str | None) -> str | None:  # type: ignore[override]
        if not value:
            return None
        try:
            return self._cipher().decrypt(value.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise XOAuthError("Stored X credentials cannot be decrypted.") from exc

    @staticmethod
    def _public_account(account: dict[str, Any]) -> dict[str, Any]:
        return {key: account[key] for key in ("id", "xUserId", "username", "name", "status", "connectedAt")}


def require_oauth_cipher(settings: Settings) -> Fernet:
    if not all((settings.x_oauth_client_id, settings.x_oauth_client_secret, settings.x_oauth_redirect_uri,
                settings.x_token_encryption_key)):
        raise XOAuthConfigurationError("X OAuth is not configured on this server.")
    try:
        return Fernet((settings.x_token_encryption_key or "").encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise XOAuthConfigurationError("X_TOKEN_ENCRYPTION_KEY is invalid.") from exc
