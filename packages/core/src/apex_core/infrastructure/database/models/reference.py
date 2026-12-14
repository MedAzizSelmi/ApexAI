from datetime import date

from sqlalchemy import Boolean, Date, Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from apex_core.domain.f1.enums import LicenseClass
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models.mixins import (
    IdMixin,
    ProvenanceMixin,
    TimestampMixin,
    enum_type,
)


class Provider(IdMixin, TimestampMixin, Base):
    """A data source. Seeded by migration; see data-model.md, §2."""

    __tablename__ = "providers"

    slug: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    base_url: Mapped[str | None] = mapped_column(String(300))
    license_class: Mapped[LicenseClass] = mapped_column(enum_type(LicenseClass, "license_class"))
    license_url: Mapped[str | None] = mapped_column(String(300))
    commercial_use_allowed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    rate_limit_notes: Mapped[str | None] = mapped_column(Text)


class Season(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "seasons"

    year: Mapped[int] = mapped_column(unique=True)

    meetings: Mapped[list["Meeting"]] = relationship(back_populates="season")  # noqa: F821


class Circuit(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "circuits"

    slug: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    locality: Mapped[str | None] = mapped_column(String(200))
    country: Mapped[str | None] = mapped_column(String(100))
    country_code: Mapped[str | None] = mapped_column(String(3))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    timezone: Mapped[str | None] = mapped_column(String(64))


class Driver(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "drivers"

    slug: Mapped[str] = mapped_column(String(120), unique=True)
    code: Mapped[str | None] = mapped_column(String(3), index=True)
    given_name: Mapped[str] = mapped_column(String(100))
    family_name: Mapped[str] = mapped_column(String(100), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    nationality: Mapped[str | None] = mapped_column(String(100))
    country_code: Mapped[str | None] = mapped_column(String(3))
    permanent_number: Mapped[int | None]


class Constructor(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "constructors"

    slug: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    nationality: Mapped[str | None] = mapped_column(String(100))
    predecessor_id: Mapped[int | None] = mapped_column(
        ForeignKey("constructors.id", ondelete="SET NULL")
    )
