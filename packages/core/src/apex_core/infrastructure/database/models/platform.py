"""Platform tables: identity mapping, raw source records, conflicts and coverage."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from apex_core.domain.f1.enums import (
    ConflictStatus,
    CoverageStatus,
    Dataset,
    EntityType,
    RunStatus,
)
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models.mixins import IdMixin, TimestampMixin, enum_type


class ExternalId(IdMixin, Base):
    """Maps a provider's identifier to an internal entity (data-model.md, D2 and §6)."""

    __tablename__ = "external_ids"
    __table_args__ = (
        UniqueConstraint("provider_id", "entity_type", "external_id", "scope"),
        Index("ix_external_ids_entity", "entity_type", "entity_id"),
    )

    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id", ondelete="RESTRICT"))
    entity_type: Mapped[EntityType] = mapped_column(enum_type(EntityType, "entity_type"))
    external_id: Mapped[str] = mapped_column(String(200))
    # Empty string = global; e.g. "season:2026" for OpenF1 car numbers, which get reused.
    scope: Mapped[str] = mapped_column(String(100), server_default="")
    entity_id: Mapped[int] = mapped_column(BigInteger)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SourceRecord(IdMixin, Base):
    """One raw provider response, so every canonical value is traceable (data-model.md, D8)."""

    __tablename__ = "source_records"
    __table_args__ = (UniqueConstraint("provider_id", "request_fingerprint", "content_hash"),)

    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id", ondelete="RESTRICT"))
    endpoint: Mapped[str] = mapped_column(String(200))
    request_params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    request_fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    # Nullable: some provider terms don't allow keeping raw responses.
    payload: Mapped[Any | None] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    schema_version: Mapped[str | None] = mapped_column(String(32))


class DataConflict(IdMixin, Base):
    """Two providers disagree about a value. Never resolved silently (data-model.md, D6)."""

    __tablename__ = "data_conflicts"
    __table_args__ = (Index("ix_data_conflicts_entity", "entity_type", "entity_id"),)

    entity_type: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[int] = mapped_column(BigInteger)
    field: Mapped[str] = mapped_column(String(100))
    values: Mapped[dict[str, Any]] = mapped_column(JSONB)  # provider slug -> value
    status: Mapped[ConflictStatus] = mapped_column(
        enum_type(ConflictStatus, "conflict_status"), server_default=ConflictStatus.OPEN.value
    )
    resolution: Mapped[str | None] = mapped_column(Text)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SessionDataCoverage(IdMixin, TimestampMixin, Base):
    """Which datasets exist for a session, so agents can say what's missing (D7)."""

    __tablename__ = "session_data_coverage"
    __table_args__ = (UniqueConstraint("session_id", "dataset"),)

    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    dataset: Mapped[Dataset] = mapped_column(enum_type(Dataset, "dataset"))
    status: Mapped[CoverageStatus] = mapped_column(enum_type(CoverageStatus, "coverage_status"))
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("providers.id", ondelete="SET NULL"))
    record_count: Mapped[int] = mapped_column(server_default="0")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IngestionRun(IdMixin, Base):
    """One execution of an ingestion job: what ran, how it ended, what it changed."""

    __tablename__ = "ingestion_runs"

    provider_id: Mapped[int] = mapped_column(
        ForeignKey("providers.id", ondelete="RESTRICT"), index=True
    )
    job: Mapped[str] = mapped_column(String(100))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    status: Mapped[RunStatus] = mapped_column(
        enum_type(RunStatus, "run_status"), server_default=RunStatus.RUNNING.value
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    warnings: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    error: Mapped[str | None] = mapped_column(Text)
