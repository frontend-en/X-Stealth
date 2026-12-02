from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from src.api.app import X_ACTIVITY_PATH, app, get_settings, get_x_radar
from src.config import Settings
from src.services.x_radar import XRadar, RadarBudgetExhausted
from src.services.x_radar_live import ensure_stream_rules, sign_webhook, stream_posts


class RadarStore:
    def __init__(self) -> None:
        self.budgets = {}
        self.signals = {}
        self.leases = {}

    def reserve_x_radar_budget(self, day, value, maximum):
        used = self.x_radar_reserved_budget(day)
        if used + value > maximum:
            return False
        self.budgets[day] = used + value
        return True

    def x_radar_reserved_budget(self, day):
        return self.budgets.get(day, 0)

    def claim_x_radar_lease(self, name, duration):
        if name in self.leases:
            return False
        self.leases[name] = duration
        return True

    def list_x_radar_signals(self, prefix, since, limit):
        rows = [item for key, item in self.signals.items() if key.startswith(prefix) and item[0] >= since]
        return [payload for _, payload in sorted(rows, key=lambda item: item[0], reverse=True)[:limit]]

    def save_x_radar_signals(self, records, *, immutable=False):
        for key, timestamp, payload in records:
            if not immutable or key not in self.signals:
                self.signals[key] = timestamp, payload

    def prune_x_radar_signals(self, before):
        self.signals = {key: item for key, item in self.signals.items() if item[0] >= before}


class XRadarTests(unittest.TestCase):
    def setUp(self):
        self.store = RadarStore()
        self.settings = Settings(
            _env_file=None, x_bearer_token="x-test", x_radar_keywords="OpenAI", x_radar_woeids="1",
            x_radar_daily_budget_usd=Decimal("3"), x_radar_webhook_secret="webhook-test",
        )
        self.radar = XRadar(self.settings, self.store)
        self.now = datetime.now(timezone.utc).replace(second=0, microsecond=0)

    def test_discovers_all_sources_and_keeps_real_count_and_reaction_velocity(self):
        routes = []
        initial = self.now
        news = {"id": "91", "name": "OpenAI объявила запуск", "keywords": ["OpenAI"],
                "cluster_posts_results": [{"post_id": "42"}], "updated_at": initial.isoformat()}

        def fake_api(request):
            route, params = request.url.path, request.url.params
            routes.append(route)
            post = {"id": "42", "created_at": (initial - timedelta(minutes=5)).isoformat(), "text": "Новость",
                    "public_metrics": {"like_count": 10, "impression_count": 1000}}
            if route == "/2/news/search":
                data = [news]
            elif route == "/2/news/91":
                data = {**news, "summary": "Подробности запуска"}
            elif route == "/2/trends/by/woeid/1":
                data = [{"trend_name": "Нейросети", "tweet_count": 400}]
            elif route == "/2/tweets/counts/recent":
                start = datetime.fromisoformat(params["start_time"])
                data = [{"start": start.isoformat(), "tweet_count": 40}]
                if params["granularity"] == "minute":
                    data = [
                        {"start": start.isoformat(), "tweet_count": 12},
                        {"start": (start + timedelta(minutes=15)).isoformat(), "tweet_count": 85},
                    ]
            elif route == "/2/tweets/search/recent":
                data = [post]
            elif route == "/2/tweets":
                self.assertEqual(params["ids"], "42")
                post["public_metrics"]["like_count"] = 20
                data = [post]
            else:
                self.fail(f"Unexpected X API request: {route}")
            self.assertEqual(request.headers["Authorization"], "Bearer x-test")
            return httpx.Response(200, json={"data": data})

        with httpx.Client(transport=httpx.MockTransport(fake_api)) as client, patch(
            "src.services.x_radar.httpx.get", client.get
        ), patch("src.services.x_radar.utc_now", side_effect=lambda: self.now):
            first = self.radar.refresh()
            self.assertEqual({signal.source for signal in first.topics}, {"news", "trends", "watch"})
            news_signal = next(signal for signal in first.topics if signal.source == "news")
            self.assertEqual(news_signal.summary, "Подробности запуска")
            self.assertEqual((news_signal.recentPosts, news_signal.previousPosts), (85, 12))
            self.assertEqual(first.posts[0].reactions, 10)
            self.assertIsNone(first.posts[0].reactionsPerHour)
            before_cooldown = len(routes)
            self.radar.refresh()
            self.assertEqual(len(routes), before_cooldown)
            self.now += timedelta(minutes=30)
            self.store.leases.clear()
            after = self.radar.refresh()
            self.assertEqual(after.posts[0].reactionsPerHour, 20)
            report = self.radar._collect_report([], 24, "OpenAI")
            self.assertEqual(report[0]["postsCount"], 40)
            self.assertEqual(report[0]["countMode"], "total")
            self.assertEqual(report[0]["sources"][0]["url"], "https://x.com/i/web/status/42")

    def test_reserves_budget_before_making_a_request(self):
        with patch("src.services.x_radar.httpx.get") as request:
            self.radar.reserve(self.radar.budget)
            with self.assertRaises(RadarBudgetExhausted):
                self.radar.get("/2/trends/locations", 10)
        request.assert_not_called()

    def test_locations_404_returns_configured_geographies_and_caches_them(self):
        response = httpx.Response(404, request=httpx.Request("GET", "https://api.x.com/2/trends/locations"))
        with patch("src.services.x_radar.httpx.get", return_value=response) as request:
            self.assertEqual(self.radar.locations(), {
                "source": "configured", "items": [{"woeid": 1, "name": "Worldwide"}],
            })
            self.assertEqual(self.radar.locations()["source"], "configured")
            request.assert_called_once()

    def test_normalizes_stream_modes_and_ignores_metadata(self):
        legacy = {"id_str": "42", "created_at": "Tue Mar 21 20:50:14 +0000 2006", "favorite_count": 8, "retweet_count": 2}
        post = stream_posts([legacy], True, self.now)[0]
        self.assertEqual((post.source, post.reactions, post.publishedAt.year), ("powerstream", 10, 2006))
        self.assertEqual(stream_posts({"type": "connection_metadata"}, True, self.now), [])
        standard = {"data": {"id": "42"}, "matching_rules": [{"tag": "trend-radar:ai"}]}
        self.assertEqual(stream_posts(standard, False, self.now)[0].source, "stream")
        standard["matching_rules"] = [{"tag": "another-app-rule"}]
        self.assertEqual(stream_posts(standard, False, self.now), [])

    def test_stream_creates_scoped_rules_only_when_empty(self):
        created = []

        def fake_api(request):
            if request.method == "GET":
                return httpx.Response(200, json={"data": created})
            created.extend(json.loads(request.content)["add"])
            return httpx.Response(201, json={"data": created})

        async def ensure():
            async with httpx.AsyncClient(transport=httpx.MockTransport(fake_api)) as client:
                url = "https://api.x.com/2/tweets/search/stream/rules"
                await ensure_stream_rules(client, self.radar, url, False)
                await ensure_stream_rules(client, self.radar, url, False)

        asyncio.run(ensure())
        self.assertEqual(created, [{"value": '"OpenAI" lang:ru -is:retweet', "tag": "trend-radar:1"}])

    def test_webhook_signatures_crc_and_delivery_deduplication(self):
        secret = self.settings.x_radar_webhook_secret
        token, nonce = "x" * 48, "test-nonce"
        signature = "X-Twitter-Webhooks-Signature-OAuth2"
        event = {"data": {"event_uuid": "123", "event_type": "trends.new",
                          "created_at": self.now.isoformat(),
                          "payload": {"trend_name": "Новый тренд", "location": {"woeid": 1, "name": "Worldwide"}}}}
        body = json.dumps(event).encode()
        originals = app.dependency_overrides.copy()
        app.dependency_overrides[get_x_radar] = lambda: self.radar
        app.dependency_overrides[get_settings] = lambda: self.settings
        self.addCleanup(lambda: (app.dependency_overrides.clear(), app.dependency_overrides.update(originals)))
        client = TestClient(app)
        crc = client.get(X_ACTIVITY_PATH, params={"crc_token": token, "nonce": nonce}, headers={
            signature: sign_webhook(secret, f"crc_token={token}&nonce={nonce}".encode()),
        })
        self.assertEqual(crc.json(), {"response_token": sign_webhook(secret, token.encode())})
        self.assertEqual(client.post(X_ACTIVITY_PATH, content=body, headers={signature: "incorrect"}).status_code, 401)
        headers = {signature: sign_webhook(secret, body)}
        self.assertEqual(client.post(X_ACTIVITY_PATH, content=body, headers=headers).status_code, 200)
        self.assertEqual(client.post(X_ACTIVITY_PATH, content=body, headers=headers).status_code, 200)
        self.assertEqual([row.title for row in self.radar.read_feed().events], ["Новый тренд"])
        self.assertEqual(client.get("/api/v1/trend-radar/x").status_code, 401)
