"""X API v2 publishing adapter using a connected user's OAuth token."""

from __future__ import annotations

import asyncio
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.config import Settings
from src.publishers.base import PublishOutcomeUnknown, PublishResult
from src.services.x_oauth import XOAuthError, XOAuthService


class XPublisher:
    """Create one post through the official X API without browser automation."""

    def __init__(self, settings: Settings, oauth: XOAuthService) -> None:
        self.settings = settings
        self.oauth = oauth

    async def publish_once(self, text: str, *, user_id: str | None = None, x_account_id: str | None = None) -> PublishResult:
        if not user_id or not x_account_id:
            return PublishResult(success=False, message="Choose a connected X account before publishing.")
        try:
            token = self.oauth.access_token(user_id, x_account_id)
            payload = await asyncio.to_thread(self._create_post, text, token)
        except XOAuthError as exc:
            return PublishResult(success=False, message=str(exc))
        data = payload.get("data") if isinstance(payload, dict) else None
        post_id = data.get("id") if isinstance(data, dict) else None
        if not post_id:
            raise PublishOutcomeUnknown("X did not confirm the post. Check the account before retrying.")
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
            if 400 <= exc.code < 500 and exc.code not in {408, 409}:
                raise XOAuthError("X rejected the request to create the post.") from exc
            raise PublishOutcomeUnknown("X did not confirm the post. Check the account before retrying.") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise PublishOutcomeUnknown("X did not confirm the post. Check the account before retrying.") from exc
