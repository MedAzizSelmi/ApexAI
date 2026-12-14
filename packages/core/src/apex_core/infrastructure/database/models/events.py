from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from apex_core.domain.f1.enums import MeetingFormat, SessionStatus, SessionType
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models.mixins import IdMixin, ProvenanceMixin, enum_type


class Meeting(IdMixin, ProvenanceMixin, Base):
    """A Grand Prix weekend (or a test)."""

    __tablename__ = "meetings"
    __table_args__ = (UniqueConstraint("season_id", "round"),)

    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    round: Mapped[int | None]
    slug: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    official_name: Mapped[str | None] = mapped_column(String(300))
    circuit_id: Mapped[int] = mapped_column(
        ForeignKey("circuits.id", ondelete="RESTRICT"), index=True
    )
    format: Mapped[MeetingFormat] = mapped_column(
        enum_type(MeetingFormat, "meeting_format"),
        server_default=MeetingFormat.CONVENTIONAL.value,
    )
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)

    season: Mapped["Season"] = relationship(back_populates="meetings")  # noqa: F821
    circuit: Mapped["Circuit"] = relationship()  # noqa: F821
    sessions: Mapped[list["F1Session"]] = relationship(back_populates="meeting")


class F1Session(IdMixin, ProvenanceMixin, Base):
    """A practice, qualifying, sprint or race session.

    Named F1Session to avoid confusion with SQLAlchemy's database Session.
    """

    __tablename__ = "sessions"
    __table_args__ = (UniqueConstraint("meeting_id", "type"),)

    meeting_id: Mapped[int] = mapped_column(ForeignKey("meetings.id", ondelete="CASCADE"))
    type: Mapped[SessionType] = mapped_column(enum_type(SessionType, "session_type"))
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[SessionStatus] = mapped_column(
        enum_type(SessionStatus, "session_status"),
        server_default=SessionStatus.SCHEDULED.value,
    )
    scheduled_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    meeting: Mapped[Meeting] = relationship(back_populates="sessions")
    entries: Mapped[list["SessionEntry"]] = relationship(back_populates="session")


class SessionEntry(IdMixin, ProvenanceMixin, Base):
    """Who drove which car, for which team, in one session (data-model.md, D3)."""

    __tablename__ = "session_entries"
    __table_args__ = (UniqueConstraint("session_id", "driver_id"),)

    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    driver_id: Mapped[int] = mapped_column(
        ForeignKey("drivers.id", ondelete="RESTRICT"), index=True
    )
    constructor_id: Mapped[int] = mapped_column(
        ForeignKey("constructors.id", ondelete="RESTRICT"), index=True
    )
    car_number: Mapped[int | None]
    team_display_name: Mapped[str | None] = mapped_column(String(200))
    team_colour: Mapped[str | None] = mapped_column(String(6))

    session: Mapped[F1Session] = relationship(back_populates="entries")
    driver: Mapped["Driver"] = relationship()  # noqa: F821
    constructor: Mapped["Constructor"] = relationship()  # noqa: F821
    result: Mapped["SessionResult | None"] = relationship(back_populates="entry")  # noqa: F821
    laps: Mapped[list["Lap"]] = relationship(back_populates="entry")  # noqa: F821
    stints: Mapped[list["Stint"]] = relationship(back_populates="entry")  # noqa: F821
    pit_stops: Mapped[list["PitStop"]] = relationship(back_populates="entry")  # noqa: F821
