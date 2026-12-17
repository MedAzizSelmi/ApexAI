from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from apex_core.domain.f1.enums import Classification
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models.mixins import IdMixin, ProvenanceMixin, enum_type


class SessionResult(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "session_results"
    __table_args__ = (
        CheckConstraint("position IS NULL OR position >= 1", name="position_positive"),
        CheckConstraint("points IS NULL OR points >= 0", name="points_non_negative"),
    )

    entry_id: Mapped[int] = mapped_column(
        ForeignKey("session_entries.id", ondelete="CASCADE"), unique=True
    )
    position: Mapped[int | None]
    position_text: Mapped[str | None] = mapped_column(String(8))
    classification: Mapped[Classification] = mapped_column(
        enum_type(Classification, "classification")
    )
    status_detail: Mapped[str | None] = mapped_column(String(100))
    grid_position: Mapped[int | None]
    laps_completed: Mapped[int | None]
    total_time_ms: Mapped[int | None]
    gap_to_leader_ms: Mapped[int | None]
    points: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    q1_ms: Mapped[int | None]
    q2_ms: Mapped[int | None]
    q3_ms: Mapped[int | None]

    entry: Mapped["SessionEntry"] = relationship(back_populates="result")  # noqa: F821


class DriverStanding(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "driver_standings"
    __table_args__ = (UniqueConstraint("after_meeting_id", "driver_id"),)

    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"), index=True)
    after_meeting_id: Mapped[int] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"))
    driver_id: Mapped[int] = mapped_column(
        ForeignKey("drivers.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int | None]
    points: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    wins: Mapped[int] = mapped_column(server_default="0")


class ConstructorStanding(IdMixin, ProvenanceMixin, Base):
    __tablename__ = "constructor_standings"
    __table_args__ = (UniqueConstraint("after_meeting_id", "constructor_id"),)

    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"), index=True)
    after_meeting_id: Mapped[int] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"))
    constructor_id: Mapped[int] = mapped_column(
        ForeignKey("constructors.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int | None]
    points: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    wins: Mapped[int] = mapped_column(server_default="0")
