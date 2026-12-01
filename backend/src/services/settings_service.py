"""Public settings projection."""

from __future__ import annotations

from datetime import datetime

from src.api.schemas import PublicSettingsResponse
from src.config import Settings
from src.services.x_oauth import XOAuthService


def get_public_settings(
    settings: Settings, *, next_publish_allowed_at: datetime | None = None
) -> PublicSettingsResponse:
    """Return non-sensitive settings for the dashboard."""
    return PublicSettingsResponse(
        dryRun=settings.dry_run,
        postingEnabled=settings.posting_enabled,
        logsDir=settings.logs_dir.as_posix(),
        minPostIntervalMinutes=settings.min_post_interval_minutes,
        nextPublishAllowedAt=next_publish_allowed_at,
        xOAuthConfigured=XOAuthService.is_configured(settings),
    )
