"""Run registry and execution service."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from datetime import datetime, timezone

from src.api.schemas import Artifact, RunDetail, RunRecord, RunStatus
from src.config import Settings
from src.publishers.base import PublishArtifact, Publisher
from src.publishers.x_publisher import XPublisher
from src.services.funnel_service import FunnelService
from src.services.quality_service import QualityService
from src.services.artifact_service import ArtifactService
from src.services.queue_service import QueueService, validate_post_text
from src.database import PostgresStore
from src.services.x_oauth import XOAuthService


class RunService:
    """Manage dry-run and publish runs."""

    def __init__(
        self,
        settings: Settings,
        queue_service: QueueService,
        artifact_service: ArtifactService | None,
        store: PostgresStore,
        publisher: Publisher | None = None,
        user_id: str | None = None,
        oauth: XOAuthService | None = None,
    ) -> None:
        self.settings = settings
        self.queue_service = queue_service
        self.artifact_service = artifact_service
        self.publisher = publisher or XPublisher(settings, oauth or XOAuthService(settings, store))
        self.store = store
        self.quality_service = QualityService()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._owns_publish_lock = False
        self.user_id = user_id

    def list_runs(self, limit: int = 50) -> list[RunRecord]:
        runs = self._read_runs()
        return sorted(runs, key=lambda run: run.startedAt or datetime.min.replace(tzinfo=timezone.utc), reverse=True)[
            :limit
        ]

    def get_run(self, run_id: str) -> RunDetail | None:
        for run in self._read_runs():
            if run.id == run_id:
                return RunDetail(**run.model_dump(), logs=[])
        return None

    def start_dry_run(self, queue_item_id: str) -> RunRecord:
        item = self.queue_service.get_item(queue_item_id)
        now = self._now()
        run = RunRecord(
            id=self._make_run_id(now),
            queueItemId=queue_item_id,
            mode="dry_run",
            status="completed",
            startedAt=now,
            finishedAt=now,
            message="Dry run completed. Publishing was skipped.",
            artifacts=[],
            userId=item.userId if item else self.user_id,
            xAccountId=item.xAccountId if item else None,
        )
        if item is None:
            run.status = "failed"
            run.message = "Queue item was not found."
        else:
            quality = self.quality_service.evaluate(item, self.queue_service.list_items(limit=200)[0])
            run.qualityScore = quality.qualityScore
            if not quality.valid:
                run.status = "blocked"
                run.message = "; ".join(quality.errors)
                self._funnel_service(item).log_event(
                    item,
                    status="dry_run_blocked",
                    run_id=run.id,
                    quality_score=quality.qualityScore,
                    notes=run.message,
                )
            else:
                updated = self.queue_service.mark_dry_run_passed(
                    queue_item_id,
                    run_id=run.id,
                    quality_score=quality.qualityScore,
                    utm_url=quality.utmUrl,
                )
                self._funnel_service(updated or item).log_event(
                    updated or item,
                    status="dry_run_passed",
                    run_id=run.id,
                    quality_score=quality.qualityScore,
                    notes=run.message,
                )
        self._append_run(run)
        return run

    def can_start_publish(self, queue_item_id: str | None = None) -> tuple[bool, str | None]:
        if self.settings.dry_run or not self.settings.posting_enabled:
            return False, "Publishing is disabled by backend configuration."
        if any(not task.done() for task in self._tasks.values()):
            return False, "Another publish run is already active."
        if self.store is not None and self.store.publish_locked():
            return False, "Another publish run is already active."
        if self.store is None and self._publish_lock_path.exists():
            return False, "Another publish run is already active."
        account_id: str | None = None
        if queue_item_id is not None:
            candidate = self.queue_service.get_item(queue_item_id)
            account_id = candidate.xAccountId if candidate else None
        next_allowed_at = self.next_publish_allowed_at(account_id)
        if next_allowed_at is not None and self._now() < next_allowed_at:
            return False, f"Next publish attempt is allowed at {next_allowed_at.isoformat()}."
        if queue_item_id is not None:
            item = self.queue_service.get_item(queue_item_id)
            if item is None:
                return False, "Queue item was not found."
            if item.status != "approved":
                return False, "Queue item must be approved before publishing."
            if not item.xAccountId:
                return False, "Choose a connected X account before publishing."
            if not self._has_successful_dry_run(item):
                return False, "A successful dry-run is required after the latest draft change."
            if self._publish_attempt_count(item.id) >= self.settings.scheduler_max_publish_attempts:
                return False, "Maximum publish attempts have been reached for this queue item."
        return True, None

    def start_publish(self, queue_item_id: str) -> RunRecord:
        item = self.queue_service.get_item(queue_item_id)
        now = self._now()
        run = RunRecord(
            id=self._make_run_id(now),
            queueItemId=queue_item_id,
            mode="publish",
            status="queued",
            startedAt=now,
            finishedAt=None,
            message="Publish run queued.",
            artifacts=[],
            userId=item.userId if item else self.user_id,
            xAccountId=item.xAccountId if item else None,
        )
        if item is None:
            run.status = "failed"
            run.finishedAt = now
            run.message = "Queue item was not found."
            self._append_run(run)
            return run

        allowed, reason = self.can_start_publish(queue_item_id)
        if not allowed:
            run.status = "blocked"
            run.finishedAt = now
            run.message = reason or "Publishing is not allowed."
            self._append_run(run)
            self._funnel_service(item).log_event(item, status="publish_blocked", run_id=run.id, notes=run.message)
            return run

        validation = validate_post_text(item.text)
        if not validation.valid:
            run.status = "blocked"
            run.finishedAt = now
            run.message = "; ".join(validation.errors)
            self._append_run(run)
            return run

        run.qualityScore = item.qualityScore
        if not self._acquire_publish_lock():
            run.status = "blocked"
            run.finishedAt = self._now()
            run.message = "Another publish run is already active."
            self._append_run(run)
            self._funnel_service(item).log_event(item, status="publish_blocked", run_id=run.id, notes=run.message)
            return run
        self._append_run(run)
        try:
            self._tasks[run.id] = asyncio.create_task(self._execute_publish(run, item))
        except Exception:
            self._release_publish_lock()
            raise
        return run

    async def _execute_publish(self, run: RunRecord, item) -> None:
        running = run.model_copy(update={"status": "running", "message": "Publish run started."})
        self._append_run(running)
        self._funnel_service(item).log_event(item, status="publish_started", run_id=run.id)
        try:
            try:
                result = await self.publisher.publish_once(item.text, user_id=item.userId, x_account_id=item.xAccountId)
                artifacts = self._register_publish_artifacts(
                    result.artifacts,
                    item.userId or self.user_id,
                )
                if not result.success:
                    raise RuntimeError(result.message or "Publish run failed.")
            except Exception as exc:
                artifacts = self._latest_artifacts(item.userId or self.user_id)
                failed = running.model_copy(
                    update={
                        "status": "failed",
                        "finishedAt": self._now(),
                        "message": str(exc),
                        "artifacts": artifacts,
                    }
                )
                self._append_run(failed)
                self._funnel_service(item).log_event(item, status="publish_failed", run_id=run.id, notes=str(exc))
                return

            posted_item = self.queue_service.mark_posted(item.id) or item
            completed = running.model_copy(
                update={
                    "status": "completed",
                    "finishedAt": self._now(),
                    "message": result.message or "Publish run completed.",
                    "artifacts": artifacts,
                }
            )
            self._append_run(completed)
            self._funnel_service(posted_item).log_event(posted_item, status="posted", run_id=run.id)
        finally:
            self._release_publish_lock()

    def _latest_artifacts(self, user_id: str | None) -> list[Artifact]:
        service = self.artifact_service
        if service is None or service.user_id != user_id:
            service = ArtifactService(self.settings, self.store, user_id)
        return service.list_artifacts(limit=5)

    def _register_publish_artifacts(
        self,
        outputs: tuple[PublishArtifact, ...],
        user_id: str | None,
    ) -> list[Artifact]:
        service = self.artifact_service
        if service is None or service.user_id != user_id:
            service = ArtifactService(self.settings, self.store, user_id)
        return [
            service.register_artifact(output.path, output.type, created_at=output.created_at)
            for output in outputs
        ]

    def _funnel_service(self, item) -> FunnelService:
        return FunnelService(self.store, item.userId or self.user_id)

    def _read_runs(self) -> list[RunRecord]:
        return [RunRecord.model_validate(row) for row in self.store.runs(user_id=self.user_id)]

    def _append_run(self, run: RunRecord) -> None:
        self.store.upsert_run(run.model_dump(mode="json"))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _make_run_id(now: datetime) -> str:
        return f"run-{now.strftime('%Y%m%d-%H%M%S-%f')}"

    def _has_successful_dry_run(self, item) -> bool:
        if not item.dryRunId:
            return False
        for run in self._read_runs():
            if run.id == item.dryRunId and run.queueItemId == item.id:
                return run.mode == "dry_run" and run.status == "completed"
        return False

    def next_publish_allowed_at(self, x_account_id: str | None = None) -> datetime | None:
        """Return the UTC time at which a new real publish attempt may start."""
        attempts = [
            run.startedAt
            for run in self._read_runs()
            if run.mode == "publish"
            and run.status in {"running", "completed", "failed"}
            and run.startedAt is not None
            and (x_account_id is None or run.xAccountId == x_account_id)
        ]
        if not attempts:
            return None
        return max(attempts) + timedelta(minutes=self.settings.min_post_interval_minutes)

    def _publish_attempt_count(self, queue_item_id: str) -> int:
        return sum(
            run.queueItemId == queue_item_id
            and run.mode == "publish"
            and run.status in {"running", "completed", "failed"}
            for run in self._read_runs()
        )

    def _acquire_publish_lock(self) -> bool:
        """Atomically reserve PostgreSQL for one publish attempt."""
        claimed = self.store.claim_publish_lock()
        self._owns_publish_lock = claimed
        return claimed

    def _release_publish_lock(self) -> None:
        if not self._owns_publish_lock:
            return
        self.store.release_publish_lock()
        self._owns_publish_lock = False
