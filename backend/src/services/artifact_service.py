"""Safe artifact listing and lookup."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from src.api.schemas import Artifact, ArtifactType
from src.config import Settings
from src.database import PostgresStore


class ArtifactService:
    """Expose allowlisted runtime artifacts without arbitrary file access."""

    def __init__(self, settings: Settings, store: PostgresStore, user_id: str) -> None:
        self.settings = settings
        self.store = store
        self.user_id = user_id.strip() if user_id else ""
        if not self.user_id:
            raise ValueError("A non-empty user_id is required for tenant-owned state")
        self._roots: dict[ArtifactType, Path] = {
            "log": settings.logs_dir,
            "screenshot": settings.screenshots_dir,
            "trace": settings.traces_dir,
        }
        self._suffixes: dict[ArtifactType, frozenset[str]] = {
            "log": frozenset({".log"}),
            "screenshot": frozenset({".png", ".jpg", ".jpeg"}),
            "trace": frozenset({".zip"}),
        }

    def list_artifacts(self, artifact_type: ArtifactType | None = None, limit: int = 50) -> list[Artifact]:
        artifacts: list[Artifact] = []
        for record in self.store.list(
            "artifact_records",
            user_id=self.user_id,
            order_by="created_at DESC, id DESC",
        ):
            if artifact_type is not None and record.get("type") != artifact_type:
                continue
            artifact = self._artifact_from_record(record)
            if artifact is not None:
                artifacts.append(artifact)
            if len(artifacts) == limit:
                break
        return artifacts

    def register_artifact(
        self,
        path: str | Path,
        artifact_type: ArtifactType,
        *,
        created_at: datetime | None = None,
    ) -> Artifact:
        candidate = self._allowlisted_path(path, artifact_type)
        if candidate is None or not candidate.is_file():
            raise ValueError("Artifact path must be an existing allowlisted file")
        timestamp = created_at or datetime.fromtimestamp(candidate.stat().st_mtime, tz=timezone.utc)
        artifact = Artifact(
            id=self._make_id(artifact_type, candidate),
            type=artifact_type,
            name=candidate.name,
            sizeBytes=candidate.stat().st_size,
            createdAt=timestamp,
            downloadUrl=f"/api/v1/artifacts/{self._make_id(artifact_type, candidate)}/download",
        )
        record = {
            **artifact.model_dump(mode="json"),
            "userId": self.user_id,
            "path": str(candidate),
        }
        self.store.upsert(
            "artifact_records",
            record,
            user_id=self.user_id,
            artifact_type=artifact_type,
            path=str(candidate),
            created_at=timestamp,
        )
        return artifact

    def resolve_artifact_path(self, artifact_id: str) -> Path | None:
        record = self.store.get("artifact_records", artifact_id, user_id=self.user_id)
        if record is None or record.get("userId") != self.user_id:
            return None
        artifact_type = record.get("type")
        if artifact_type not in self._roots:
            return None
        candidate = self._allowlisted_path(record.get("path", ""), artifact_type)
        return candidate if candidate is not None and candidate.is_file() else None

    def _artifact_from_record(self, record: dict) -> Artifact | None:
        artifact_type = record.get("type")
        if artifact_type not in self._roots:
            return None
        candidate = self._allowlisted_path(record.get("path", ""), artifact_type)
        if candidate is None or not candidate.is_file():
            return None
        try:
            return Artifact.model_validate(record)
        except Exception:
            return None

    def _allowlisted_path(self, path: str | Path, artifact_type: ArtifactType) -> Path | None:
        root = self._roots[artifact_type].resolve()
        candidate = Path(path).resolve()
        if candidate.parent != root or candidate.suffix.lower() not in self._suffixes[artifact_type]:
            return None
        return candidate

    def _make_id(self, artifact_type: ArtifactType, path: Path) -> str:
        identity = f"{self.user_id}\0{artifact_type}\0{path}"
        return f"artifact-{uuid5(NAMESPACE_URL, identity).hex}"
