"""Multi-tenant Trend Radar cron orchestration tests."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.config import Settings
from src.trend_radar_worker import TrendRadarWorker
from tests.fakes import InMemoryStore


class TrendRadarWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_enumerates_tenants_and_continues_after_one_owner_fails(self) -> None:
        """Catches reuse of the legacy migration owner or fail-fast single-owner cron."""

        class RecordingStore(InMemoryStore):
            def __init__(self) -> None:
                super().__init__()
                self.bootstrap_values: list[str | None] = []
                self.enumeration_calls = 0

            def bootstrap(self, legacy_owner_x_user_id: str | None) -> None:
                self.bootstrap_values.append(legacy_owner_x_user_id)

            def trend_radar_tenant_user_ids(self) -> list[str]:
                self.enumeration_calls += 1
                return ["user-a", "user-b"]

        store = RecordingStore()
        constructed: list[str] = []
        attempted: list[str] = []

        def service_factory(settings: Settings, received_store, user_id: str):
            self.assertIs(received_store, store)
            constructed.append(user_id)

            class OwnerService:
                async def run_today(self):
                    attempted.append(user_id)
                    if user_id == "user-a":
                        raise RuntimeError("owner A research failed")
                    return SimpleNamespace(
                        reportDate="2026-09-01",
                        status="completed",
                    )

            return OwnerService()

        settings = Settings(legacy_owner_x_user_id="migration-owner-only")
        worker = TrendRadarWorker(settings, store, service_factory=service_factory)

        exit_code = await worker.run_once()

        self.assertEqual(exit_code, 1)
        self.assertEqual(store.bootstrap_values, ["migration-owner-only"])
        self.assertEqual(store.enumeration_calls, 1)
        self.assertEqual(constructed, ["user-a", "user-b"])
        self.assertEqual(attempted, ["user-a", "user-b"])
        self.assertNotIn("user-migration-owner-only", constructed)


if __name__ == "__main__":
    unittest.main()
