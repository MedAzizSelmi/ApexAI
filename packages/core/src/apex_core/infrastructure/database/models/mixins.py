"""Shared column sets. Provenance is on every canonical table (data-model.md, §5)."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Identity, SmallInteger, func
from sqlalchemy.orm import Mapped, mapped_column

from apex_core.domain.f1.enums import LicenseClass, QualityStatus


def enum_type(enum_cls: type[StrEnum], name: str) -> Enum:
    """Store a StrEnum as VARCHAR + CHECK constraint (not a native PG enum).

    Native enums need ALTER TYPE for every new value and aren't detected by Alembic
    autogenerate; a CHECK constraint keeps the database strict and migrations simple.
    """
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=32,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
    )


class IdMixin:
    id: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), primary_key=True, sort_order=-100
    )


class TimestampMixin:
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), sort_order=101
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), sort_order=102
    )


class ProvenanceMixin(TimestampMixin):
    source_provider_id: Mapped[int] = mapped_column(
        ForeignKey("providers.id", ondelete="RESTRICT"), index=True, sort_order=95
    )
    source_record_id: Mapped[int | None] = mapped_column(
        ForeignKey("source_records.id", ondelete="SET NULL"), sort_order=96
    )
    license_class: Mapped[LicenseClass] = mapped_column(
        enum_type(LicenseClass, "license_class"), sort_order=97
    )
    quality_status: Mapped[QualityStatus] = mapped_column(
        enum_type(QualityStatus, "quality_status"),
        server_default=QualityStatus.CONFIRMED.value,
        sort_order=98,
    )
    schema_version: Mapped[int] = mapped_column(SmallInteger, server_default="1", sort_order=99)
