from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from apex_core.domain.f1.enums import Compound, MessageScope, NeutralisationType
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models.mixins import IdMixin, ProvenanceMixin, enum_type


class Lap(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "laps"
    __table_args__ = (
        UniqueConstraint("entry_id", "lap_number"),
        CheckConstraint("lap_number >= 1", name="lap_number_positive"),
        CheckConstraint("lap_time_ms IS NULL OR lap_time_ms > 0", name="lap_time_positive"),
    )

    entry_id: Mapped[int] = mapped_column(ForeignKey("session_entries.id", ondelete="CASCADE"))
    lap_number: Mapped[int] = mapped_column(SmallInteger)
    lap_time_ms: Mapped[int | None]
    sector_1_ms: Mapped[int | None]
    sector_2_ms: Mapped[int | None]
    sector_3_ms: Mapped[int | None]
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_pit_in_lap: Mapped[bool] = mapped_column(Boolean, server_default="false")
    is_pit_out_lap: Mapped[bool] = mapped_column(Boolean, server_default="false")
    is_deleted: Mapped[bool] = mapped_column(Boolean, server_default="false")
    speed_i1_kph: Mapped[int | None] = mapped_column(SmallInteger)
    speed_i2_kph: Mapped[int | None] = mapped_column(SmallInteger)
    speed_trap_kph: Mapped[int | None] = mapped_column(SmallInteger)

    entry: Mapped["SessionEntry"] = relationship(back_populates="laps")  # noqa: F821


class Stint(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "stints"
    __table_args__ = (
        UniqueConstraint("entry_id", "stint_number"),
        CheckConstraint("lap_end IS NULL OR lap_end >= lap_start", name="lap_range_valid"),
    )

    entry_id: Mapped[int] = mapped_column(ForeignKey("session_entries.id", ondelete="CASCADE"))
    stint_number: Mapped[int] = mapped_column(SmallInteger)
    compound: Mapped[Compound] = mapped_column(
        enum_type(Compound, "compound"), server_default=Compound.UNKNOWN.value
    )
    lap_start: Mapped[int] = mapped_column(SmallInteger)
    lap_end: Mapped[int | None] = mapped_column(SmallInteger)
    tyre_age_at_start: Mapped[int | None] = mapped_column(SmallInteger)

    entry: Mapped["SessionEntry"] = relationship(back_populates="stints")  # noqa: F821


class PitStop(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "pit_stops"
    __table_args__ = (UniqueConstraint("entry_id", "stop_number"),)

    entry_id: Mapped[int] = mapped_column(ForeignKey("session_entries.id", ondelete="CASCADE"))
    stop_number: Mapped[int] = mapped_column(SmallInteger)
    lap: Mapped[int] = mapped_column(SmallInteger)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pit_lane_duration_ms: Mapped[int | None]
    stationary_duration_ms: Mapped[int | None]

    entry: Mapped["SessionEntry"] = relationship(back_populates="pit_stops")  # noqa: F821


class RaceControlMessage(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "race_control_messages"
    # The same message at the same instant is the same event: makes re-ingestion idempotent.
    __table_args__ = (UniqueConstraint("session_id", "occurred_at", "message"),)

    session_id: Mapped[int] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lap: Mapped[int | None] = mapped_column(SmallInteger)
    category: Mapped[str | None] = mapped_column(String(50))
    flag: Mapped[str | None] = mapped_column(String(50))
    scope: Mapped[MessageScope | None] = mapped_column(enum_type(MessageScope, "message_scope"))
    sector: Mapped[int | None] = mapped_column(SmallInteger)
    entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("session_entries.id", ondelete="SET NULL")
    )
    message: Mapped[str] = mapped_column(Text)


class Neutralisation(IdMixin, ProvenanceMixin, Base):
    """Safety car / VSC / red-flag periods, *derived* by Apex from race control messages."""

    __tablename__ = "neutralisations"

    session_id: Mapped[int] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[NeutralisationType] = mapped_column(
        enum_type(NeutralisationType, "neutralisation_type")
    )
    start_lap: Mapped[int | None] = mapped_column(SmallInteger)
    end_lap: Mapped[int | None] = mapped_column(SmallInteger)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WeatherSample(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "weather_samples"
    __table_args__ = (UniqueConstraint("session_id", "sampled_at"),)

    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    air_temp_c: Mapped[float | None] = mapped_column(Float)
    track_temp_c: Mapped[float | None] = mapped_column(Float)
    humidity_pct: Mapped[float | None] = mapped_column(Float)
    pressure_mbar: Mapped[float | None] = mapped_column(Float)
    rainfall: Mapped[bool | None] = mapped_column(Boolean)
    wind_speed_ms: Mapped[float | None] = mapped_column(Float)
    wind_direction_deg: Mapped[int | None] = mapped_column(SmallInteger)
