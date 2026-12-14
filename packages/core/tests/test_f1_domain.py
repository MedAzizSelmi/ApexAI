"""Unit tests for the canonical F1 contracts. No database needed."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from apex_core.domain.f1.enums import (
    Classification,
    Compound,
    LicenseClass,
    MeetingFormat,
    SessionType,
)
from apex_core.domain.f1.schemas import (
    DriverRecord,
    LapRecord,
    MeetingRecord,
    PitStopRecord,
    Provenance,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
    SourceRef,
    StintRecord,
)
from pydantic import ValidationError

NOW = datetime(2026, 5, 24, 13, 0, tzinfo=UTC)
PROV = Provenance(provider="openf1", license_class=LicenseClass.CC_BY_NC_SA_4_0, retrieved_at=NOW)
SESSION = SourceRef(provider="openf1", external_id="9839")
DRIVER = SourceRef(provider="openf1", external_id="1", scope="season:2026")


def lap(**overrides) -> LapRecord:
    data = {"provenance": PROV, "session": SESSION, "driver": DRIVER, "lap_number": 12}
    return LapRecord(**(data | overrides))


# --------------------------------------------------------------------------- time & units


def test_naive_datetimes_are_rejected():
    with pytest.raises(ValidationError):
        Provenance(
            provider="openf1",
            license_class=LicenseClass.CC_BY_NC_SA_4_0,
            retrieved_at=datetime(2026, 5, 24, 13, 0),  # no timezone
        )


def test_aware_datetimes_are_normalised_to_utc():
    monaco = timezone(timedelta(hours=2))
    record = lap(started_at=datetime(2026, 5, 24, 15, 30, tzinfo=monaco))
    assert record.started_at == datetime(2026, 5, 24, 13, 30, tzinfo=UTC)
    assert record.started_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("bad", [0, -1])
def test_lap_times_must_be_positive_milliseconds(bad):
    with pytest.raises(ValidationError):
        lap(lap_time_ms=bad)


def test_lap_numbers_start_at_one():
    with pytest.raises(ValidationError):
        lap(lap_number=0)


def test_sector_consistency_is_reported_not_rejected():
    good = lap(lap_time_ms=74_250, sector_1_ms=24_100, sector_2_ms=30_050, sector_3_ms=20_100)
    bad = lap(lap_time_ms=74_250, sector_1_ms=24_100, sector_2_ms=30_050, sector_3_ms=25_000)
    partial = lap(lap_time_ms=74_250, sector_1_ms=24_100)
    assert good.sectors_consistent() is True
    assert bad.sectors_consistent() is False
    assert partial.sectors_consistent() is None


# --------------------------------------------------------------------------- strictness


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        lap(tyre_temperature=95)  # not part of the contract


def test_records_are_immutable():
    record = lap(lap_time_ms=74_250)
    with pytest.raises(ValidationError):
        record.lap_time_ms = 70_000


def test_strings_are_stripped_and_codes_validated():
    driver = DriverRecord(
        provenance=PROV,
        source=SourceRef(provider="jolpica", external_id="max_verstappen"),
        given_name="  Max ",
        family_name="Verstappen",
        code="VER",
        country_code="NLD",
    )
    assert driver.given_name == "Max"
    assert driver.full_name == "Max Verstappen"
    with pytest.raises(ValidationError):
        DriverRecord(**driver.model_dump() | {"code": "ver"})


def test_team_colour_must_be_hex():
    base = {"provenance": PROV, "session": SESSION, "driver": DRIVER, "constructor": DRIVER}
    assert SessionEntryRecord(**base, team_colour="3671C6").team_colour == "3671C6"
    with pytest.raises(ValidationError):
        SessionEntryRecord(**base, team_colour="#3671C6")


# --------------------------------------------------------------------------- business rules


def test_championship_meetings_need_a_round_but_tests_do_not():
    base = {
        "provenance": PROV,
        "source": SourceRef(provider="openf1", external_id="1280"),
        "season": 2026,
        "name": "Monaco Grand Prix",
        "circuit": SourceRef(provider="openf1", external_id="22"),
    }
    with pytest.raises(ValidationError, match="round"):
        MeetingRecord(**base)
    assert MeetingRecord(**base, round=8).round == 8
    assert MeetingRecord(**base, format=MeetingFormat.TESTING).round is None


def test_session_cannot_end_before_it_starts():
    with pytest.raises(ValidationError):
        SessionRecord(
            provenance=PROV,
            source=SESSION,
            meeting=SourceRef(provider="openf1", external_id="1280"),
            type=SessionType.RACE,
            name="Race",
            start_at=NOW,
            end_at=NOW - timedelta(minutes=1),
        )


def test_stint_lap_range_and_length():
    stint = StintRecord(
        provenance=PROV,
        session=SESSION,
        driver=DRIVER,
        stint_number=1,
        compound=Compound.MEDIUM,
        lap_start=1,
        lap_end=24,
    )
    assert stint.length_laps == 24
    with pytest.raises(ValidationError, match="lap_end"):
        StintRecord(**stint.model_dump() | {"lap_start": 25})


def test_stationary_time_cannot_exceed_pit_lane_time():
    with pytest.raises(ValidationError):
        PitStopRecord(
            provenance=PROV,
            session=SESSION,
            driver=DRIVER,
            stop_number=1,
            lap=24,
            pit_lane_duration_ms=21_500,
            stationary_duration_ms=25_000,
        )


def test_classified_results_need_a_position():
    base = {"provenance": PROV, "session": SESSION, "driver": DRIVER}
    with pytest.raises(ValidationError, match="position"):
        SessionResultRecord(**base, classification=Classification.FINISHED)
    retired = SessionResultRecord(**base, classification=Classification.RETIRED)
    assert retired.position is None
    winner = SessionResultRecord(
        **base, classification=Classification.FINISHED, position=1, points=Decimal("25")
    )
    assert winner.points == Decimal("25.00")
