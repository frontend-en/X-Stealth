"""In-memory PostgreSQL-store substitute for unit tests."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


class InMemoryStore:
    """Implements the small repository surface used by unit tests."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.locked = False

    def ensure_schema(self) -> None:
        return None

    def upsert_queue_item(self, payload: dict[str, Any]) -> None:
        self.tables["queue_items"][payload["id"]] = payload

    def queue_items(self, limit: int, offset: int = 0, user_id: str | None = None) -> tuple[list[dict[str, Any]], int]:
        items = sorted(
            self.tables["queue_items"].values(),
            key=lambda item: (item.get("createdAt") or "", item["id"]),
            reverse=True,
        )
        if user_id:
            items = [item for item in items if item.get("userId") == user_id]
        return items[offset : offset + limit], len(items)

    def queue_item(self, item_id: str, user_id: str | None = None) -> dict[str, Any] | None:
        item = self.tables["queue_items"].get(item_id)
        return item if item and (not user_id or item.get("userId") == user_id) else None

    def upsert_run(self, payload: dict[str, Any]) -> None:
        self.tables["runs"][payload["id"]] = payload

    def runs(self, limit: int | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        items = self.list("runs", order_by="started_at DESC, id DESC")
        if user_id:
            items = [item for item in items if item.get("userId") == user_id]
        return items if limit is None else items[:limit]

    def upsert(self, table: str, payload: dict[str, Any], **_: Any) -> None:
        self.tables[table][payload["id"]] = payload

    def get(self, table: str, record_id: str) -> dict[str, Any] | None:
        return self.tables[table].get(record_id)

    def list(
        self,
        table: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        order_by: str = "id",
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        field = {
            "updated_at": "updatedAt",
            "created_at": "createdAt",
            "event_time": "time",
            "started_at": "startedAt",
        }.get(order_by.split()[0], "id")
        reverse = "DESC" in order_by
        items = sorted(self.tables[table].values(), key=lambda item: (item.get(field) or "", item["id"]), reverse=reverse)
        if user_id:
            items = [item for item in items if item.get("userId") == user_id]
        return items[offset:] if limit is None else items[offset : offset + limit]

    def count(self, table: str, *, user_id: str | None = None, **_: Any) -> int:
        items = self.tables[table].values()
        return sum(1 for item in items if not user_id or item.get("userId") == user_id)

    def next_conversation_session_number(self) -> int:
        return max((item.get("sessionNumber", 0) for item in self.tables["conversations"].values()), default=0) + 1

    def claim_publish_lock(self) -> bool:
        if self.locked:
            return False
        self.locked = True
        return True

    def release_publish_lock(self) -> None:
        self.locked = False

    def publish_locked(self) -> bool:
        return self.locked
