"""Runtime configuration."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent


class Settings(BaseSettings):
    """Settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=(BACKEND_ROOT / ".env", PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    log_level: str = "INFO"
    cors_origins: str = ""
    dashboard_password: str | None = None
    auth_session_ttl_minutes: int = Field(default=480, ge=5, le=10080)
    auth_cookie_secure: bool = False
    dry_run: bool = True
    posting_enabled: bool = False
    headless: bool = True
    database_url: str = "postgresql://x_autoposter:x_autoposter@localhost:55432/x_autoposter"
    frontend_base_url: str = "http://127.0.0.1:5173"

    x_oauth_client_id: str | None = None
    x_oauth_client_secret: str | None = None
    x_oauth_redirect_uri: str | None = None
    x_token_encryption_key: str | None = None
    x_oauth_transaction_ttl_minutes: int = Field(default=10, ge=1, le=60)
    x_api_base_url: str = "https://api.x.com"
    logs_dir: Path = Path("logs")
    screenshots_dir: Path = Path("screenshots")
    traces_dir: Path = Path("traces")

    min_post_interval_minutes: int = Field(default=180, ge=1, le=10080)
    scheduler_poll_seconds: int = Field(default=30, ge=5, le=3600)
    scheduler_max_publish_attempts: int = Field(default=3, ge=1, le=10)

    agent_enabled: bool = True
    agent_publish_requires_approval: bool = True
    agent_require_successful_dry_run_before_publish: bool = True

    openai_api_key: str | None = None
    openai_model: str | None = None
    x_bearer_token: str | None = None
    x_radar_keywords: str = "OpenAI,ChatGPT,Claude,AI automation,автоматизация ИИ"
    x_radar_woeids: str = "1"
    x_radar_language: str = Field(default="ru", pattern=r"^[a-z]{2,3}(-[A-Z]{2})?$")
    x_radar_daily_budget_usd: Decimal = Field(default=Decimal("0.50"), ge=0, le=10000, decimal_places=3)
    x_radar_news_item_budget_usd: Decimal = Field(default=Decimal("0.010"), gt=0, le=100, decimal_places=3)
    x_radar_poll_minutes: int = Field(default=30, ge=5, le=1440)
    x_radar_poll_enabled: bool = False
    x_radar_stream_enabled: bool = False
    x_radar_stream_mode: Literal["filtered", "powerstream"] = "filtered"
    x_radar_webhook_secret: str | None = None
    x_radar_webhook_oauth1: bool = False
    trend_radar_timezone: str = "Europe/Moscow"
    trend_radar_profile: str = (
        "Русскоязычный рынок России и СНГ: новые легальные и этичные модели заработка с помощью ИИ "
        "для владельцев малого бизнеса и самостоятельных специалистов"
    )
    trend_radar_window_hours: int = Field(default=24, ge=6, le=168)

def load_settings() -> Settings:
    """Load application settings."""
    return Settings()
