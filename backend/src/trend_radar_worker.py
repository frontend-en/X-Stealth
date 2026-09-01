"""One-shot entry point for the daily Render Trend Radar cron job."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from loguru import logger

from .config import Settings, load_settings
from .database import PostgresStore
from .logging_config import setup_logging
from .services.trend_radar import TrendRadarService


class TrendRadarWorker:
    """Run the owner-scoped Trend Radar once for every application tenant."""

    def __init__(
        self,
        settings: Settings,
        store: PostgresStore | None = None,
        *,
        service_factory: Callable[..., TrendRadarService] = TrendRadarService,
    ) -> None:
        self.settings = settings
        self.store = store or PostgresStore(settings.database_url)
        self.store.bootstrap(settings.legacy_owner_x_user_id)
        self.service_factory = service_factory
        self.log = logger.bind(component="trend_radar_worker")

    async def run_once(self) -> int:
        owners = self.store.trend_radar_tenant_user_ids()
        if not owners:
            self.log.info("Trend Radar found no application tenants")
            return 0

        failed = False
        for user_id in owners:
            try:
                report = await self.service_factory(
                    self.settings,
                    self.store,
                    user_id,
                ).run_today()
                self.log.info(
                    "Trend Radar owner run finished",
                    user_id=user_id,
                    report_date=report.reportDate,
                    status=report.status,
                )
                if report.status not in {"completed", "insufficient_data"}:
                    failed = True
            except Exception:
                failed = True
                self.log.exception(
                    "Trend Radar owner run failed",
                    user_id=user_id,
                )
        return 1 if failed else 0


async def async_main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level, settings.logs_dir)
    return await TrendRadarWorker(settings).run_once()


def main() -> None:
    raise SystemExit(asyncio.run(async_main()))


if __name__ == "__main__":
    main()
