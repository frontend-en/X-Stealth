"""In-memory PostgreSQL-store substitute for unit tests."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from threading import Lock
from typing import Any


TENANT_TABLES = frozenset(
    {
        "queue_items",
        "runs",
        "agent_events",
        "funnel_events",
        "conversations",
        "chat_messages",
        "pipeline_runs",
        "pipeline_agent_configs",
        "products",
        "trend_reports",
        "artifact_records",
        "x_accounts",
    }
)


class InMemoryStore:
    """Implements the small repository surface used by unit tests."""

    def __init__(self) -> None:
        self.tables: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.conversation_session_counters: dict[str, int] = defaultdict(int)
        self.locked = False
        self.publish_owner: str | None = None
        self.write_lock = Lock()
        self.studio_draft_keys: dict[tuple[str, str], str] = {}

    def ensure_schema(self) -> None:
        return None

    def bootstrap(self) -> None:
        return None

    def upsert_queue_item(self, payload: dict[str, Any]) -> None:
        self._require_user_id(payload.get("userId"))
        existing = self.tables["queue_items"].get(payload["id"])
        if existing and existing.get("userId") != payload.get("userId"):
            raise RuntimeError("Tenant owner conflict prevented queue item write")
        self.tables["queue_items"][payload["id"]] = payload

    def insert_queue_item(self, payload: dict[str, Any]) -> bool:
        self._require_user_id(payload.get("userId"))
        with self.write_lock:
            if payload["id"] in self.tables["queue_items"]:
                return False
            self.tables["queue_items"][payload["id"]] = payload
            return True

    def replace_queue_item(self, payload: dict[str, Any], previous: dict[str, Any]) -> bool:
        with self.write_lock:
            current = self.queue_item(payload["id"], user_id=payload["userId"])
            if current is None or any(current.get(field) != previous.get(field) for field in ("status", "updatedAt")):
                return False
            self.tables["queue_items"][payload["id"]] = payload
            return True

    def claim_studio_draft(self, payload: dict[str, Any]) -> dict[str, Any]:
        owner = self._require_user_id(payload.get("userId"))
        key = owner, payload["id"]
        with self.write_lock:
            items = self.tables["queue_items"]
            known_id = self.studio_draft_keys.get(key)
            if known_id:
                return items[known_id]
            legacy = next((item for item in items.values() if item.get("userId") == owner
                           and payload["source"].startswith("ai_studio:")
                           and item.get("source") == payload["source"] and item.get("text") == payload["text"]
                           and item["id"] not in self.studio_draft_keys.values()), None)
            if legacy is not None:
                self.studio_draft_keys[key] = legacy["id"]
                return legacy
            items[payload["id"]] = payload
            self.studio_draft_keys[key] = payload["id"]
            return payload

    def queue_items(self, limit: int, offset: int = 0, user_id: str | None = None) -> tuple[list[dict[str, Any]], int]:
        owner = self._require_user_id(user_id)
        items = sorted(
            self.tables["queue_items"].values(),
            key=lambda item: (item.get("createdAt") or "", item["id"]),
            reverse=True,
        )
        items = [item for item in items if item.get("userId") == owner]
        return items[offset : offset + limit], len(items)

    def queue_item(self, item_id: str, user_id: str | None = None) -> dict[str, Any] | None:
        owner = self._require_user_id(user_id)
        item = self.tables["queue_items"].get(item_id)
        return item if item and item.get("userId") == owner else None

    def scheduler_due_queue_items(
        self, *, now: datetime, limit: int
    ) -> list[dict[str, Any]]:
        def timestamp(value: Any) -> datetime:
            if isinstance(value, datetime):
                return value
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))

        due = [
            item
            for item in self.tables["queue_items"].values()
            if item.get("status") == "approved"
            and item.get("scheduledFor") is not None
            and timestamp(item["scheduledFor"]) <= now
        ]
        return sorted(
            due,
            key=lambda item: (timestamp(item["scheduledFor"]), item["id"]),
        )[:limit]

    def trend_radar_tenant_user_ids(self) -> list[str]:
        return sorted(
            str(item["id"])
            for item in self.tables["users"].values()
            if str(item.get("id") or "").strip()
        )

    def insert_trend_report(self, payload: dict[str, Any]) -> bool:
        with self.write_lock:
            if payload["id"] in self.tables["trend_reports"]:
                return False
            self.upsert("trend_reports", payload)
            return True

    def finish_trend_report(self, payload: dict[str, Any]) -> bool:
        with self.write_lock:
            report = self.get("trend_reports", payload["id"], user_id=payload["userId"])
            if not report or report["status"] != "running":
                return False
            self.upsert("trend_reports", payload)
            return True

    def latest_trend_result(self, *, user_id: str, report_date: str | None = None) -> dict[str, Any] | None:
        rows = self.list("trend_reports", user_id=user_id, order_by="created_at DESC, id DESC")
        completed = next((row for row in rows if row["status"] == "completed"
                          and (report_date is None or row["reportDate"] == report_date)), None)
        if completed or report_date is not None:
            return completed
        return next((row for row in rows if row["status"] == "insufficient_data"), None)

    def upsert_run(self, payload: dict[str, Any]) -> None:
        self._require_user_id(payload.get("userId"))
        existing = self.tables["runs"].get(payload["id"])
        if existing and existing.get("userId") != payload.get("userId"):
            raise RuntimeError("Tenant owner conflict prevented run write")
        self.tables["runs"][payload["id"]] = payload

    def runs(self, limit: int | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
        items = self.list("runs", user_id=user_id, order_by="started_at DESC, id DESC")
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
        if table in TENANT_TABLES:
            self._require_user_id(payload.get("userId"))
        if table in TENANT_TABLES:
            existing = self.tables[table].get(payload["id"])
            if existing and existing.get("userId") != payload.get("userId"):
                raise RuntimeError("Tenant owner conflict prevented generic write")
        self.tables[table][payload["id"]] = payload

    def get(
        self, table: str, record_id: str, *, user_id: str | None = None
    ) -> dict[str, Any] | None:
        item = self.tables[table].get(record_id)
        if table in TENANT_TABLES:
            owner = self._require_user_id(user_id)
            return item if item and item.get("userId") == owner else None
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
        owner = self._require_user_id(user_id) if table in TENANT_TABLES else None
        field = {
            "updated_at": "updatedAt",
            "created_at": "createdAt",
            "event_time": "time",
            "started_at": "startedAt",
        }.get(order_by.split()[0], "id")
        reverse = "DESC" in order_by
        items = sorted(self.tables[table].values(), key=lambda item: (item.get(field) or "", item["id"]), reverse=reverse)
        if owner:
            items = [item for item in items if item.get("userId") == owner]
        return items[offset:] if limit is None else items[offset : offset + limit]

    def count(self, table: str, *, user_id: str | None = None, **_: Any) -> int:
        owner = self._require_user_id(user_id) if table in TENANT_TABLES else None
        items = self.tables[table].values()
        return sum(1 for item in items if not owner or item.get("userId") == owner)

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

    def claim_publish_lock(self, owner: str) -> bool:
        with self.write_lock:
            if self.locked:
                return False
            self.locked = True
            self.publish_owner = owner
            return True

    def release_publish_lock(self, owner: str) -> None:
        with self.write_lock:
            if self.publish_owner == owner:
                self.locked = False
                self.publish_owner = None

    def renew_publish_lock(self, owner: str) -> bool:
        return self.locked and self.publish_owner == owner

    def publish_locked(self) -> bool:
        return self.locked

    def _payload_lookup(self, table: str, key: str, value: str) -> dict[str, Any] | None:
        return next(
            (item for item in self.tables[table].values() if item.get(key) == value),
            None,
        )

    @staticmethod
    def _require_user_id(user_id: str | None) -> str:
        owner = user_id.strip() if user_id else ""
        if not owner:
            raise ValueError("A non-empty user_id is required for tenant-owned state")
        return owner
