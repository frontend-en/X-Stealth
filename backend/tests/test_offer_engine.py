from __future__ import annotations

import csv
import io
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from src.api.schemas import QueueItem
from src.services.funnel_service import FunnelService, build_utm_url
from src.services.quality_service import QualityService
from src.services.queue_service import QueueService
from tests.fakes import InMemoryStore


class OfferEngineTests(unittest.TestCase):
    def test_build_utm_url_preserves_existing_query(self) -> None:
        url = build_utm_url("https://example.com/checklist?ref=site", campaign="audit", content="post_1")
        self.assertIn("ref=site", url)
        self.assertIn("utm_source=x", url)
        self.assertIn("utm_medium=social", url)
        self.assertIn("utm_campaign=audit", url)
        self.assertIn("utm_content=post_1", url)

    def test_quality_gate_requires_offer_metadata(self) -> None:
        service = QueueService(InMemoryStore(), "user-a")
        item = service.create_item("A useful post with no offer metadata.", source="test")

        result = QualityService().evaluate(item, service.list_items()[0])

        self.assertFalse(result.valid)
        self.assertIn("Post pillar is required.", result.errors)
        self.assertIn("Target URL is required.", result.errors)

    def test_ai_studio_editorial_draft_does_not_require_external_url(self) -> None:
        service = QueueService(InMemoryStore(), "user-a")
        item = service.create_item(
            "How to choose a houseplant: start with your light and watering routine.",
            source="ai_studio:pipeline-1",
            pillar="mini_guides",
            cta_type="none",
        )

        result = QualityService().evaluate(item, service.list_items()[0])

        self.assertTrue(result.valid)
        self.assertNotIn("Target URL is required.", result.errors)

    def test_queue_approval_requires_dry_run_passed(self) -> None:
        service = QueueService(InMemoryStore(), "user-a")
        item = service.create_item(
            "Why sites fail: unclear promise.\n\nChecklist:",
            source="test",
            pillar="errors",
            cta_type="checklist",
            target_url="https://example.com/checklist",
            utm_campaign="audit",
            utm_content="post_1",
        )

        with self.assertRaises(ValueError):
            service.approve_item(item.id)

        service.mark_dry_run_passed(item.id, run_id="run_1", quality_score=88, utm_url="https://example.com")
        approved = service.approve_item(item.id)

        self.assertIsNotNone(approved)
        self.assertEqual(approved.status, "approved")

    def test_queue_ids_do_not_use_an_unscoped_count_or_collide_across_owners(self) -> None:
        """Catches ownerless queue COUNT reads and count-based cross-owner ID collisions."""
        store = InMemoryStore()
        fixed = datetime(2026, 9, 1, 10, tzinfo=timezone.utc)

        with patch.object(QueueService, "_now", return_value=fixed):
            item_a = QueueService(store, "user-a").create_item("Owner A draft.")
            item_b = QueueService(store, "user-b").create_item("Owner B draft.")

        self.assertNotEqual(item_a.id, item_b.id)
        self.assertEqual(store.queue_item(item_a.id, user_id="user-a")["userId"], "user-a")
        self.assertEqual(store.queue_item(item_b.id, user_id="user-b")["userId"], "user-b")

    def test_funnel_csv_neutralizes_formula_prefixes(self) -> None:
        """Catches spreadsheet formula execution from private funnel text fields."""
        store = InMemoryStore()
        item = QueueItem(
            id="queue-a",
            text="Safe draft.",
            textLength=11,
            status="draft",
            risk="low",
            source="test",
            userId="user-a",
            notes="=HYPERLINK(\"https://invalid.example\")",
        )
        service = FunnelService(store, "user-a")

        service.log_event(item, status="dry_run_passed")
        row = next(csv.DictReader(io.StringIO(service.export_csv())))

        self.assertEqual(row["notes"], "'=HYPERLINK(\"https://invalid.example\")")


if __name__ == "__main__":
    unittest.main()
