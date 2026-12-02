"""Official X discovery, volume, and engagement signals for Trend Radar."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Any, TypeVar
from urllib.parse import urlencode

import httpx
from loguru import logger

from src.api.schemas import XRadarFeed, XRadarSignal
from src.config import Settings
from src.database import PostgresStore

POST_FIELDS = "created_at,public_metrics"
NEWS_FIELDS = "name,summary,updated_at,keywords,contexts,cluster_posts_results"
BURST_MINUTES = 15
FEED_AGE = timedelta(hours=24)
STATE_AGE = timedelta(days=7)
REFRESH_COOLDOWN = timedelta(minutes=5)
MILLIUSD_PER_POST = 5
MILLIUSD_PER_COUNT = 5
MILLIUSD_PER_TREND = 10
X_ERRORS = (httpx.HTTPError, ValueError)
Result = TypeVar("Result")


class RadarBudgetExhausted(Exception):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def clean_text(value: Any, length: int) -> str:
    return " ".join(value.split())[:length] if isinstance(value, str) else ""


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def data_rows(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def x_id(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value) else None


def count(value: Any) -> int:
    return max(0, value) if type(value) is int else 0


def topic_key(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


def x_post_url(post_id: str) -> str:
    return f"https://x.com/i/web/status/{post_id}"


def x_search_url(topic: str) -> str:
    return f"https://x.com/search?{urlencode({'q': topic, 'f': 'live'})}"


def post_signal(post: dict[str, Any], now: datetime, source: str = "search") -> XRadarSignal | None:
    post_id = x_id(post.get("id"))
    if not post_id:
        return None
    metrics = post.get("public_metrics")
    reactions = None
    if isinstance(metrics, dict) and metrics:
        reactions = sum(count(metrics.get(key)) for key in ("reply_count", "quote_count", "like_count"))
        reactions += count(metrics.get("repost_count", metrics.get("retweet_count")))
    return XRadarSignal(
        id=post_id, source=source, title=clean_text(post.get("text"), 240) or f"Пост {post_id}",
        url=x_post_url(post_id), observedAt=now, publishedAt=timestamp(post.get("created_at")),
        reactions=reactions,
    )


def news_signal(item: dict[str, Any], now: datetime, source: str = "news") -> XRadarSignal | None:
    news_id, title = x_id(item.get("id")), clean_text(item.get("name"), 240)
    if not news_id or not title:
        return None
    post_ids = list(dict.fromkeys(
        post_id for row in data_rows(item.get("cluster_posts_results"))
        if (post_id := x_id(row.get("post_id")))
    ))[:8]
    keywords = item["keywords"] if isinstance(item.get("keywords"), list) else []
    contexts = item.get("contexts")
    entities = contexts.get("entities") if isinstance(contexts, dict) else None
    if not keywords and isinstance(entities, dict):
        keywords = [value for kind in ("products", "organizations", "people")
                    for value in (entities[kind] if isinstance(entities.get(kind), list) else [])]
    return XRadarSignal(
        id=news_id, source=source, title=title, observedAt=now,
        publishedAt=timestamp(item.get("updated_at")) or timestamp(item.get("last_updated_at_ms")),
        summary=clean_text(item.get("summary"), 650), postIds=post_ids,
        keywords=[word for value in keywords if (word := clean_text(value, 80))][:4],
        url=x_post_url(post_ids[0]) if post_ids else x_search_url(title),
    )


def volume_delta(signal: XRadarSignal) -> float:
    recent, previous = signal.recentPosts or 0, signal.previousPosts or 0
    return (recent - previous) / max(5, previous) if recent >= 5 else 0


class XRadar:
    """Public watchlist, shared API budget, and private per-report enrichment."""

    def __init__(self, settings: Settings, store: PostgresStore) -> None:
        self.settings = settings
        self.store = store
        self.log = logger.bind(component="x_radar")
        self.budget = int(settings.x_radar_daily_budget_usd * 1000)
        self.news_cost = int(settings.x_radar_news_item_budget_usd * 1000)
        self.base_url = settings.x_api_base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {settings.x_bearer_token}"}
        self.keywords = list(dict.fromkeys(filter(None, (
            clean_text(value, 120) for value in settings.x_radar_keywords.split(",")
        ))))[:5]
        self.woeids = list(dict.fromkeys(
            int(part.strip()) for part in settings.x_radar_woeids.split(",")
            if re.fullmatch(r"[0-9]{1,10}", part.strip()) and 0 < int(part.strip()) <= 2147483647
        ))[:5]

    def reserve(self, amount: int) -> None:
        if not self.store.reserve_x_radar_budget(utc_now().date(), amount, self.budget):
            raise RadarBudgetExhausted

    def get(self, path: str, cost: int, **params: Any) -> dict[str, Any]:
        self.reserve(cost)
        response = httpx.get(f"{self.base_url}{path}", params=params, headers=self.headers, timeout=12.0)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or ("data" not in payload and payload.get("errors")):
            raise ValueError("Invalid or unsuccessful X API response")
        return payload

    def call(self, operation: Callable[..., Result], label: str, warnings: list[str], *args: Any) -> Result | None:
        try:
            return operation(*args)
        except RadarBudgetExhausted:
            message = "Дневной бюджет запросов X исчерпан."
        except X_ERRORS as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            self.log.warning("X API request failed", operation=label, status=status, error_type=type(exc).__name__)
            message = f"X · {label}: {status or 'временно недоступно'}."
        if message not in warnings:
            warnings.append(message)
        return None

    def query(self, phrase: str, keywords: list[str] | None = None) -> str | None:
        literals = [" ".join(re.findall(r"[\w+#]+", term))[:120].strip() for term in (keywords or [phrase])]
        terms = list(dict.fromkeys(literal for literal in literals if literal))
        if not terms:
            return None
        phrases = " ".join(f'"{term}"' for term in terms[:2])
        return f"{phrases} lang:{self.settings.x_radar_language} -is:retweet"

    def read_feed(self) -> XRadarFeed:
        enabled = bool(self.settings.x_bearer_token)
        activity = bool(self.settings.x_radar_webhook_secret)
        feed = XRadarFeed(
            enabled=enabled, budgetMilliUsd=self.budget,
            pollingEnabled=enabled and self.settings.x_radar_poll_enabled,
            streamEnabled=enabled and self.settings.x_radar_stream_enabled,
            streamMode=self.settings.x_radar_stream_mode,
            activityEnabled=activity,
        )
        if not (enabled or activity):
            return feed
        now = utc_now()
        snapshots = self.store.list_x_radar_signals("feed:", now - FEED_AGE, 1)
        if snapshots:
            snapshot = XRadarFeed.model_validate(snapshots[0])
            feed.updatedAt, feed.topics, feed.posts, feed.warnings = (
                snapshot.updatedAt, snapshot.topics, snapshot.posts, snapshot.warnings
            )
        events = self.store.list_x_radar_signals("event:activity:", now - FEED_AGE, 20)
        events.extend(self.store.list_x_radar_signals("event:post:", now - FEED_AGE, 20))
        feed.events = sorted([XRadarSignal.model_validate(row) for row in events],
                             key=lambda event: event.observedAt, reverse=True)
        feed.reservedMilliUsd = self.store.x_radar_reserved_budget(now.date())
        return feed

    def _news(self, query: str, hours: int) -> list[dict[str, Any]]:
        return data_rows(self.get("/2/news/search", 3 * self.news_cost, query=query, max_age_hours=hours,
                                  max_results=3, **{"news.fields": NEWS_FIELDS}).get("data"))

    def _news_detail(self, news_id: str) -> dict[str, Any]:
        item = self.get(f"/2/news/{news_id}", self.news_cost, **{"news.fields": NEWS_FIELDS}).get("data")
        return item if isinstance(item, dict) else {}

    def _trends(self, woeid: int) -> tuple[list[dict[str, Any]], str]:
        payload = self.get(f"/2/trends/by/woeid/{woeid}", MILLIUSD_PER_TREND, max_trends=12,
                           **{"trend.fields": "trend_name,tweet_count"})
        location = (payload.get("meta") or {}).get("location") or {}
        return data_rows(payload.get("data")), clean_text(location.get("name"), 80)

    def locations(self) -> dict[str, Any]:
        now = utc_now()
        saved = self.store.list_x_radar_signals("locations:", now - timedelta(days=1), 1)
        if saved:
            return saved[0]
        try:
            rows = data_rows(self.get("/2/trends/locations", MILLIUSD_PER_TREND).get("data"))
            catalog = {"items": rows, "source": "x"}
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            self.log.warning("X trend locations unavailable; showing configured WOEIDs", status=404)
            catalog = {
                "source": "configured",
                "items": [{"woeid": woeid, "name": "Worldwide" if woeid == 1 else f"WOEID {woeid}"}
                          for woeid in self.woeids],
            }
        self.store.save_x_radar_signals([("locations:all", now, catalog)])
        return catalog

    def _counts(self, query: str, start: datetime, end: datetime, granularity: str) -> list[dict[str, Any]]:
        params = dict(query=query, granularity=granularity, start_time=start.isoformat(), end_time=end.isoformat())
        rows: list[dict[str, Any]] = []
        seen_tokens: set[str] = set()
        while True:
            page = self.get("/2/tweets/counts/recent", MILLIUSD_PER_COUNT, **params)
            rows.extend(data_rows(page.get("data")))
            token = (page.get("meta") or {}).get("next_token")
            if not isinstance(token, str):
                return rows
            if token in seen_tokens or len(seen_tokens) >= 5:
                raise ValueError("Invalid X counts pagination")
            seen_tokens.add(token)
            params["next_token"] = token

    def _volume(self, query: str, hours: int, now: datetime) -> tuple[int, int, int]:
        # Leave one full minute for indexing and avoid counting an unfinished bucket.
        end = now.replace(second=0, microsecond=0) - timedelta(minutes=1)
        split = end - timedelta(minutes=BURST_MINUTES)
        start = split - timedelta(minutes=BURST_MINUTES)
        recent_rows = self._counts(query, start, end, "minute")
        recent = previous = 0
        for row in recent_rows:
            bucket = timestamp(row.get("start"))
            if bucket is not None and start <= bucket < end:
                if bucket >= split:
                    recent += count(row.get("tweet_count"))
                else:
                    previous += count(row.get("tweet_count"))
        lookback = max(end - timedelta(hours=hours), now - timedelta(days=7) + timedelta(minutes=1))
        total = sum(count(row.get("tweet_count")) for row in self._counts(query, lookback, end, "hour"))
        return total, recent, previous

    def _search(self, query: str, hours: int, now: datetime) -> list[XRadarSignal]:
        start = now - min(timedelta(hours=hours), timedelta(days=7) - timedelta(minutes=2))
        result = self.get("/2/tweets/search/recent", 10 * MILLIUSD_PER_POST, query=query,
                          start_time=start.isoformat(), max_results=10, **{"tweet.fields": POST_FIELDS})
        return [post for row in data_rows(result.get("data")) if (post := post_signal(row, utc_now()))]

    def _lookup(self, ids: list[str]) -> list[XRadarSignal]:
        if not ids:
            return []
        result = self.get("/2/tweets", len(ids) * MILLIUSD_PER_POST, ids=",".join(ids), **{"tweet.fields": POST_FIELDS})
        now = utc_now()
        return [post for row in data_rows(result.get("data")) if (post := post_signal(row, now))]

    def _rank_posts(self, new_posts: list[XRadarSignal], now: datetime, warnings: list[str]) -> list[XRadarSignal]:
        rows = self.store.list_x_radar_signals("post:", now - timedelta(hours=2), 80)
        baselines = {row["id"]: XRadarSignal.model_validate(row) for row in rows}
        eligible = [post for post in baselines.values() if now - post.observedAt >= timedelta(minutes=10)]
        eligible.sort(key=lambda post: (post.reactions or 0), reverse=True)
        fresh = self.call(self._lookup, "метрики постов", warnings, [post.id for post in eligible[:12]])
        current = {post.id: post for post in (fresh or [])}
        for post in new_posts:
            current.setdefault(post.id, post)
        save = []
        for post in current.values():
            earlier = baselines.get(post.id)
            if earlier and now - earlier.observedAt < timedelta(minutes=10):
                current[post.id] = earlier
                continue
            if earlier and earlier.source != "powerstream" and earlier.reactions is not None and post.reactions is not None:
                hours = (post.observedAt - earlier.observedAt).total_seconds() / 3600
                if hours > 0:
                    post.reactionsPerHour = round(max(0, post.reactions - earlier.reactions) / hours, 1)
            if post.reactions is not None:
                save.append((f"post:{post.id}", post.observedAt, post.model_dump(mode="json")))
        self.store.save_x_radar_signals(save)
        return sorted(current.values(), key=lambda post: (
            post.reactionsPerHour is not None, post.reactionsPerHour or 0, post.reactions or 0,
        ), reverse=True)[:12]

    def refresh(self) -> XRadarFeed:
        feed = self.read_feed()
        if not feed.enabled or not self.store.claim_x_radar_lease("refresh", REFRESH_COOLDOWN):
            return feed
        now = utc_now()
        warnings: list[str] = []
        if feed.budgetMilliUsd == 0:
            feed.warnings = ["Дневной бюджет запросов X установлен в 0."]
            return feed
        topics: list[XRadarSignal] = []
        discovery_ok = False
        headlines: dict[str, XRadarSignal] = {}
        for keyword in self.keywords[:3]:
            items = self.call(self._news, "новости", warnings, keyword, min(24, self.settings.trend_radar_window_hours))
            discovery_ok |= items is not None
            for item in items or []:
                if signal := news_signal(item, now):
                    headlines[signal.id] = signal
        if headlines:
            lead = next(iter(headlines.values()))
            detail = self.call(self._news_detail, "сюжет новости", warnings, lead.id)
            if detail and (story := news_signal(detail, now)):
                headlines[lead.id] = story.model_copy(update={
                    "publishedAt": story.publishedAt or lead.publishedAt,
                    "postIds": story.postIds or lead.postIds, "url": story.url if story.postIds else lead.url,
                })
        topics.extend(headlines.values())
        for woeid in self.woeids:
            trends = self.call(self._trends, "тренды региона", warnings, woeid)
            if trends is None:
                continue
            discovery_ok = True
            items, location = trends
            for item in items:
                if title := clean_text(item.get("trend_name"), 240):
                    topics.append(XRadarSignal(
                        id=f"{woeid}:{sha256(title.encode()).hexdigest()[:16]}", source="trends", title=title,
                        observedAt=now, url=x_search_url(title), woeid=woeid, location=location or str(woeid),
                        postsCount=count(item["tweet_count"]) if "tweet_count" in item else None,
                    ))
        topics.extend(XRadarSignal(id=f"watch:{topic_key(keyword)}", source="watch", title=keyword,
                                   observedAt=now, url=x_search_url(keyword)) for keyword in self.keywords)
        measured: dict[str, tuple[int, int, int]] = {}
        # Keep watchlist coverage while giving newly discovered topics a chance to rank.
        for source, limit in (("watch", 5), ("news", 2), ("trends", 2)):
            for signal in [item for item in topics if item.source == source][:limit]:
                query = self.query(signal.title, signal.keywords)
                if query and query not in measured:
                    volume = self.call(self._volume, "объём обсуждения", warnings, query,
                                       self.settings.trend_radar_window_hours, now)
                    if volume is not None:
                        measured[query] = volume
        for signal in topics:
            if volume := measured.get(self.query(signal.title, signal.keywords)):
                signal.postsCount, signal.recentPosts, signal.previousPosts = volume
        ranked = sorted(topics, key=lambda signal: (volume_delta(signal), signal.recentPosts or 0), reverse=True)
        new_posts: list[XRadarSignal] = []
        queried: set[str] = set()
        for signal in ranked:
            query = self.query(signal.title, signal.keywords)
            if not query or query in queried or not signal.recentPosts:
                continue
            queried.add(query)
            new_posts.extend(self.call(self._search, "поиск постов", warnings, query, 6, now) or [])
            if len(queried) == 2:
                break
        for event in feed.events:
            if event.source in {"stream", "powerstream"} and event.publishedAt and event.publishedAt >= now - timedelta(hours=2):
                new_posts.append(event)
        posts = self._rank_posts(new_posts, now, warnings)
        if discovery_ok or measured or posts:
            feed.updatedAt, feed.topics = now, ranked[:70]
            feed.posts = posts or feed.posts
        feed.warnings = warnings
        self.store.save_x_radar_signals([("feed:current", now, feed.model_dump(mode="json", exclude={"events"}))])
        self.store.prune_x_radar_signals(now - STATE_AGE)
        return self.read_feed()

    async def collect_report(
        self, candidates: list[dict[str, Any]], window_hours: int, focus: str,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._collect_report, candidates, window_hours, focus)

    def _collect_report(
        self, candidates: list[dict[str, Any]], window_hours: int, focus: str,
    ) -> list[dict[str, Any]]:
        feed = self.read_feed()
        now = utc_now()
        warnings: list[str] = []
        external = [clean_text(item.get("topic"), 240) for item in candidates[:3]]
        native: list[XRadarSignal] = []
        if focus:
            stories = self.call(self._news, "новости по теме", warnings, clean_text(focus, 240), window_hours)
            native = [signal for row in (stories or [])[:2] if (signal := news_signal(row, now))]
        else:
            if not feed.updatedAt or now - feed.updatedAt > timedelta(hours=2):
                feed = self.refresh()
            native = [
                row for row in [*feed.events, *feed.topics]
                if row.source in {"news", "trends", "activity_news", "activity_trend"}
                or (row.source == "watch" and bool(row.recentPosts))
            ][:3]
        native_by_title = {topic_key(signal.title): signal for signal in native}
        topics = ([clean_text(focus, 240)] if focus else []) + external + [signal.title for signal in native]
        output = []
        seen: set[str] = set()
        for topic in filter(None, topics):
            discovered = native_by_title.get(topic_key(topic))
            query = self.query(topic, discovered.keywords if discovered else None)
            if not query or query in seen:
                continue
            seen.add(query)
            volume = None
            if discovered and discovered.postsCount is not None and discovered.recentPosts is not None:
                volume = (discovered.postsCount, discovered.recentPosts, discovered.previousPosts or 0)
            if volume is None:
                volume = self.call(self._volume, "объём обсуждения", warnings, query, window_hours, now)
            posts = None
            if discovered and discovered.postIds:
                posts = self.call(self._lookup, "связанные посты", warnings, discovered.postIds[:3])
            if not posts and (volume is None or volume[0] > 0):
                posts = self.call(self._search, "поиск постов", warnings, query, window_hours, now)
            if volume is None and posts is None and discovered is None:
                continue
            items = [post for post in (posts or []) if post.publishedAt and
                     now - timedelta(hours=window_hours) <= post.publishedAt <= now]
            signal = {
                "topic": topic, "query": query, "postsCount": volume[0] if volume else len(items),
                "countMode": "total" if volume else "sample",
                "recentPosts": volume[1] if volume else None, "previousPosts": volume[2] if volume else None,
                "engagement": sum(post.reactions or 0 for post in items),
                "discovery": discovered.source if discovered else None,
                "discoverySummary": discovered.summary if discovered else "",
                "error": volume is None and posts is None,
                "sources": [
                    {"platform": "x", "title": f"X: {topic}", "url": post.url,
                     "publishedAt": post.publishedAt.isoformat(), "summary": post.title}
                    for post in items[:3] if post.publishedAt and post.url
                ],
            }
            output.append(signal)
        return output
