"""Agent tools over real ingested data (Austria 2023 fixtures, isolated as year 2099)."""

import pytest
from apex_core.domain.f1.enums import Compound
from apex_core.infrastructure.database.models import Lap
from apex_core.ingestion import IngestionPipeline
from apex_core.intelligence.tools import TOOLS_BY_NAME
from apex_core.intelligence.tools.f1 import (
    StintSpan,
    clean_laps_of,
    field_pass_laps,
    merge_stint_fragments,
    stint_conditions,
)
from apex_core.intelligence.tools.f1 import _trend as compute_trend
from conftest import new_session
from ingestion_helpers import isolate
from jolpica_helpers import fake_jolpica_batch
from openf1_helpers import fake_openf1_batch
from sqlalchemy import select


@pytest.fixture
def db(connection, load_fixture):
    for batch in (isolate(fake_jolpica_batch(load_fixture)), isolate(fake_openf1_batch())):
        with new_session(connection) as setup:
            IngestionPipeline(setup).ingest(batch)
            setup.commit()
    session = new_session(connection)
    yield session
    session.close()


def run(db, name, **arguments):
    result, _ = TOOLS_BY_NAME[name].call(db, arguments)
    return result


def austria(db, session="race") -> int:
    return run(db, "find_session", year=2099, grand_prix="Austria", session=session).data[
        "session_id"
    ]


# --------------------------------------------------------------------------- find_session


def test_find_session_by_country_circuit_town_or_round(db):
    by_country = run(db, "find_session", year=2099, grand_prix="Austria")
    assert by_country.error is None
    data = by_country.data
    assert data["label"] == "2099 Austrian Grand Prix, race"
    assert data["data_coverage"]["results"]["status"] == "available"
    assert data["data_coverage"]["laps"]["status"] == "partial"  # the fixture's rejected lap 0
    for alias in ("Austrian GP", "Spielberg", "red bull ring", "9"):
        assert (
            run(db, "find_session", year=2099, grand_prix=alias).data["session_id"]
            == data["session_id"]
        )


def test_a_meeting_name_beats_a_shared_venue(db):
    """Live 2020: the Sakhir GP shares the Bahrain GP's circuit, which is in the town of
    Sakhir. 'Sakhir Grand Prix' stayed ambiguous forever and the agent never got results.
    Mirrored here: a 'Spielberg Grand Prix' at the Austrian GP's circuit in Spielberg."""
    from apex_core.infrastructure.database.models import F1Session, Meeting

    austrian = db.get(F1Session, austria(db)).meeting
    provenance = {
        k: getattr(austrian, k) for k in ("source_provider_id", "license_class", "quality_status")
    }
    styrian = Meeting(
        season_id=austrian.season_id,
        round=99,
        slug="2099-spielberg-grand-prix",
        name="Spielberg Grand Prix",
        circuit_id=austrian.circuit_id,
        format=austrian.format,
        **provenance,
    )
    db.add(styrian)
    db.flush()
    db.add(
        F1Session(meeting_id=styrian.id, type="race", name="Race", status="completed", **provenance)
    )
    db.flush()

    def label(name):
        return run(db, "find_session", year=2099, grand_prix=name).data.get("label")

    assert label("Austria") == "2099 Austrian Grand Prix, race"  # name, not country
    assert label("Spielberg Grand Prix") == "2099 Spielberg Grand Prix, race"
    assert label("99") == "2099 Spielberg Grand Prix, race"
    shared = run(db, "find_session", year=2099, grand_prix="Red Bull Ring")
    assert {c["grand_prix"] for c in shared.data["candidates"]} == {
        "Austrian Grand Prix",
        "Spielberg Grand Prix",
    }
    assert "round number" in shared.caveats[0]


def test_ambiguous_and_unknown_names_help_the_model_recover(db):
    usa = run(db, "find_session", year=2099, grand_prix="USA")
    assert usa.data["ambiguous"] and len(usa.data["candidates"]) == 3  # Miami, Austin, Las Vegas
    unknown = run(db, "find_session", year=2099, grand_prix="Narnia")
    assert "No 2099 meeting matches 'Narnia'" in unknown.error and "Monaco" in unknown.error
    assert (
        "No data stored for 2098" in run(db, "find_session", year=2098, grand_prix="Monaco").error
    )
    assert "invalid arguments" in run(db, "find_session", year=1900, grand_prix="Monaco").error


def test_missing_session_type_is_explained(db):
    result = run(db, "find_session", year=2099, grand_prix="Monaco", session="sprint")
    assert "has no sprint session" in result.error


# --------------------------------------------------------------------------- results


def test_race_results_with_sources(db):
    result = run(db, "get_session_results", session_id=austria(db), limit=3)
    rows = result.data["results"]
    assert [r["code"] for r in rows] == ["VER", "LEC", "PER"]
    assert rows[0]["gap_to_winner_s"] == 0.0 and rows[1]["gap_to_winner_s"] > 0
    assert rows[0]["points"] >= 25
    assert result.sources == ["apex_test (internal_derived)"]


def test_qualifying_results_have_segment_times(db):
    sid = run(db, "find_session", year=2099, grand_prix="Netherlands", session="qualifying").data[
        "session_id"
    ]
    pole = run(db, "get_session_results", session_id=sid, limit=1).data["results"][0]
    assert (pole["code"], pole["q3_s"]) == ("VER", 70.567)


# --------------------------------------------------------------------------- stint pace


def test_stint_pace_excludes_pit_laps_and_computes_a_trend(db):
    result = run(db, "compare_stint_pace", session_id=austria(db), drivers=["VER", "Leclerc"])
    drivers = {d["code"]: d for d in result.data["drivers"]}

    (ver,) = drivers["VER"]["stints"]
    assert ver["compound"] == "medium" and ver["clean_laps"] == 4  # lap 1 has no time
    assert ver["mean_s"] == 69.675
    assert ver["representative"] is False  # 4 clean laps: indicative only, no trend
    assert ver["trend_s_per_lap"] is None
    assert ver["stint"] == 1 and ver["conditions"] == "dry"  # 3 samples, no rain

    soft, hard = drivers["LEC"]["stints"]
    assert (soft["compound"], hard["compound"]) == ("soft", "hard")
    assert soft["clean_laps"] == 1 and soft["trend_s_per_lap"] is None  # in-lap 3 excluded
    assert hard["clean_laps"] == 1  # out-lap 4 excluded

    assert any("NOT fuel-corrected" in c for c in result.caveats)
    assert any("contradictory" in c for c in result.caveats)  # the fixture's rejected stint
    assert "apex_test2 (internal_derived)" in result.sources


def test_stints_are_numbered_in_lap_order_and_carry_their_conditions(db):
    """Live Australia 2025: provider stint numbers started at 4 (earlier fragments were
    contradictory), and lap times falling on intermediates were blamed on fuel burn-off
    when the track was drying."""
    from apex_core.infrastructure.database.models import (
        Driver,
        SessionEntry,
        Stint,
        WeatherSample,
    )

    session_id = austria(db)
    # Verstappen's stint explicitly: an unordered .first() returned another driver's stint
    # on a different machine, since PostgreSQL guarantees no row order without ORDER BY.
    ver_stint = db.scalars(
        select(Stint)
        .join(SessionEntry)
        .join(Driver, SessionEntry.driver_id == Driver.id)
        .where(SessionEntry.session_id == session_id, Driver.code == "VER")
    ).one()
    ver_stint.stint_number, ver_stint.compound = 4, Compound.INTERMEDIATE
    db.flush()
    stint = run(db, "compare_stint_pace", session_id=session_id, drivers=["VER"]).data["drivers"][
        0
    ]["stints"][0]
    assert stint["stint"] == 1
    assert stint["conditions"] == "drying"  # inters, no rain falling

    for sample in db.scalars(select(WeatherSample).where(WeatherSample.session_id == session_id)):
        sample.rainfall = True
    db.flush()
    wet = run(db, "compare_stint_pace", session_id=session_id, drivers=["VER"])
    assert wet.data["drivers"][0]["stints"][0]["conditions"] == "wet"
    assert not any("drying" in c for c in wet.caveats)  # steady wet: no changing caveat


def _span(compound, start, end, age=None):
    return StintSpan(Compound(compound), start, end, age)


def _shape(spans):
    return [(s.compound.value, s.lap_start, s.lap_end, s.fragments) for s in spans]


def test_one_lap_fragments_of_one_stint_are_joined():
    """Live Australia 2025: one-lap 'stints' on laps 1, 2, 3 behind the safety car, then the
    same inters to lap 33. Real race: inters 1-33, hards 34-43, inters 44-57."""
    provider = [
        _span("intermediate", 1, 1, 0),
        _span("intermediate", 2, 2, 1),
        _span("intermediate", 3, 3, 2),
        _span("intermediate", 4, 33, 3),
        _span("hard", 34, 43, 0),
        _span("intermediate", 44, 57, 0),
    ]
    # OpenF1 records a stop on the new stint's first lap: 34 and 44, as live
    merged = merge_stint_fragments(provider, pit_laps={34, 44}, has_pit_data=True)
    assert _shape(merged) == [
        ("intermediate", 1, 33, 4),
        ("hard", 34, 43, 1),
        ("intermediate", 44, 57, 1),
    ]
    assert provider[0].lap_end == 1  # inputs are not modified


def test_the_field_driving_through_the_pit_lane_is_not_a_stop():
    """Live Australia 2025: all 17 cars, laps 2-4, ~13 s in the lane, no stationary time.
    Taken as stops, they kept the opening fragments apart ('Stint 5' in a 3-stint race)."""
    cars = list(range(1, 18))
    stops = [(car, lap, None) for car in cars for lap in (2, 3, 4)]
    stops += [(1, 34, 2700), (1, 44, 3100), (2, 34, 2700), (2, 46, 2500)]
    assert field_pass_laps(stops, cars=17) == {2, 3, 4}
    # a few cars stopping on the same lap without a stationary time is not a field pass
    assert field_pass_laps([(1, 20, None), (2, 20, None), (3, 20, 2400)], cars=17) == set()

    real = {lap for car, lap, stationary in stops if car == 1 and lap not in {2, 3, 4}}
    provider = [
        _span("intermediate", 1, 1, 0),
        _span("intermediate", 2, 2, 1),
        _span("intermediate", 3, 3, 2),
        _span("intermediate", 4, 33, 3),
        _span("hard", 34, 43, 0),
        _span("intermediate", 44, 57, 0),
    ]
    assert len(merge_stint_fragments(provider, real, has_pit_data=True)) == 3
    with_passes = {lap for car, lap, _ in stops if car == 1}
    assert len(merge_stint_fragments(provider, with_passes, has_pit_data=True)) == 6  # the bug


def test_a_pit_stop_for_the_same_compound_keeps_two_stints():
    spans = [_span("intermediate", 1, 20, 0), _span("intermediate", 21, 40, 0)]
    assert len(merge_stint_fragments(spans, pit_laps={20}, has_pit_data=True)) == 2
    assert len(merge_stint_fragments(spans, pit_laps={21}, has_pit_data=True)) == 2
    # no pit data: fresh tyres (age 0) are taken as a change...
    assert len(merge_stint_fragments(spans, pit_laps=set(), has_pit_data=False)) == 2
    # ...but a continuing tyre age is a fragment
    spans[1].tyre_age_at_start = 20
    assert len(merge_stint_fragments(spans, pit_laps=set(), has_pit_data=False)) == 1


@pytest.mark.parametrize(
    ("compound", "rain", "expected"),
    [
        ("intermediate", [False, False], "drying"),
        ("intermediate", [True, False], "changing"),
        ("wet", [True, True], "wet"),
        ("medium", [False, False], "dry"),
        ("soft", [False, True], "changing"),
        ("hard", [], None),
    ],
)
def test_stint_conditions(compound, rain, expected):
    assert stint_conditions(Compound(compound), rain) == expected


def _laps(*seconds):
    return [Lap(lap_number=i, lap_time_ms=round(s * 1000)) for i, s in enumerate(seconds, 1)]


def test_clean_laps_survive_a_stint_run_mostly_behind_the_safety_car():
    """Live Australia 2025: median 133.9 s, best 82.2 s. The median rule kept every lap."""
    stint = _laps(133.9, 134.2, 135.0, 133.1, 82.2, 83.0, 84.9, 136.4)
    clean = clean_laps_of(stint)
    assert [lap.lap_time_ms for lap in clean] == [82_200, 83_000, 84_900]


def test_trend_uses_only_clean_laps():
    assert compute_trend([(1, 90_000), (2, 90_100), (3, 90_200), (4, 90_300)]) == 0.1


def test_unknown_drivers_are_reported(db):
    partial = run(db, "compare_stint_pace", session_id=austria(db), drivers=["VER", "Senna"])
    assert len(partial.data["drivers"]) == 1
    assert any("No driver 'Senna'" in c for c in partial.caveats)
    none = run(db, "compare_stint_pace", session_id=austria(db), drivers=["Senna"])
    assert "None of the requested drivers" in none.error


def test_no_lap_data_is_an_explicit_error(db):
    sid = run(db, "find_session", year=2099, grand_prix="Netherlands", session="qualifying").data[
        "session_id"
    ]
    assert (
        "No lap timing stored"
        in run(db, "compare_stint_pace", session_id=sid, drivers=["VER"]).error
    )


def test_coverage_explains_itself(db):
    result = run(db, "get_data_coverage", session_id=austria(db))
    assert result.data["datasets"]["stints"]["status"] == "partial"
    assert "contradictory" in result.data["meaning"]["partial"]
    assert "No session with id" in run(db, "get_data_coverage", session_id=10**12).error


# --------------------------------------------------------------------------- standings (M1)


def test_standings_after_the_latest_round(db):
    result = run(db, "get_standings", year=2099)
    data = result.data
    assert data["after_round"] == 9 and data["after"] == "2099 Austrian Grand Prix"
    assert data["final"] is False
    leader = data["standings"][0]
    assert (leader["code"], leader["points"], leader["wins"]) == ("VER", 229.0, 7)
    assert leader["team"] is not None
    perez = next(r for r in data["standings"] if r["code"] == "PER")
    assert perez["points_behind_leader"] == 81.0
    assert any("after round 9 of 22" in c for c in result.caveats)
    # Russell excluded in the fixture (no position, as Schumacher 1997): listed last
    assert data["standings"][-1]["code"] == "RUS" and data["standings"][-1]["position"] is None
    assert any("excluded" in c for c in result.caveats)


def test_constructor_standings_and_missing_seasons(db):
    teams = run(db, "get_standings", year=2099, kind="constructors").data["standings"]
    assert [t["position"] for t in teams] == [1, 2, 3, 4]
    assert "No drivers standings stored for 2098" in run(db, "get_standings", year=2098).error
    old = run(db, "get_standings", year=1957, kind="constructors")
    assert "started in 1958" in old.error
    missing_round = run(db, "get_standings", year=2099, after_round=5)
    assert "stored after round(s): 9" in missing_round.error


# --------------------------------------------------------------------------- weather (M1)


def test_weather_summary_for_a_dry_race(db):
    data = run(db, "get_weather", session_id=austria(db)).data
    assert data["samples"] == 3
    assert data["track_temp_c"] == {"start": 42.4, "end": 42.5, "min": 42.4, "max": 42.6}
    assert data["rain_in_share_of_samples"] == 0.0 and data["rain_periods"] == []


def test_rain_periods_are_found_and_timed(db):
    from apex_core.infrastructure.database.models import WeatherSample

    samples = db.scalars(
        select(WeatherSample)
        .where(WeatherSample.session_id == austria(db))
        .order_by(WeatherSample.sampled_at)
    ).all()
    samples[1].rainfall = samples[2].rainfall = True
    db.flush()
    data = run(db, "get_weather", session_id=austria(db)).data
    assert data["rain_in_share_of_samples"] == 0.67
    (period,) = data["rain_periods"]
    assert period["minutes"] == 1.0


def test_a_session_without_weather_samples_says_so(db):
    quali = run(db, "get_weather", session_id=austria(db, session="qualifying"))
    assert "No weather data stored" in quali.error


# --------------------------------------------------------------------------- pit stops (M1)


def test_pit_stops_with_compounds_before_and_after(db):
    result = run(db, "get_pit_stops", session_id=austria(db))
    (stop,) = result.data["stops"]
    assert (stop["code"], stop["lap"], stop["pit_lane_s"]) == ("LEC", 3, 21.874)
    assert stop["stationary_s"] is None
    assert (stop["from_compound"], stop["to_compound"]) == ("soft", "hard")
    assert result.data["stops_per_driver"] == {"LEC": 1}
    assert result.data["fastest_stationary"] is None  # no stationary time recorded
    assert (
        "No pit stops for VER"
        in run(db, "get_pit_stops", session_id=austria(db), drivers=["VER"]).error
    )
