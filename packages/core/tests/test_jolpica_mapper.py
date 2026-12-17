"""Jolpica -> canonical mapping rules, tested on real recorded responses."""

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from apex_core.domain.f1.enums import (
    Classification,
    MeetingFormat,
    QualityStatus,
    SessionStatus,
    SessionType,
)
from apex_core.domain.f1.schemas import (
    CircuitRecord,
    DriverRecord,
    MeetingRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
)
from apex_core.infrastructure.providers.jolpica.client import merge_races
from apex_core.infrastructure.providers.jolpica.mapper import (
    classify,
    country_code_for,
    deduplicate,
    map_results,
    map_schedule,
    parse_lap_time,
    parse_session_start,
)
from apex_core.infrastructure.providers.jolpica.schemas import JSessionTime
from jolpica_helpers import AFTER_2023, pages_from


def of_type(records, record_type):
    return [r for r in records if type(r) is record_type]


# --------------------------------------------------------------------------- parsers


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1:20.965", 80_965),
        ("1:10.567", 70_567),
        ("59.1", 59_100),
        ("1:23:54.543", 5_034_543),
        ("", None),
        (None, None),
        ("DNF", None),
    ],
)
def test_parse_lap_time(text, expected):
    assert parse_lap_time(text) == expected


def test_session_start_is_utc_and_none_without_a_time():
    start = parse_session_start(JSessionTime(date="2023-03-05", time="15:00:00Z"))
    assert start == datetime(2023, 3, 5, 15, 0, tzinfo=UTC)
    assert parse_session_start(JSessionTime(date="1950-05-13")) is None


@pytest.mark.parametrize(
    ("position_text", "status", "expected"),
    [
        ("1", "Finished", Classification.FINISHED),
        ("12", "Lapped", Classification.LAPPED),
        ("12", "+1 Lap", Classification.LAPPED),
        ("15", "Engine", Classification.RETIRED),  # classified, didn't take the flag
        ("R", "Retired", Classification.RETIRED),
        ("D", "Disqualified", Classification.DISQUALIFIED),
        ("E", None, Classification.EXCLUDED),
        ("W", "Withdrew", Classification.DID_NOT_START),
        ("F", None, Classification.DID_NOT_QUALIFY),
        ("N", None, Classification.NOT_CLASSIFIED),
        ("?", None, None),
    ],
)
def test_classification_rules(position_text, status, expected):
    assert classify(position_text, status) == expected


@pytest.mark.parametrize(
    ("country", "code"),
    [
        ("UK", "GBR"),
        ("USA", "USA"),
        ("UAE", "ARE"),
        ("Monaco", "MCO"),
        ("Saudi Arabia", "SAU"),
        ("Netherlands", "NLD"),
        ("Atlantis", None),
        (None, None),
    ],
)
def test_country_codes(country, code):
    assert country_code_for(country) == code


# --------------------------------------------------------------------------- schedule


@pytest.fixture
def schedule_2023(load_fixture):
    races = merge_races(pages_from(load_fixture("jolpica/races_2023.json")))
    return map_schedule(races, now=AFTER_2023)


def test_schedule_produces_meetings_sessions_and_unique_circuits(schedule_2023):
    meetings = of_type(schedule_2023.records, MeetingRecord)
    circuits = of_type(schedule_2023.records, CircuitRecord)
    assert len(meetings) == 22
    assert len({c.source for c in circuits}) == len(circuits)
    assert sum(m.format is MeetingFormat.SPRINT for m in meetings) == 6


def test_legacy_second_practice_label_becomes_sprint_shootout(schedule_2023):
    baku = [
        s
        for s in of_type(schedule_2023.records, SessionRecord)
        if s.meeting.external_id == "2023/4"
    ]
    assert [s.type for s in baku] == [
        SessionType.PRACTICE_1,
        SessionType.QUALIFYING,
        SessionType.SPRINT_QUALIFYING,
        SessionType.SPRINT,
        SessionType.RACE,
    ]
    assert next(s for s in baku if s.type is SessionType.SPRINT_QUALIFYING).name == (
        "Sprint Shootout"
    )
    # Every relabelling is reported, never silent.
    assert len([w for w in schedule_2023.warnings if "legacy" in w]) == 6


def test_conventional_weekend_and_utc_start_times(schedule_2023):
    bahrain = {
        s.type: s
        for s in of_type(schedule_2023.records, SessionRecord)
        if s.meeting.external_id == "2023/1"
    }
    assert set(bahrain) == {
        SessionType.PRACTICE_1,
        SessionType.PRACTICE_2,
        SessionType.PRACTICE_3,
        SessionType.QUALIFYING,
        SessionType.RACE,
    }
    race = bahrain[SessionType.RACE]
    assert race.scheduled_start_at == datetime(2023, 3, 5, 15, 0, tzinfo=UTC)
    assert race.status is SessionStatus.COMPLETED


def test_future_sessions_are_scheduled(load_fixture):
    races = merge_races(pages_from(load_fixture("jolpica/races_2023.json")))
    mapped = map_schedule(races, now=datetime(2023, 1, 1, tzinfo=UTC))
    statuses = {s.status for s in of_type(mapped.records, SessionRecord)}
    assert statuses == {SessionStatus.SCHEDULED}


def test_2022_style_saturday_practice_is_not_relabelled(load_fixture):
    payload = load_fixture("jolpica/races_2023.json")
    baku = next(r for r in payload["MRData"]["RaceTable"]["Races"] if r["round"] == "4")
    payload["MRData"]["RaceTable"]["Races"] = [baku | {"season": "2022"}]
    mapped = map_schedule(merge_races(pages_from(payload)), now=AFTER_2023)
    types = {s.type for s in of_type(mapped.records, SessionRecord)}
    assert SessionType.PRACTICE_2 in types
    assert SessionType.SPRINT_QUALIFYING not in types
    assert mapped.warnings == []


# --------------------------------------------------------------------------- results


@pytest.fixture
def austria_race(load_fixture):
    races = merge_races(pages_from(load_fixture("jolpica/results_2023_r9.json")))
    return map_results(races, SessionType.RACE)


def test_race_results_classification(austria_race):
    results = of_type(austria_race.records, SessionResultRecord)
    assert len(results) == 20
    counts = Counter(r.classification for r in results)
    assert counts == {
        Classification.FINISHED: 11,
        Classification.LAPPED: 8,
        Classification.RETIRED: 1,
    }
    retired = next(r for r in results if r.classification is Classification.RETIRED)
    assert retired.driver.external_id == "hulkenberg"
    assert retired.total_time_ms is None and retired.gap_to_leader_ms is None


def test_gaps_are_computed_from_total_times(austria_race, load_fixture):
    rows = load_fixture("jolpica/results_2023_r9.json")["MRData"]["RaceTable"]["Races"][0][
        "Results"
    ]
    winner_ms, second_ms = int(rows[0]["Time"]["millis"]), int(rows[1]["Time"]["millis"])
    results = {r.position: r for r in of_type(austria_race.records, SessionResultRecord)}
    assert results[1].gap_to_leader_ms == 0
    assert results[2].gap_to_leader_ms == second_ms - winner_ms > 0
    assert results[1].points > results[2].points


def test_entries_carry_the_car_number_actually_raced(load_fixture):
    races = merge_races(pages_from(load_fixture("jolpica/qualifying_2023_r13.json")))
    mapped = map_results(races, SessionType.QUALIFYING)
    entry = next(
        e
        for e in of_type(mapped.records, SessionEntryRecord)
        if e.driver.external_id == "max_verstappen"
    )
    driver = next(
        d for d in of_type(mapped.records, DriverRecord) if d.source.external_id == "max_verstappen"
    )
    # He raced as #1 in 2023; the provider reports his *current* permanent number.
    assert entry.car_number == 1
    assert driver.permanent_number == 3


def test_qualifying_segment_times(load_fixture):
    races = merge_races(pages_from(load_fixture("jolpica/qualifying_2023_r13.json")))
    results = of_type(map_results(races, SessionType.QUALIFYING).records, SessionResultRecord)
    assert len(results) == 20
    pole = next(r for r in results if r.position == 1)
    assert (pole.q1_ms, pole.q2_ms, pole.q3_ms) == (80_965, 78_856, 70_567)
    assert sum(r.q3_ms is not None for r in results) == 10
    assert all(r.q1_ms is not None for r in results if r.position <= 15)


def test_results_declare_their_session(load_fixture):
    """Pre-2006 schedules list only the race; the session must come from the results."""
    races = merge_races(pages_from(load_fixture("jolpica/qualifying_2023_r13.json")))
    (session,) = of_type(map_results(races, SessionType.QUALIFYING).records, SessionRecord)
    assert session.type is SessionType.QUALIFYING and session.name == "Qualifying"
    assert session.status is SessionStatus.COMPLETED
    assert session.meeting.external_id.endswith("13")


def test_schedule_session_wins_over_the_one_from_results(load_fixture):
    schedule = map_schedule(
        merge_races(pages_from(load_fixture("jolpica/races_2023.json"))), now=AFTER_2023
    )
    quali = map_results(
        merge_races(pages_from(load_fixture("jolpica/qualifying_2023_r13.json"))),
        SessionType.QUALIFYING,
    )
    merged = deduplicate(schedule.records + quali.records)
    (session,) = [
        r
        for r in of_type(merged, SessionRecord)
        if r.type is SessionType.QUALIFYING and r.meeting.external_id.endswith("13")
    ]
    assert session.scheduled_start_at is not None  # the schedule's richer version


def test_deduplicate_keeps_one_record_per_entity(austria_race):
    once = deduplicate(austria_race.records)
    twice = deduplicate(austria_race.records + austria_race.records)
    assert twice == once
    drivers = of_type(once, DriverRecord)
    constructors = [r for r in once if type(r).__name__ == "ConstructorRecord"]
    assert len(drivers) == len({d.source for d in drivers}) == 20
    assert len(constructors) == 10  # two drivers per team, one record per team


# --------------------------------------------------------------------------- bad provider data


def _austria_payload(load_fixture):
    return load_fixture("jolpica/results_2023_r9.json")


def _rows(payload):
    return payload["MRData"]["RaceTable"]["Races"][0]["Results"]


def test_retirement_elapsed_time_is_not_a_race_time(load_fixture):
    """Live 2023 data: retired drivers carry Time.millis = elapsed time when they stopped.

    It must not become a total race time or a (negative) gap to the winner.
    """
    payload = _austria_payload(load_fixture)
    rows = _rows(payload)
    hulkenberg = rows[-1]
    assert hulkenberg["positionText"] == "R"
    hulkenberg["Time"] = {"millis": "1105330"}  # stopped after 12 laps

    mapped = map_results(merge_races(pages_from(payload)), SessionType.RACE)
    retired = next(
        r
        for r in of_type(mapped.records, SessionResultRecord)
        if r.driver.external_id == "hulkenberg"
    )
    assert retired.total_time_ms is None
    assert retired.gap_to_leader_ms is None
    assert retired.provenance.quality_status is QualityStatus.CONFIRMED
    assert mapped.warnings == []


def test_lapped_cars_have_a_race_time_but_no_millisecond_gap(austria_race):
    lapped = [
        r
        for r in of_type(austria_race.records, SessionResultRecord)
        if r.classification is Classification.LAPPED
    ]
    assert lapped and all(r.gap_to_leader_ms is None for r in lapped)


def test_impossible_total_time_is_flagged_not_fatal(load_fixture):
    """A lead-lap finisher 'faster than the winner' is impossible: flagged, not dropped."""
    payload = _austria_payload(load_fixture)
    rows = _rows(payload)
    winner_ms = int(rows[0]["Time"]["millis"])
    rows[4]["Time"]["millis"] = str(winner_ms - 2_154_964)

    mapped = map_results(merge_races(pages_from(payload)), SessionType.RACE)
    results = {r.position: r for r in of_type(mapped.records, SessionResultRecord)}

    assert len(results) == 20  # nothing lost
    flagged = results[5]
    assert flagged.gap_to_leader_ms is None  # no invented number
    assert flagged.total_time_ms == winner_ms - 2_154_964  # provider value kept for review
    assert flagged.provenance.quality_status is QualityStatus.CONFLICTING
    assert results[4].provenance.quality_status is QualityStatus.CONFIRMED
    assert any("shorter than the winner" in w and "round 9" in w for w in mapped.warnings)


def test_invalid_row_is_skipped_with_a_precise_warning(load_fixture):
    payload = _austria_payload(load_fixture)
    _rows(payload)[7]["grid"] = "-3"  # impossible grid slot

    mapped = map_results(merge_races(pages_from(payload)), SessionType.RACE)

    assert len(of_type(mapped.records, SessionResultRecord)) == 19
    assert len(of_type(mapped.records, SessionEntryRecord)) == 19  # no orphan entry
    (warning,) = [w for w in mapped.warnings if "rejected" in w]
    assert "grid_position" in warning


def test_none_text_is_a_missing_value(load_fixture):
    """Live 1961-63 data: cars without a recorded number come as the text 'None'."""
    payload = _austria_payload(load_fixture)
    _rows(payload)[3]["number"] = "None"
    pages = pages_from(payload)
    assert pages[0][1].warnings == []
    mapped = map_results(merge_races(pages), SessionType.RACE)
    entries = {e.driver.external_id: e for e in of_type(mapped.records, SessionEntryRecord)}
    driver = _rows(payload)[3]["Driver"]["driverId"]
    assert entries[driver].car_number is None
    assert len(entries) == 20


def test_an_unparseable_row_is_dropped_not_the_season(load_fixture):
    payload = _austria_payload(load_fixture)
    _rows(payload)[5]["laps"] = "seventy-one"  # can't be a lap count
    ((raw, mrdata),) = pages_from(payload)
    assert len(mrdata.races[0].results) == 19
    (warning,) = mrdata.warnings
    assert "2023 round 9 Results row 5" in warning and "laps" in warning
    assert "seventy-one" in warning


def test_fractional_1950s_points_are_kept_not_rejected(load_fixture):
    """Live 1954: a fastest lap shared by seven drivers gave each 1/7 point (0.142857), and
    shared drives split points into thirds. At 2 decimal places those rows were rejected,
    silently dropping results and failing the 1954 standings import."""
    payload = _austria_payload(load_fixture)
    _rows(payload)[10]["points"] = "0.142857"
    _rows(payload)[11]["points"] = "2.666667"
    mapped = map_results(merge_races(pages_from(payload)), SessionType.RACE)
    assert not [w for w in mapped.warnings if "rejected" in w]
    results = of_type(mapped.records, SessionResultRecord)
    assert len(results) == 20
    assert {r.points for r in results} >= {Decimal("0.1429"), Decimal("2.6667")}
