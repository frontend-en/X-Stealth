"""Regression tests for operator-controlled publication and metadata edits."""

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch

from pydantic import ValidationError

from src.api.schemas import CreateChatMessageRequest, CreateQueueItemRequest, UpdateQueueItemRequest
from src.config import Settings
from src.publishers.base import PublishOutcomeUnknown, PublishResult
from src.scheduler_worker import SchedulerWorker
from src.services.queue_service import QueueService, QueueTransitionError, validate_post_text
from src.services.run_service import RunService
from src.services.settings_service import get_public_settings
from tests.fakes import InMemoryStore


class QueueLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.store = InMemoryStore()
        self.queue = QueueService(self.store, "owner")
        self.settings = Settings(dry_run=False, posting_enabled=True, min_post_interval_minutes=1)

    def _approved(self, publisher=None):
        service = RunService(self.settings, self.queue, None, self.store, publisher=publisher, user_id="owner")
        item = self.queue.create_item(
            "How to test the checklist", pillar="mini_guides", cta_type="checklist",
            target_url="https://example.com/checklist", x_account_id="connected",
            scheduled_for=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        self.assertEqual(service.start_dry_run(item.id).status, "completed")
        return service, self.queue.approve_item(item.id)

    def test_terminal_and_held_items_refuse_all_ordinary_changes(self) -> None:
        service, item = self._approved()
        actions = (service.start_dry_run, self.queue.approve_item, self.queue.skip_item, self.queue.reject_item,
                   lambda item_id: self.queue.update_item(item_id, target_url=None))
        for status in ("posted", "skipped", "rejected", "publishing", "publish_unknown"):
            with self.subTest(status=status):
                seeded = item.model_copy(update={"status": status, "postedAt": item.updatedAt if status == "posted" else None})
                row = seeded.model_dump(mode="json")
                self.store.upsert_queue_item(row)
                for action in actions:
                    with self.assertRaises(QueueTransitionError):
                        action(item.id)
                    self.assertEqual(self.store.queue_item(item.id, user_id="owner"), row)

    def test_stale_dry_run_cannot_override_competing_skip(self) -> None:
        item = self.queue.create_item("How to test a transition")
        both_read = Barrier(2)

        class RacingQueue(QueueService):
            def get_item(self, item_id):
                snapshot = super().get_item(item_id)
                both_read.wait(timeout=2)
                return snapshot

        first = RacingQueue(self.store, "owner")
        second = RacingQueue(self.store, "owner")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(first.skip_item, item.id), pool.submit(second.reject_item, item.id)]
            self.assertEqual(sum(isinstance(future.exception(3), QueueTransitionError) for future in results), 1)
        terminal = self.queue.get_item(item.id)
        self.assertIn(terminal.status, {"skipped", "rejected"})
        with self.assertRaises(QueueTransitionError):
            self.queue.mark_dry_run_passed(item, run_id="old", quality_score=100, utm_url=None)
        self.assertEqual(self.queue.get_item(item.id), terminal)

    def test_nullable_patch_preserves_omissions_and_invalidates_approval_on_change(self) -> None:
        _, item = self._approved()
        self.assertEqual(self.queue.update_item(item.id), item)
        cleared = self.queue.update_item(item.id, x_account_id=None, target_url=None)
        self.assertIsNone(cleared.xAccountId)
        self.assertIsNone(cleared.targetUrl)
        self.assertIsNone(cleared.approvedAt)
        self.assertIsNone(cleared.dryRunId)
        self.assertEqual(cleared.scheduledFor, item.scheduledFor)
        self.assertIsNone(self.queue.update_item(item.id, scheduled_for=None).scheduledFor)

    async def test_unknown_outcome_stays_held_on_later_scheduler_cycle(self) -> None:
        class UncertainPublisher:
            calls = 0

            async def publish_once(self, *args, **kwargs):
                self.calls += 1
                raise PublishOutcomeUnknown("Platform did not confirm.")

        publisher = UncertainPublisher()
        service, item = self._approved(publisher)
        run = service.start_publish(item.id)
        await service._tasks[run.id]
        self.assertEqual(service.get_run(run.id).status, "unknown")
        self.assertEqual(self.queue.get_item(item.id).status, "publish_unknown")
        later = datetime.now(timezone.utc) + timedelta(hours=1)
        with patch.object(RunService, "_now", return_value=later):
            await SchedulerWorker(self.settings, self.store, publisher).run_cycle(later)
            await asyncio.sleep(0)
        self.assertEqual(publisher.calls, 1)
        self.assertEqual(self.queue.reconcile_publish(item.id, posted=True).status, "posted")

    async def test_failed_run_write_releases_lease_and_stale_preview_blocks_publish(self) -> None:
        class SuccessfulPublisher:
            async def publish_once(self, *args, **kwargs):
                return PublishResult(success=True)

        publisher = SuccessfulPublisher()
        service, item = self._approved(publisher)
        stale = service.start_publish(item.id, expected_updated_at=item.updatedAt - timedelta(seconds=1))
        self.assertEqual(stale.status, "blocked")
        with patch.object(self.store, "upsert_run", side_effect=RuntimeError("storage unavailable")):
            with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
                service.start_publish(item.id)
        self.assertFalse(self.store.publish_locked())
        fresh = RunService(self.settings, self.queue, None, self.store, publisher=publisher, user_id="owner")
        run = fresh.start_publish(item.id)
        await fresh._tasks[run.id]
        self.assertEqual(self.queue.get_item(item.id).status, "posted")

    def test_abandoned_publish_is_held_for_reconciliation(self) -> None:
        _, item = self._approved()
        abandoned = self.queue.reserve_publish(item)
        later = abandoned.updatedAt + timedelta(minutes=6)
        with patch.object(QueueService, "_now", return_value=later):
            self.assertEqual(self.queue.get_item(item.id).status, "publish_unknown")
        self.assertEqual(self.queue.reconcile_publish(item.id, posted=False).status, "approved")

    def test_request_and_weighted_length_boundaries(self) -> None:
        for text, length in (("x" * 280, 280), ("中" * 140, 280), ("👨‍👩‍👧‍👦" * 140, 280),
                             ("https://example.com/" + "x" * 300, 23), ("e\u0301", 1)):
            with self.subTest(length=length, prefix=text[:10]):
                self.assertEqual(validate_post_text(text).textLength, length)
                self.assertTrue(validate_post_text(text).valid)
        self.assertFalse(validate_post_text("中" * 141).valid)
        for request, values in (
            (CreateQueueItemRequest, {"text": "Post", "targetUrl": "https://["}),
            (UpdateQueueItemRequest, {"targetUrl": "https://example.com:foo"}),
            (CreateChatMessageRequest, {"content": " \t "}),
        ):
            with self.assertRaises(ValidationError):
                request.model_validate(values)
        oauth = Settings(
            _env_file=None, x_oauth_client_id="id", x_oauth_client_secret="secret",
            x_oauth_redirect_uri="https://example.com/callback", x_token_encryption_key=None,
        )
        self.assertFalse(get_public_settings(oauth).xOAuthConfigured)
