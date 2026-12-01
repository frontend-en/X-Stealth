"""PostgreSQL-backed queue service."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from src.api.schemas import CtaType, PostPillar, QueueItem, QueueItemRisk, QueueItemStatus, ValidationResult
from src.database import PUBLISH_LEASE, PostgresStore
from src.services.post_length import X_POST_LIMIT, weighted_post_length


CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
EDITABLE = frozenset({"draft", "queued", "blocked", "failed", "dry_run_completed", "dry_run_passed", "approved"})
TRANSITIONS = {
    "edit": EDITABLE,
    "dry-run": EDITABLE - {"approved"},
    "approve": {"dry_run_passed"},
    "skip": EDITABLE,
    "reject": EDITABLE,
    "publish": {"approved"},
    "finish publish": {"publishing"},
    "reconcile publish": {"publish_unknown"},
}


class QueueTransitionError(ValueError):
    pass


_UNSET = object()


def validate_post_text(text: str) -> ValidationResult:
    """Validate post text before a run."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    length = weighted_post_length(normalized)
    errors: list[str] = []
    warnings: list[str] = []

    if not normalized.strip():
        errors.append("Post text is empty.")
    if length > X_POST_LIMIT:
        errors.append(f"Post text exceeds the weighted limit of {X_POST_LIMIT} characters.")
    if CONTROL_CHARS_RE.search(normalized):
        errors.append("Post text contains unsupported control characters.")
    if "  " in normalized:
        warnings.append("Post text contains repeated spaces.")

    return ValidationResult(
        valid=not errors,
        textLength=length,
        errors=errors,
        warnings=warnings,
    )


def risk_for_validation(validation: ValidationResult) -> QueueItemRisk:
    """Map validation output to dashboard risk."""
    if validation.errors:
        return "high"
    if validation.warnings:
        return "medium"
    return "low"


class QueueService:
    """Manage queue items persisted in PostgreSQL."""

    def __init__(self, store: PostgresStore, user_id: str) -> None:
        self.store = store
        self.user_id = user_id.strip() if user_id else ""
        if not self.user_id:
            raise ValueError("A non-empty user_id is required for tenant-owned state")

    def list_items(self, limit: int = 50, offset: int = 0) -> tuple[list[QueueItem], int]:
        rows, total = self.store.queue_items(limit=limit, offset=offset, user_id=self.user_id)
        return [self._read_item(row) for row in rows], total

    def get_item(self, item_id: str) -> QueueItem | None:
        row = self.store.queue_item(item_id, user_id=self.user_id)
        return self._read_item(row) if row else None

    def _read_item(self, row: dict[str, Any]) -> QueueItem:
        item = QueueItem.model_validate(row)
        item.textLength = weighted_post_length(item.text)
        return self._recover_expired_publish(item)

    def _recover_expired_publish(self, item: QueueItem) -> QueueItem:
        updated = item.updatedAt or item.createdAt
        if item.status != "publishing" or updated > self._now() - PUBLISH_LEASE or self.store.publish_locked():
            return item
        try:
            return self._set_state(item.id, "publish_unknown", "finish publish", item=item)
        except QueueTransitionError:
            row = self.store.queue_item(item.id, user_id=self.user_id)
            return QueueItem.model_validate(row) if row else item

    def get_text(self, item_id: str) -> str | None:
        item = self.get_item(item_id)
        return item.text if item else None

    def create_item(
        self,
        text: str,
        *,
        source: str = "agent",
        scheduled_for=None,
        pillar: PostPillar | None = None,
        cta_type: CtaType | None = None,
        target_url: str | None = None,
        utm_campaign: str | None = None,
        utm_content: str | None = None,
        notes: str = "",
        x_account_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> QueueItem:
        """Create a queue item in PostgreSQL."""

        now = self._now()
        text = self._normalize_text(text)
        validation = validate_post_text(text)
        status = "draft" if validation.valid else "blocked"
        item = QueueItem(
            id=idempotency_key or self._make_item_id(),
            text=text,
            textLength=validation.textLength,
            status=status,
            risk=risk_for_validation(validation),
            source=source,
            pillar=pillar,
            ctaType=cta_type,
            targetUrl=target_url,
            utmCampaign=utm_campaign,
            utmContent=utm_content,
            notes=notes,
            createdAt=now,
            updatedAt=now,
            scheduledFor=scheduled_for,
            userId=self.user_id,
            xAccountId=x_account_id,
        )
        payload = item.model_dump(mode="json")
        if idempotency_key:
            return self._read_item(self.store.claim_studio_draft(payload))
        if not self.store.insert_queue_item(payload):
            raise RuntimeError("Queue item ID already exists.")
        return item

    def update_item(
        self,
        item_id: str,
        *,
        text: str | None = None,
        pillar: PostPillar | None | object = _UNSET,
        cta_type: CtaType | None | object = _UNSET,
        target_url: str | None | object = _UNSET,
        utm_campaign: str | None | object = _UNSET,
        utm_content: str | None | object = _UNSET,
        notes: str | None = None,
        scheduled_for: datetime | None | object = _UNSET,
        x_account_id: str | None | object = _UNSET,
    ) -> QueueItem | None:
        item = self.get_item(item_id)
        if item is None:
            return None

        self.require_transition(item, "edit")
        fields = {
            "text": self._normalize_text(text) if text is not None else _UNSET,
            "pillar": pillar,
            "ctaType": cta_type,
            "targetUrl": target_url,
            "utmCampaign": utm_campaign,
            "utmContent": utm_content,
            "notes": notes if notes is not None else _UNSET,
            "scheduledFor": scheduled_for,
            "xAccountId": x_account_id,
        }
        changes = {name: value for name, value in fields.items() if value is not _UNSET and value != getattr(item, name)}
        if not changes:
            return item
        validation = validate_post_text(changes.get("text", item.text))
        status: QueueItemStatus = "blocked" if not validation.valid else "queued"
        updated = item.model_copy(
            update={
                **changes,
                "textLength": validation.textLength,
                "status": status,
                "risk": risk_for_validation(validation),
                "updatedAt": self._now(),
                "approvedAt": None,
                "dryRunId": None,
                "qualityScore": None,
                "utmUrl": None,
            }
        )
        self._replace(item, updated)
        return updated

    def mark_dry_run_passed(self, item: QueueItem | str, *, run_id: str, quality_score: int, utm_url: str | None) -> QueueItem | None:
        return self._set_state(
            item if isinstance(item, str) else item.id,
            "dry_run_passed",
            "dry-run",
            item=None if isinstance(item, str) else item,
            dryRunId=run_id,
            qualityScore=quality_score,
            utmUrl=utm_url,
        )

    def approve_item(self, item_id: str) -> QueueItem | None:
        return self._set_state(item_id, "approved", "approve", approvedAt=self._now())

    def skip_item(self, item_id: str) -> QueueItem | None:
        return self._set_state(item_id, "skipped", "skip")

    def reject_item(self, item_id: str) -> QueueItem | None:
        return self._set_state(item_id, "rejected", "reject")

    def reserve_publish(self, item: QueueItem) -> QueueItem:
        return self._set_state(item.id, "publishing", "publish", item=item)

    def finish_publish(self, item: QueueItem, status: QueueItemStatus) -> QueueItem:
        updates = {"postedAt": self._now()} if status == "posted" else {}
        return self._set_state(item.id, status, "finish publish", item=item, **updates)

    def reconcile_publish(self, item_id: str, *, posted: bool) -> QueueItem | None:
        status = "posted" if posted else "approved"
        updates = {"postedAt": self._now()} if posted else {}
        return self._set_state(item_id, status, "reconcile publish", **updates)

    @staticmethod
    def require_transition(item: QueueItem, action: str) -> None:
        if item.status not in TRANSITIONS[action]:
            raise QueueTransitionError(f"Cannot {action} a queue item in status {item.status}.")

    def _set_state(
        self, item_id: str, status: QueueItemStatus, action: str, *, item: QueueItem | None = None, **updates: Any
    ) -> QueueItem | None:
        item = item or self.get_item(item_id)
        if item is None:
            return None
        self.require_transition(item, action)
        updated = item.model_copy(update={"status": status, "updatedAt": self._now(), **updates})
        self._replace(item, updated)
        return updated

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _make_item_id() -> str:
        return f"queue-{uuid4().hex}"

    def _replace(self, previous: QueueItem, updated: QueueItem) -> None:
        if not self.store.replace_queue_item(updated.model_dump(mode="json"), previous.model_dump(mode="json")):
            raise QueueTransitionError("Queue item changed during this action. Refresh and try again.")

    @staticmethod
    def _normalize_text(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n").strip()
