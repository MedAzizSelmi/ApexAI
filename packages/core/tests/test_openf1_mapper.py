"""OpenF1 -> canonical mapping rules (synthetic fixtures in the documented format)."""

import httpx
from apex_core.domain.f1.enums import (
    Compound,
    Dataset,
    MeetingFormat,
    MessageScope,
    SessionStatus,
    SessionType,
)
from apex_core.domain.f1.schemas import (
    DriverRecord,
    LapRecord,
    MeetingRecord,
    PitStopRecord,
    RaceControlRecord,
    SessionEntryRecord,
    SessionRecord,
    StintRecord,
    WeatherRecord,
)
from apex_core.infrastructure.providers.openf1.mapper import (
    map_calendar,
    map_session_data,
    to_ms,
)
from apex_core.infrastructure.providers.openf1.schemas import OSession
from jolpica_helpers import AFTER_2023
from openf1_helpers import AUSTRIA_RACE, FakeOpenF1, fake_openf1_batch, load, raw


def of_type(records, record_type):
    return [r for r in records if type(r) is record_type]


def calendar():
    return map_calendar(
        raw("meetings", load("meetings_2023.json")),
        raw("sessions", load("sessions_2023.json")),
        now=AFTER_2023,
    )


def austria():
    session = OSession.model_validate(
        next(s for s in load("sessions_2023.json") if s["session_key"] == AUSTRIA_RACE)
    )
    names = ("drivers", "laps", "stints", "pit", "race_control", "weather")
    payloads = {n: raw(n, load(f"{n}_{AUSTRIA_RACE}.json")) for n in names}
    return map_session_data(session, payloads)


# --------------------------------------------------------------------------- units


def test_seconds_become_integer_milliseconds():
    assert to_ms(69.635) == 69_635
    assert to_ms(0.1) == 100
    assert to_ms(None) is None
    assert to_ms(0) is None


# --------------------------------------------------------------------------- calendar


def test_rounds_skip_testing_and_cancelled_meetings():
    mapped = calendar()
    meetings = {m.name: m for m in of_type(mapped.records, MeetingRecord)}
    assert len(meetings) == 22
    assert "Pre-Season Testing" not in meetings
    assert "Emilia Romagna Grand Prix" not in meetings
    # Imola 2023 was cancelled: Monaco is round 6, not 7, exactly as in Jolpica.
    assert meetings["Monaco Grand Prix"].round == 6
    assert meetings["Austrian Grand Prix"].round == 9
    assert meetings["Austrian Grand Prix"].format is MeetingFormat.SPRINT
    assert sum("cancelled" in w for w in mapped.warnings) == 1
    assert sum("testing" in w for w in mapped.warnings) == 1


def test_sessions_are_typed_and_completed():
    mapped = calendar()
    austria_sessions = [
        s for s in of_type(mapped.records, SessionRecord) if s.meeting.external_id == "1215"
    ]
    assert {s.type for s in austria_sessions} == {
        SessionType.PRACTICE_1,
        SessionType.SPRINT_QUALIFYING,
        SessionType.QUALIFYING,
        SessionType.SPRINT,
        SessionType.RACE,
    }
    race = next(s for s in austria_sessions if s.type is SessionType.RACE)
    assert race.status is SessionStatus.COMPLETED
    assert race.start_at is not None and race.start_at.utcoffset().total_seconds() == 0


# --------------------------------------------------------------------------- one session


def test_drivers_become_season_scoped_entries():
    mapped = austria()
    entries = of_type(mapped.records, SessionEntryRecord)
    assert {e.car_number for e in entries} == {1, 16, 4, 99}
    verstappen = next(e for e in entries if e.car_number == 1)
    assert verstappen.driver.scope == "season:2023"
    assert verstappen.team_colour == "3671C6"
    drivers = {d.source.external_id: d for d in of_type(mapped.records, DriverRecord)}
    assert drivers["1"].family_name == "Verstappen" and drivers["1"].code == "VER"
    assert any("drivers row 4 rejected" in w for w in mapped.warnings)


def test_laps_in_milliseconds_with_pit_flags():
    laps = {
        (lap.driver.external_id, lap.lap_number): lap
        for lap in of_type(austria().records, LapRecord)
    }
    assert len(laps) == 15  # 3 drivers x 5 laps; the impossible lap 0 is rejected
    assert laps[("1", 1)].lap_time_ms is None  # lap 1 has no time in the feed
    assert laps[("1", 2)].lap_time_ms == 69_600
    assert laps[("16", 3)].is_pit_in_lap and not laps[("16", 3)].is_pit_out_lap
    assert laps[("16", 4)].is_pit_out_lap
    assert laps[("1", 3)].sectors_consistent()


def test_stints_pits_race_control_and_weather():
    mapped = austria()
    stints = of_type(mapped.records, StintRecord)
    assert len(stints) == 4  # the inverted stint is rejected with a warning
    assert {s.compound for s in stints} == {Compound.SOFT, Compound.MEDIUM, Compound.HARD}
    assert any("stint #4/2" in w and "rejected" in w for w in mapped.warnings)

    (stop,) = of_type(mapped.records, PitStopRecord)
    assert (stop.stop_number, stop.lap, stop.pit_lane_duration_ms) == (1, 3, 21_874)
    assert stop.stationary_duration_ms is None  # not published before the 2024 US GP

    messages = of_type(mapped.records, RaceControlRecord)
    track_limits = next(m for m in messages if m.flag == "BLACK AND WHITE")
    assert track_limits.scope is MessageScope.DRIVER and track_limits.driver.external_id == "1"
    assert sum("SAFETY CAR" in m.message for m in messages) == 2

    weather = of_type(mapped.records, WeatherRecord)
    assert len(weather) == 3 and all(w.rainfall is False for w in weather)


def test_coverage_observations_include_zero():
    observed = {(o.dataset, o.record_count) for o in austria().coverage}
    assert (Dataset.LAPS, 15) in observed
    assert (Dataset.PIT_STOPS, 1) in observed


def test_adapter_fetches_only_what_was_asked():
    server = FakeOpenF1()
    batch = fake_openf1_batch(server=server)
    endpoints = [e for e, _ in server.requests]
    assert endpoints[:2] == ["meetings", "sessions"]
    assert len(endpoints) == 2 + 6  # calendar + one race session
    assert {p["session_key"] for e, p in server.requests[2:]} == {str(AUSTRIA_RACE)}
    assert len(batch.of_type(LapRecord)) == 15


def test_a_404_means_no_data():
    from apex_core.infrastructure.providers.openf1 import OpenF1Client

    client = OpenF1Client.create(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(404, json={"detail": "No results found."})
        ),
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    assert client.fetch("laps", session_key=1).payload == []


# --------------------------------------------------------------------------- live-data regression


def test_contradictory_stints_from_the_2025_australian_gp():
    """Real rows: the wet start produced inverted and overlapping stint fragments."""
    from apex_core.domain.f1.enums import QualityStatus

    session = OSession.model_validate(
        {
            "session_key": 9693,
            "meeting_key": 1254,
            "year": 2025,
            "session_name": "Race",
            "date_start": "2025-03-16T04:00:00+00:00",
        }
    )
    mapped = map_session_data(session, {"stints": raw("stints", load("stints_9693_excerpt.json"))})

    # Exactly the 5 rejections seen in the live run.
    rejected = sorted(
        w.split("stint ")[1].split(":")[0] for w in mapped.warnings if "rejected" in w
    )
    assert rejected == ["#30/3", "#5/3", "#5/5", "#87/3", "#87/5"]

    stints = of_type(mapped.records, StintRecord)
    assert len(stints) == 16
    conflicting = sorted(
        (s.driver.external_id, s.stint_number)
        for s in stints
        if s.provenance.quality_status is QualityStatus.CONFLICTING
    )
    # Lawson's stints 2 and 4 both claim lap 2: kept as evidence, never trusted.
    assert conflicting == [("30", 2), ("30", 4)]
    assert any("car #30" in w and "overlap" in w for w in mapped.warnings)

    # The long stints after the opening chaos are untouched.
    lawson_inters = next(s for s in stints if s.driver.external_id == "30" and s.stint_number == 6)
    assert lawson_inters.provenance.quality_status is QualityStatus.CONFIRMED

    (coverage,) = mapped.coverage
    assert (coverage.record_count, coverage.issues) == (16, 5 + 2)


def test_empty_pit_data_is_not_applicable_outside_races():
    def session(name):
        return OSession.model_validate(
            {"session_key": 1, "meeting_key": 1, "year": 2026, "session_name": name,
             "date_start": "2026-05-23T14:00:00+00:00"}
        )  # fmt: skip

    empty = {"pit": raw("pit", [])}
    (quali,) = map_session_data(session("Qualifying"), empty).coverage
    (race,) = map_session_data(session("Race"), empty).coverage
    assert (quali.record_count, quali.applicable) == (0, False)
    assert (race.record_count, race.applicable) == (0, True)  # a race without stops is a gap
