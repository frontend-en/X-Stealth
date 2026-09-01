"""Production scheduler for approved, due X publishing queue items."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from loguru import logger

from .config import Settings, load_settings
from .database import PostgresStore
from .logging_config import setup_logging
from .api.schemas import QueueItem
from .publishers.base import Publisher
from .services.artifact_service import ArtifactService
from .services.queue_service import QueueService
from .services.run_service import RunService


class SchedulerWorker:
    """Poll the managed queue without bypassing publishing safeguards."""

    def __init__(
        self,
        settings: Settings,
        store: PostgresStore | None = None,
        publisher: Publisher | None = None,
    ) -> None:
        self.settings = settings
        self.store = store or PostgresStore(settings.database_url)
        self.store.bootstrap(settings.legacy_owner_x_user_id)
        self.publisher = publisher
        self.log = logger.bind(component="scheduler")

    async def run_forever(self) -> None:
        self.log.info("Scheduler worker started", poll_seconds=self.settings.scheduler_poll_seconds)
        while True:
            await self.run_cycle()
            await asyncio.sleep(self.settings.scheduler_poll_seconds)

    async def run_cycle(self, now: datetime | None = None) -> None:
        """Start at most one eligible publish attempt for the current cycle."""
        current_time = now or datetime.now(timezone.utc)
        items: list[QueueItem] = []
        for raw in self.store.scheduler_queue_items(limit=200):
            try:
                owner = str(raw.get("userId") or "").strip()
                if not owner:
                    raise ValueError("Queue item has no owner")
                items.append(QueueItem.model_validate(raw))
            except Exception:
                self.log.warning(
                    "Scheduler skipped malformed or ownerless item",
                    queue_item_id=raw.get("id"),
                )
        due_items = sorted(
            (
                item
                for item in items
                if item.status == "approved"
                and item.scheduledFor is not None
                and item.scheduledFor <= current_time
            ),
            key=lambda item: item.scheduledFor or current_time,
        )
        if not due_items:
            self.log.debug("Scheduler found no due approved items")
            return

        self.log.info("Scheduler found due approved items", count=len(due_items))
        for item in due_items:
            try:
                owner = str(item.userId or "").strip()
                queue_service = QueueService(self.store, owner)
                artifact_service = ArtifactService(self.settings, self.store, owner)
                run_service = RunService(
                    self.settings,
                    queue_service,
                    artifact_service,
                    store=self.store,
                    publisher=self.publisher,
                    user_id=owner,
                )
                allowed, reason = run_service.can_start_publish(item.id)
                if not allowed:
                    self.log.warning(
                        "Scheduler skipped due item",
                        queue_item_id=item.id,
                        reason=reason,
                    )
                    continue

                run = run_service.start_publish(item.id)
                self.log.info(
                    "Scheduler started publish run",
                    queue_item_id=item.id,
                    run_id=run.id,
                    status=run.status,
                )
                return
            except Exception:
                self.log.exception(
                    "Scheduler failed one owner-scoped item",
                    queue_item_id=item.id,
                    user_id=item.userId,
                )


async def async_main() -> int:
    settings = load_settings()
    setup_logging(settings.log_level, settings.logs_dir)
    for directory in (settings.logs_dir, settings.screenshots_dir, settings.traces_dir):
        directory.mkdir(parents=True, exist_ok=True)
    store = PostgresStore(settings.database_url)
    await SchedulerWorker(settings, store).run_forever()
    return 0


def main() -> None:
    try:
        raise SystemExit(asyncio.run(async_main()))
    except KeyboardInterrupt:
        logger.warning("Scheduler interrupted")
        raise SystemExit(130)
    except Exception:
        logger.exception("Scheduler failed")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
