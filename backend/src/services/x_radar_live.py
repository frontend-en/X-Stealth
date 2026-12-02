"""Long-lived Filtered Stream and signed X Activity webhook ingestion."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
import psycopg

from src.api.schemas import XRadarSignal
from src.services.x_radar import (
    FEED_AGE, MILLIUSD_PER_POST, POST_FIELDS, STATE_AGE, XRadar, RadarBudgetExhausted, clean_text,
    count, data_rows, news_signal, post_signal, timestamp, utc_now, volume_delta, x_id, x_search_url,
)

STREAM_LOCK = 912879105
RULE_PREFIX = "trend-radar:"
MAX_WEBHOOK_BYTES = 262_144


def sign_webhook(secret: str, message: bytes) -> str:
    return "sha256=" + base64.b64encode(hmac.digest(secret.encode(), message, "sha256")).decode("ascii")


def webhook_signature_valid(secret: str, message: bytes, given: str) -> bool:
    return bool(re.fullmatch(r"sha256=[A-Za-z0-9+/]{43}=", given)) and hmac.compare_digest(
        sign_webhook(secret, message), given,
    )


def crc_response(secret: str, token: str, nonce: str, signature: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{48}", token) or not 1 <= len(nonce) <= 256:
        return None
    message = f"crc_token={token}&nonce={nonce}".encode()
    return sign_webhook(secret, token.encode()) if webhook_signature_valid(secret, message, signature) else None


def store_activity(radar: XRadar, body: dict[str, Any]) -> None:
    data = body.get("data")
    events = [data] if isinstance(data, dict) else data_rows(data)
    if isinstance(body.get("payload"), dict):
        events = [body]
    now = utc_now()
    records: list[tuple[str, datetime, dict[str, Any]]] = []
    for event in events:
        event_type = event.get("event_type")
        event_id = x_id(event.get("event_uuid"))
        payload = event.get("payload")
        happened = timestamp(event.get("created_at"))
        if not event_id or not isinstance(payload, dict) or not happened or not now - FEED_AGE <= happened <= now + timedelta(minutes=5):
            continue
        signal = None
        if event_type == "news.new":
            signal = news_signal(payload, happened, "activity_news")
        elif event_type == "trends.new":
            title = clean_text(payload.get("trend_name"), 240)
            if title:
                location = payload.get("location") if isinstance(payload.get("location"), dict) else {}
                signal = XRadarSignal(
                    id=event_id, source="activity_trend", title=title, observedAt=happened,
                    postsCount=count(payload["tweet_count"]) if "tweet_count" in payload else None,
                    location=clean_text(location.get("name"), 80) or None,
                    woeid=count(location.get("woeid")) or None, url=x_search_url(title),
                )
        if signal is not None:
            signal.id = event_id
            records.append((f"event:activity:{event_id}", happened, signal.model_dump(mode="json")))
    radar.store.save_x_radar_signals(records, immutable=True)
    if records and radar.store.claim_x_radar_lease("prune", timedelta(days=1)):
        radar.store.prune_x_radar_signals(now - STATE_AGE)


def stream_posts(message: Any, powerstream: bool, now: datetime) -> list[XRadarSignal]:
    if not powerstream:
        if not isinstance(message, dict) or not isinstance(message.get("data"), dict):
            return []
        rules = data_rows(message.get("matching_rules"))
        if not any(str(rule.get("tag", "")).startswith(RULE_PREFIX) for rule in rules):
            return []
        post = post_signal(message["data"], now, "stream")
        return [post] if post else []

    rows = [message] if isinstance(message, dict) else data_rows(message)
    posts = []
    for row in rows:
        if not x_id(row.get("id_str")):
            continue
        try:
            created = parsedate_to_datetime(row.get("created_at") or "").isoformat()
        except (ValueError, TypeError):
            created = None
        metrics = {target: row[source] for target, source in (
            ("like_count", "favorite_count"), ("repost_count", "retweet_count"),
            ("quote_count", "quote_count"), ("reply_count", "reply_count"),
        ) if source in row}
        post = post_signal(
            {"id": row["id_str"], "text": row.get("text"), "created_at": created, "public_metrics": metrics},
            now, "powerstream",
        )
        if post:
            posts.append(post)
    return posts


async def poll_x_radar(radar: XRadar) -> None:
    while True:
        interval = radar.settings.x_radar_poll_minutes
        try:
            feed = await asyncio.to_thread(radar.refresh)
            burst = any((signal.recentPosts or 0) >= 10 and volume_delta(signal) >= 1 for signal in feed.topics)
            if burst and feed.reservedMilliUsd < feed.budgetMilliUsd:
                interval = max(5, interval // 2)
        except Exception as exc:
            radar.log.error("X Radar polling failed", error_type=type(exc).__name__)
        await asyncio.sleep(interval * 60)


async def ensure_stream_rules(client: httpx.AsyncClient, radar: XRadar, url: str, powerstream: bool) -> None:
    response = await client.get(url)
    response.raise_for_status()
    payload = response.json().get("data")
    rules = data_rows(payload.get("rules") if isinstance(payload, dict) else payload)
    if rules:
        if any(not str(rule.get("tag", "")).startswith(RULE_PREFIX) for rule in rules):
            raise ValueError("The X Radar app needs dedicated stream rules tagged trend-radar:")
        return
    configured = [
        {"value": query, "tag": f"{RULE_PREFIX}{index}"}
        for index, keyword in enumerate(radar.keywords, 1)
        if (query := radar.query(keyword))
    ]
    if not configured:
        raise ValueError("X Radar streaming needs at least one configured keyword")
    response = await client.post(url, json={"rules" if powerstream else "add": configured})
    response.raise_for_status()
    if response.json().get("errors"):
        raise ValueError("X could not add all configured stream rules")


async def _stream_attempt(radar: XRadar) -> None:
    conn = await asyncio.to_thread(psycopg.connect, radar.store.database_url, autocommit=True, connect_timeout=10)
    try:
        def claim():
            return conn.execute("SELECT pg_try_advisory_lock(%s)", (STREAM_LOCK,)).fetchone()

        row = await asyncio.to_thread(claim)
        if not row or not row[0]:
            return
        used = await asyncio.to_thread(radar.store.x_radar_reserved_budget, utc_now().date())
        if used + MILLIUSD_PER_POST > radar.budget:
            raise RadarBudgetExhausted
        if await asyncio.to_thread(radar.store.claim_x_radar_lease, "prune", timedelta(days=1)):
            await asyncio.to_thread(radar.store.prune_x_radar_signals, utc_now() - STATE_AGE)
        powerstream = radar.settings.x_radar_stream_mode == "powerstream"
        stream_path = "/2/powerstream" if powerstream else "/2/tweets/search/stream"
        async with httpx.AsyncClient(headers=radar.headers, timeout=httpx.Timeout(15, read=35)) as client:
            await ensure_stream_rules(client, radar, f"{radar.base_url}{stream_path}/rules", powerstream)
            async with client.stream(
                "GET", f"{radar.base_url}{stream_path}", params={} if powerstream else {"tweet.fields": POST_FIELDS},
            ) as response:
                response.raise_for_status()
                radar.log.info("X Radar stream connected", mode=radar.settings.x_radar_stream_mode)
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    now = utc_now()
                    for post in stream_posts(json.loads(line), powerstream, now):
                        await asyncio.to_thread(radar.reserve, MILLIUSD_PER_POST)
                        await asyncio.to_thread(radar.store.save_x_radar_signals, [
                            (f"event:post:{post.id}", now, post.model_dump(mode="json")),
                        ], immutable=True)
                        if await asyncio.to_thread(radar.store.x_radar_reserved_budget, now.date()) + MILLIUSD_PER_POST > radar.budget:
                            raise RadarBudgetExhausted
    finally:
        await asyncio.to_thread(conn.close)


async def stream_x_radar(radar: XRadar) -> None:
    delay = 5
    while True:
        started = utc_now()
        try:
            await _stream_attempt(radar)
        except RadarBudgetExhausted:
            await asyncio.sleep(60)
            continue
        except Exception as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            radar.log.warning("X Radar stream disconnected", status=status, error_type=type(exc).__name__)
            if status == 429:
                delay = max(delay, 60)
        if utc_now() - started > timedelta(minutes=1):
            delay = 5
        await asyncio.sleep(delay)
        delay = min(delay * 2, 300)
