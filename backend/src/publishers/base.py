"""Publisher protocol shared by run execution adapters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from src.api.schemas import ArtifactType


class PublishOutcomeUnknown(RuntimeError):
    """A request may have reached the platform without a confirmed outcome."""


@dataclass(frozen=True)
class PublishArtifact:
    """Ownerless publisher output that must be registered by the owning run."""

    path: Path
    type: ArtifactType
    created_at: datetime | None = None


@dataclass(frozen=True)
class PublishResult:
    """Result returned by publisher adapters."""

    success: bool
    message: str | None = None
    artifacts: tuple[PublishArtifact, ...] = ()


class Publisher(Protocol):
    """Executor that can attempt one publish operation."""

    async def publish_once(self, text: str, *, user_id: str | None = None, x_account_id: str | None = None) -> PublishResult:
        """Publish or simulate publishing one post."""
