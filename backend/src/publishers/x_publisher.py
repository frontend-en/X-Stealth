"""X API v2 publishing adapter using a connected user's OAuth token."""

from __future__ import annotations

import asyncio
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.config import Settings
from src.publishers.base import PublishResult
from src.services.x_oauth import XOAuthError, XOAuthService


class XPublisher:
    """Create one post through the official X API without browser automation."""

    def __init__(self, settings: Settings, oauth: XOAuthService) -> None:
        self.settings = settings
        self.oauth = oauth

    async def publish_once(self, text: str, *, user_id: str | None = None, x_account_id: str | None = None) -> PublishResult:
        if not user_id or not x_account_id:
            return PublishResult(success=False, message="Choose a connected X account before publishing.")
        token = self.oauth.access_token(user_id, x_account_id)
        try:
            payload = await asyncio.to_thread(self._create_post, text, token)
        except XOAuthError as exc:
            raise RuntimeError(str(exc)) from exc
        post_id = (payload.get("data") or {}).get("id")
        if not post_id:
            raise RuntimeError("X did not confirm a created post.")
        return PublishResult(success=True, message=f"Post published on X (id: {post_id}).")

    def _create_post(self, text: str, token: str) -> dict:
        request = Request(
            f"{self.settings.x_api_base_url.rstrip('/')}/2/tweets",
            data=json.dumps({"text": text}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=20) as response:  # nosec B310: fixed official X API endpoint
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code in {401, 403}:
                raise XOAuthError("X refused this account's token. Reconnect the account.") from exc
            raise XOAuthError("X could not create the post.") from exc
        except (URLError, TimeoutError) as exc:
            # Never retry a timed-out create request automatically: its outcome may be unknown.
            raise XOAuthError("X did not confirm the post; check the account before retrying.") from exc
