"""Optional always-on X Radar process for deployments that sleep the web API."""

from __future__ import annotations

import asyncio

from src.config import load_settings
from src.database import PostgresStore
from src.logging_config import setup_logging
from src.services.x_radar import XRadar
from src.services.x_radar_live import poll_x_radar, stream_x_radar


async def main() -> None:
    settings = load_settings()
    if not settings.x_bearer_token or settings.x_radar_daily_budget_usd <= 0:
        raise SystemExit("Set X_BEARER_TOKEN and a positive X_RADAR_DAILY_BUDGET_USD.")
    if not (settings.x_radar_poll_enabled or settings.x_radar_stream_enabled):
        raise SystemExit("Enable X_RADAR_POLL_ENABLED or X_RADAR_STREAM_ENABLED.")
    setup_logging(settings.log_level, settings.logs_dir)
    store = PostgresStore(settings.database_url)
    store.bootstrap()
    radar = XRadar(settings, store)
    tasks = []
    if settings.x_radar_poll_enabled:
        tasks.append(poll_x_radar(radar))
    if settings.x_radar_stream_enabled:
        tasks.append(stream_x_radar(radar))
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
