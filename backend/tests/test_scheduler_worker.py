"""Scheduler eligibility and publish-interval tests without browser access."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.api.schemas import QueueItem, RunRecord
from src.config import Settings
from src.publishers.base import PublishArtifact, PublishResult
from src.publishers.fake import FakePublisher
from src.services.artifact_service import ArtifactService
from src.scheduler_worker import SchedulerWorker
from src.services.queue_service import QueueService
from src.services.run_service import RunService
from tests.fakes import InMemoryStore


class SchedulerWorkerTests(unittest.TestCase):
    def _settings(self, root: Path) -> Settings:
        auth_path = root / "auth.json"
        auth_path.write_text("{}", encoding="utf-8")
        return Settings(
            dry_run=False,
            posting_enabled=True,
            auth_state_path=auth_path,
            logs_dir=root / "logs",
            screenshots_dir=root / "screenshots",
            traces_dir=root / "traces",
        )

    @staticmethod
    def _item(item_id: str, status: str, scheduled_for: datetime | None, user_id: str = "user-a") -> QueueItem:
        return QueueItem(
            id=item_id,
            text="A concise approved post.",
            textLength=24,
            status=status,
            risk="low",
            source="test",
            scheduledFor=scheduled_for,
            createdAt=datetime(2026, 1, 1, tzinfo=timezone.utc),
            userId=user_id,
        )

    def test_scheduler_uses_only_explicit_cross_tenant_selection_then_owner_bound_services(self) -> None:
        """Catches ownerless QueueService/RunService reads in the real scheduler cycle."""
        with tempfile.TemporaryDirectory() as temp_dir:
            class OwnerAFailingStore(InMemoryStore):
                def queue_item(self, item_id: str, user_id: str | None = None):
                    if item_id == "due-a" and user_id == "user-a":
                        raise RuntimeError("owner A read failed")
                    return super().queue_item(item_id, user_id=user_id)

            class RecordingPublisher(FakePublisher):
                def __init__(self) -> None:
                    super().__init__()
                    self.calls: list[tuple[str | None, str | None]] = []

                async def publish_once(self, text: str, *, user_id: str | None = None, x_account_id: str | None = None):
                    self.calls.append((user_id, x_account_id))
                    return await super().publish_once(text, user_id=user_id, x_account_id=x_account_id)

            store = OwnerAFailingStore()
            publisher = RecordingPublisher()
            worker = SchedulerWorker(self._settings(Path(temp_dir)), store, publisher=publisher)
            now = datetime(2026, 1, 2, tzinfo=timezone.utc)
            invalid = self._item("invalid-owner", "approved", now - timedelta(minutes=2), user_id="")
            due_a = self._item("due-a", "approved", now - timedelta(minutes=1), user_id="user-a").model_copy(
                update={"dryRunId": "dry-a", "xAccountId": "account-a"}
            )
            due_b = self._item("due-b", "approved", now - timedelta(seconds=1), user_id="user-b").model_copy(
                update={"dryRunId": "dry-b", "xAccountId": "account-b"}
            )
            store.tables["queue_items"][invalid.id] = invalid.model_dump(mode="json")
            store.tables["queue_items"][due_a.id] = due_a.model_dump(mode="json")
            store.tables["queue_items"][due_b.id] = due_b.model_dump(mode="json")
            for owner, item in (("user-a", due_a), ("user-b", due_b)):
                store.upsert_run(
                    RunRecord(
                        id=f"dry-{owner[-1]}",
                        queueItemId=item.id,
                        mode="dry_run",
                        status="completed",
                        startedAt=now - timedelta(minutes=1),
                        finishedAt=now - timedelta(minutes=1),
                        userId=owner,
                    ).model_dump(mode="json")
                )

            async def run_worker_cycle() -> None:
                await worker.run_cycle(now)
                await asyncio.sleep(0)

            asyncio.run(run_worker_cycle())

            self.assertEqual(len(store.runs(user_id="user-a")), 1)
            self.assertEqual(len(store.runs(user_id="user-b")), 2)
            scheduled_run = next(row for row in store.runs(user_id="user-b") if row["mode"] == "publish")
            self.assertEqual(scheduled_run["userId"], "user-b")
            self.assertEqual(scheduled_run["xAccountId"], "account-b")
            self.assertEqual(publisher.calls, [("user-b", "account-b")])
            self.assertEqual(store.tables["queue_items"]["due-a"]["status"], "approved")
            self.assertEqual(store.tables["queue_items"]["due-b"]["status"], "posted")

    def test_due_selection_ignores_more_than_two_hundred_newer_decoys_and_progresses_by_limit(self) -> None:
        """Catches Python-side due filtering and a batch that repeatedly hides older work."""
        with tempfile.TemporaryDirectory() as temp_dir:
            store = InMemoryStore()
            worker = SchedulerWorker(
                self._settings(Path(temp_dir)),
                store,
                publisher=FakePublisher(),
            )
            now = datetime(2026, 1, 2, tzinfo=timezone.utc)
            due_ids: list[str] = []
            for index in range(3):
                owner = f"user-due-{index}"
                item = self._item(
                    f"due-{index}",
                    "approved",
                    now - timedelta(minutes=3 - index),
                    user_id=owner,
                ).model_copy(
                    update={"dryRunId": f"dry-{index}", "xAccountId": f"account-{index}"}
                )
                due_ids.append(item.id)
                store.upsert_queue_item(item.model_dump(mode="json"))
                store.upsert_run(
                    RunRecord(
                        id=f"dry-{index}",
                        queueItemId=item.id,
                        mode="dry_run",
                        status="completed",
                        startedAt=now - timedelta(minutes=5),
                        finishedAt=now - timedelta(minutes=5),
                        userId=owner,
                    ).model_dump(mode="json")
                )

            for index in range(225):
                status = "approved" if index % 2 else "draft"
                scheduled_for = now + timedelta(days=1) if status == "approved" else None
                decoy = self._item(
                    f"decoy-{index:03d}",
                    status,
                    scheduled_for,
                    user_id=f"user-decoy-{index}",
                ).model_copy(update={"createdAt": now + timedelta(minutes=index)})
                store.upsert_queue_item(decoy.model_dump(mode="json"))

            async def run_three_small_cycles() -> None:
                for _ in range(3):
                    await worker.run_cycle(now, limit=1)
                    await asyncio.sleep(0)

            asyncio.run(run_three_small_cycles())

            self.assertEqual(
                [store.tables["queue_items"][item_id]["status"] for item_id in due_ids],
                ["posted", "posted", "posted"],
            )
            self.assertTrue(
                all(store.tables["queue_items"][f"decoy-{index:03d}"]["status"] != "posted" for index in range(225))
            )

    def test_scalar_malformed_row_isolated_without_aborting_valid_due_item(self) -> None:
        """Catches exception logging that calls .get() on a non-mapping row."""
        with tempfile.TemporaryDirectory() as temp_dir:
            now = datetime(2026, 1, 2, tzinfo=timezone.utc)

            class ScalarRowStore(InMemoryStore):
                def scheduler_due_queue_items(self, *, now: datetime, limit: int):
                    return [17, self.tables["queue_items"]["due-valid"]]

            store = ScalarRowStore()
            item = self._item(
                "due-valid", "approved", now - timedelta(minutes=1), user_id="user-valid"
            ).model_copy(update={"dryRunId": "dry-valid", "xAccountId": "account-valid"})
            store.upsert_queue_item(item.model_dump(mode="json"))
            store.upsert_run(
                RunRecord(
                    id="dry-valid",
                    queueItemId=item.id,
                    mode="dry_run",
                    status="completed",
                    startedAt=now - timedelta(minutes=2),
                    finishedAt=now - timedelta(minutes=2),
                    userId="user-valid",
                ).model_dump(mode="json")
            )
            worker = SchedulerWorker(
                self._settings(Path(temp_dir)), store, publisher=FakePublisher()
            )

            async def run_worker_cycle() -> None:
                await worker.run_cycle(now)
                await asyncio.sleep(0)

            asyncio.run(run_worker_cycle())

            self.assertEqual(store.tables["queue_items"]["due-valid"]["status"], "posted")

    def test_worker_refuses_to_start_when_owner_bootstrap_fails(self) -> None:
        class RefusingStore(InMemoryStore):
            def bootstrap(self, _legacy_owner_x_user_id: str | None) -> None:
                raise RuntimeError("LEGACY_OWNER_X_USER_ID is required")

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(RuntimeError, "LEGACY_OWNER_X_USER_ID"):
                SchedulerWorker(self._settings(Path(temp_dir)), RefusingStore())

    def test_respects_publish_interval(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            settings = self._settings(root)
            store = InMemoryStore()
            service = RunService(settings, QueueService(store, "user-a"), None, store=store, user_id="user-a")
            started_at = datetime.now(timezone.utc)
            service._append_run(
                RunRecord(
                    id="run-1",
                    queueItemId="item-1",
                    mode="publish",
                    status="failed",
                    startedAt=started_at,
                    finishedAt=started_at,
                    message="failed",
                    userId="user-a",
                )
            )

            allowed, reason = service.can_start_publish()

            self.assertFalse(allowed)
            self.assertIn("Next publish attempt", reason or "")

    def test_run_ids_remain_unique_when_the_clock_is_frozen(self) -> None:
        """Catches timestamp-only run IDs that turn a second write into an overwrite."""
        with tempfile.TemporaryDirectory() as temp_dir:
            store = InMemoryStore()
            queue = QueueService(store, "user-a")
            service = RunService(
                self._settings(Path(temp_dir)),
                queue,
                None,
                store=store,
                user_id="user-a",
            )
            item = queue.create_item("Frozen-clock dry run.")
            fixed = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)

            with patch.object(service, "_now", return_value=fixed):
                first = service.start_dry_run(item.id)
                second = service.start_dry_run(item.id)

            self.assertNotEqual(first.id, second.id)
            self.assertEqual(len(store.runs(user_id="user-a")), 2)


class RunArtifactRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_result_artifacts_are_registered_under_the_run_owner_before_persistence(self) -> None:
        """Catches run artifacts exposed from a publisher result without an owner DB record."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for directory in (root / "logs", root / "screenshots", root / "traces"):
                directory.mkdir()
            trace_path = root / "traces" / "publish-proof.zip"
            trace_path.write_bytes(b"owner-scoped trace")
            settings = Settings(
                dry_run=False,
                posting_enabled=True,
                logs_dir=root / "logs",
                screenshots_dir=root / "screenshots",
                traces_dir=root / "traces",
            )
            class ArtifactOrderingStore(InMemoryStore):
                def upsert_run(self, payload):
                    for artifact in payload.get("artifacts") or []:
                        if artifact["id"] not in self.tables["artifact_records"]:
                            raise AssertionError("run exposed an artifact before DB registration")
                    super().upsert_run(payload)

            store = ArtifactOrderingStore()
            queue = QueueService(store, "user-a")
            artifacts = ArtifactService(settings, store, "user-a")
            publisher = FakePublisher(
                PublishResult(
                    success=True,
                    message="Published.",
                    artifacts=(PublishArtifact(path=trace_path, type="trace"),),
                )
            )
            service = RunService(
                settings,
                queue,
                artifacts,
                store=store,
                publisher=publisher,
                user_id="user-a",
            )
            item = queue.create_item(
                "How to audit one workflow step. Checklist: https://example.com/checklist",
                pillar="mini_guides",
                cta_type="checklist",
                target_url="https://example.com/checklist",
                utm_campaign="audit",
                utm_content="proof",
                x_account_id="account-a",
            )
            dry_run = service.start_dry_run(item.id)
            queue.approve_item(item.id)

            publish = service.start_publish(item.id)
            await service._tasks[publish.id]
            completed = service.get_run(publish.id)

            self.assertEqual(dry_run.status, "completed")
            self.assertEqual(completed.status, "completed")
            self.assertEqual(len(completed.artifacts), 1)
            self.assertEqual(completed.artifacts[0].name, "publish-proof.zip")
            self.assertEqual(store.count("artifact_records", user_id="user-a"), 1)
            self.assertEqual(ArtifactService(settings, store, "user-b").list_artifacts(), [])


if __name__ == "__main__":
    unittest.main()
