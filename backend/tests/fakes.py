"""In-memory PostgreSQL-store substitute for unit tests."""

from __future__ import annotations

from collections import defaultdict
from typing import Any


class InMemoryStore:
    """Implements the small repository surface used by unit tests."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.conversation_session_counters: dict[str, int] = defaultdict(int)
        self.locked = False

    def ensure_schema(self) -> None:
        return None

    def bootstrap(self, _legacy_owner_x_user_id: str | None) -> None:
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

    def x_accounts(self, *, user_id: str) -> list[dict[str, Any]]:
        return [
            item
            for item in self.tables["x_accounts"].values()
            if item.get("userId") == user_id
        ]

    def x_account(self, account_id: str, *, user_id: str) -> dict[str, Any] | None:
        item = self.tables["x_accounts"].get(account_id)
        return item if item and item.get("userId") == user_id else None

    def auth_oauth_transaction_by_state_hash(self, state_hash: str) -> dict[str, Any] | None:
        return self._payload_lookup("oauth_transactions", "stateHash", state_hash)

    def auth_session_by_token_hash(self, token_hash: str) -> dict[str, Any] | None:
        return self._payload_lookup("auth_sessions", "tokenHash", token_hash)

    def auth_user_by_x_user_id(self, x_user_id: str) -> dict[str, Any] | None:
        return self._payload_lookup("users", "xUserId", x_user_id)

    def auth_x_account_by_x_user_id(self, x_user_id: str) -> dict[str, Any] | None:
        return self._payload_lookup("x_accounts", "xUserId", x_user_id)

    def upsert(self, table: str, payload: dict[str, Any], **_: Any) -> None:
        if table == "x_accounts":
            existing = self.tables[table].get(payload["id"])
            if existing and existing.get("userId") != payload.get("userId"):
                return
        self.tables[table][payload["id"]] = payload

    def get(
        self, table: str, record_id: str, *, user_id: str | None = None
    ) -> dict[str, Any] | None:
        item = self.tables[table].get(record_id)
        if table == "x_accounts":
            if not user_id or not user_id.strip():
                raise ValueError("A non-empty user_id is required for tenant-owned state")
            return item if item and item.get("userId") == user_id else None
        return item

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

    def next_conversation_session_number(self, user_id: str | None = None) -> int:
        counter_key = user_id or "__global__"
        if not self.conversation_session_counters[counter_key]:
            self.conversation_session_counters[counter_key] = max(
                (
                    item.get("sessionNumber", 0)
                    for item in self.tables["conversations"].values()
                    if user_id is None or item.get("userId") == user_id
                ),
                default=0,
            )
        self.conversation_session_counters[counter_key] += 1
        return self.conversation_session_counters[counter_key]

    def claim_publish_lock(self) -> bool:
        if self.locked:
            return False
        self.locked = True
        return True

    def release_publish_lock(self) -> None:
        self.locked = False

    def publish_locked(self) -> bool:
        return self.locked

    def _payload_lookup(self, table: str, key: str, value: str) -> dict[str, Any] | None:
        return next(
            (item for item in self.tables[table].values() if item.get(key) == value),
            None,
        )
