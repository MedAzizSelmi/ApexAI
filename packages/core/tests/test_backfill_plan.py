"""Pure planning rules of the historical importer."""

from types import SimpleNamespace

from apex_core.domain.f1.enums import RunStatus, SessionType
from apex_core.ingestion.backfill import (
    JOLPICA,
    OPENF1,
    BackfillConfig,
    Unit,
    estimate_requests,
    pending_units,
    plan_units,
)

J, OF = JOLPICA, OPENF1


def run(status: RunStatus):
    return SimpleNamespace(status=status)


def test_newest_first_and_jolpica_before_openf1_each_season():
    config = BackfillConfig(jolpica_from=2020, jolpica_to=2024, openf1_from=2023, openf1_to=2024)
    assert plan_units(config, current_year=2026) == [
        Unit(J, 2024), Unit(OF, 2024), Unit(J, 2023), Unit(OF, 2023),
        Unit(J, 2022), Unit(J, 2021), Unit(J, 2020),
    ]  # fmt: skip


def test_openf1_never_before_2023():
    config = BackfillConfig(jolpica_from=2021, jolpica_to=2022, openf1_from=2018, openf1_to=2022)
    assert all(u.provider == J for u in plan_units(config, current_year=2026))


def test_finished_past_seasons_are_skipped_but_the_current_one_refreshes():
    units = [Unit(J, 2026), Unit(J, 2025), Unit(J, 2024)]
    runs = {
        Unit(J, 2026): run(RunStatus.SUCCEEDED),  # current season: re-run anyway
        Unit(J, 2025): run(RunStatus.SUCCEEDED),  # done
        Unit(J, 2024): run(RunStatus.FAILED),  # retry
    }
    assert pending_units(units, runs, 2026, failed=set()) == [Unit(J, 2026), Unit(J, 2024)]
    assert pending_units(units, runs, 2026, failed=set(), force=True) == units


def test_openf1_waits_for_its_jolpica_season():
    units = [Unit(J, 2024), Unit(OF, 2024), Unit(J, 2023), Unit(OF, 2023)]
    pending = pending_units(units, {}, 2026, failed={Unit(J, 2024)})
    assert pending == [Unit(J, 2023), Unit(OF, 2023)]


def test_request_estimates_by_era():
    assert estimate_requests(Unit(J, 1950)) == 1 + 2 + 1 + 1  # no qualifying or sprint data
    assert estimate_requests(Unit(J, 2025)) == 1 + 6 + 6 + 2
    sessions = (SessionType.QUALIFYING, SessionType.SPRINT, SessionType.RACE)
    assert estimate_requests(Unit(OF, 2025), sessions) == 2 + 6 * (23 + 6 + 23)
    assert estimate_requests(Unit(OF, 2025), (SessionType.RACE,)) == 2 + 6 * 23


def test_config_round_trips_through_celery_json():
    config = BackfillConfig(jolpica_from=1990, openf1_sessions=(SessionType.RACE,), force=True)
    assert BackfillConfig.from_dict(config.to_dict()) == config
