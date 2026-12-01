from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone

from src.config import Settings
from src.services.trend_radar import TrendRadarService
from tests.fakes import InMemoryStore


class FakeResearcher:
    def __init__(self, sources=None) -> None:
        self.sources = sources or [
            {"platform": "reddit", "title": "Reddit discussion", "url": "https://www.reddit.com/r/test/1"},
            {"platform": "web", "title": "News context", "url": "https://example.com/news"},
        ]
        self.focus_queries = []

    async def discover(self, profile, window_hours, allowed_domains=None, focus_query=""):
        self.focus_queries.append(focus_query)
        source = "reddit" if allowed_domains else "web"
        published = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        sources = [dict(item, publishedAt=published) for item in self.sources if item["platform"] == source]
        return {
            "verifiedUrls": [item["url"] for item in sources],
            "candidates": [{"topic": "AI-автоматизация продаж", "summary": source, "sources": sources}],
        }

    async def synthesize(self, profile, window_hours, reddit, web, x_signals, focus_query=""):
        return {
            "topic": "AI-автоматизация продаж",
            "summary": "Тема быстро обсуждается в контексте малого бизнеса.",
            "whyItRose": ["Вышли новые доступные инструменты."],
            "precursors": ["Участники обсуждают экономию времени."],
            "moodClusters": [{"label": "Практический интерес", "description": "Ищут понятные сценарии внедрения."}],
            "opportunity": {
                "audience": "Небольшие отделы продаж",
                "offer": "Настройка AI-помощника для первичного разбора лидов",
                "revenueModel": "Разовая настройка и ежемесячное сопровождение",
                "validationSteps": ["Провести 5 интервью", "Предложить пилот двум компаниям"],
                "risks": ["Нужно проверить качество данных клиента"],
            },
            "sources": self.sources,
        }


class FakeXClient:
    async def collect(self, candidates, window_hours):
        return [{"topic": candidates[0]["topic"], "query": "AI lang:ru", "postsCount": 12, "engagement": 80, "sources": []}]


class FailingXClient:
    async def collect(self, candidates, window_hours):
        raise RuntimeError("X API unavailable")


class TrendRadarTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, researcher=None, x_client=None):
        settings = Settings(trend_radar_timezone="Europe/Moscow", x_bearer_token="test-token")
        return TrendRadarService(
            settings,
            InMemoryStore(),
            "user-a",
            researcher=researcher or FakeResearcher(),
            x_client=x_client or FakeXClient(),
        )

    async def test_builds_confirmed_report_and_deduplicates_the_day(self):
        service = self._service()
        report = await service.run_today()
        repeated = await service.run_today()

        self.assertEqual(report.status, "completed")
        self.assertEqual(report.confidence, "high")
        self.assertEqual(report.opportunity.audience, "Небольшие отделы продаж")
        self.assertIn("ежемесячное сопровождение", report.pipelineContext)
        self.assertEqual(repeated.id, report.id)
        self.assertEqual(len(service.reports.list()), 1)

    async def test_manual_runs_get_independent_history_even_when_started_together(self):
        service = self._service()
        first = await service.run_today()
        one, two = await asyncio.gather(
            service.run_today(force=True, focus_query="One"),
            service.run_today(force=True, focus_query="Two"),
        )

        self.assertEqual(len({first.id, one.id, two.id}), 3)
        self.assertEqual(len(service.reports.list()), 3)
        self.assertEqual((one.focusQuery, two.focusQuery), ("One", "Two"))

    async def test_operator_query_is_passed_to_research_and_saved(self):
        researcher = FakeResearcher()
        service = self._service(researcher=researcher)

        report = await service.run_today(force=True, focus_query=" AI-ассистенты для салонов красоты ")

        self.assertEqual(report.focusQuery, "AI-ассистенты для салонов красоты")
        self.assertEqual(researcher.focus_queries, ["AI-ассистенты для салонов красоты", "AI-ассистенты для салонов красоты"])
        self.assertIn("AI-ассистенты для салонов красоты", report.pipelineContext)

    async def test_marks_report_insufficient_without_independent_source(self):
        service = self._service(researcher=FakeResearcher(sources=[
            {"platform": "reddit", "title": "Reddit discussion", "url": "https://www.reddit.com/r/test/1"},
        ]))
        report = await service.run_today()

        self.assertEqual(report.status, "insufficient_data")
        self.assertEqual(report.confidence, "low")
        self.assertTrue(any("Недостаточно" in warning for warning in report.warnings))

    async def test_records_x_api_failure(self):
        service = self._service(x_client=FailingXClient())
        report = await service.run_today()

        self.assertEqual(report.status, "completed")
        self.assertEqual(report.confidence, "medium")
        self.assertIsNone(report.providerCounts["x"])

    async def test_failure_preserves_latest_success_and_abandoned_run_expires(self):
        class BrokenResearcher(FakeResearcher):
            async def discover(self, *args, **kwargs):
                raise RuntimeError("provider unavailable")

        service = self._service()
        completed = await service.run_today()
        service.researcher = BrokenResearcher()
        failed = await service.run_today(force=True)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(service.reports.latest().id, completed.id)
        old = datetime.now(timezone.utc) - timedelta(minutes=15)
        stale = completed.model_copy(update={"id": "abandoned", "status": "running", "createdAt": old, "updatedAt": old})
        self.assertTrue(service.reports.claim(stale))
        self.assertEqual(service.reports.get("abandoned").status, "failed")
        self.assertEqual(service.reports.finish(stale.model_copy(update={"status": "completed"})).status, "failed")

    async def test_scheduled_retry_preserves_a_failed_attempt(self):
        class BrokenResearcher(FakeResearcher):
            async def discover(self, *args, **kwargs):
                raise RuntimeError("provider unavailable")

        service = self._service(researcher=BrokenResearcher())
        failed = await service.run_today()
        service.researcher = FakeResearcher()
        recovered = await service.run_today()
        repeated = await service.run_today()
        self.assertEqual(failed.status, "failed")
        self.assertEqual(recovered.status, "completed")
        self.assertNotEqual(failed.id, recovered.id)
        self.assertEqual(recovered.id, repeated.id)

    async def test_unverified_stale_or_unrelated_signals_do_not_affect_confidence(self):
        class MixedResearcher(FakeResearcher):
            async def discover(self, *args, **kwargs):
                response = await super().discover(*args, **kwargs)
                if response["candidates"][0]["sources"]:
                    response["candidates"][0]["sources"][0]["publishedAt"] = "2020-01-01T00:00:00Z"
                response["candidates"][0]["sources"].append({
                    "url": "https://unverified.example/item", "title": "fabricated",
                    "publishedAt": datetime.now(timezone.utc).isoformat(),
                })
                return response

        class MixedXClient:
            async def collect(self, candidates, window_hours):
                return [
                    {"topic": "Different topic", "query": "Different", "engagement": 99999, "postsCount": 90},
                    {"topic": candidates[0]["topic"], "query": "Related", "engagement": 0, "postsCount": 0},
                ]

        report = await self._service(MixedResearcher(), MixedXClient()).run_today()
        self.assertEqual(report.confidence, "low")
        self.assertEqual(report.sources, [])
        self.assertEqual(report.providerCounts, {"reddit": 0, "web": 0, "x": 0})

    async def test_same_day_reports_are_deduplicated_per_owner_instead_of_globally(self):
        """Catches a shared daily report ID/store that makes user B reuse user A's report."""
        store = InMemoryStore()
        settings = Settings(trend_radar_timezone="Europe/Moscow", x_bearer_token="test-token")
        owner_a = TrendRadarService(
            settings,
            store,
            user_id="user-a",
            researcher=FakeResearcher(),
            x_client=FakeXClient(),
        )
        owner_b = TrendRadarService(
            settings,
            store,
            user_id="user-b",
            researcher=FakeResearcher(),
            x_client=FakeXClient(),
        )

        report_a = await owner_a.run_today()
        report_b = await owner_b.run_today()

        self.assertEqual(report_a.userId, "user-a")
        self.assertEqual(report_b.userId, "user-b")
        self.assertNotEqual(report_a.id, report_b.id)
        self.assertEqual([item.id for item in owner_a.reports.list()], [report_a.id])
        self.assertEqual([item.id for item in owner_b.reports.list()], [report_b.id])


if __name__ == "__main__":
    unittest.main()
