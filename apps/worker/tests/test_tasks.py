from types import SimpleNamespace

import pytest
from apex_core.domain.f1.enums import RunStatus
from apex_core.infrastructure.providers.http import ProviderUnavailableError
from apex_core.ingestion.report import IngestionReport
from apex_worker import tasks
from apex_worker.tasks import ingest_jolpica_season, ingest_openf1_season, ping


def test_ping_executes_locally():
    result = ping.apply().get()
    assert result["status"] == "pong"


def test_ingest_task_returns_a_summary(monkeypatch):
    calls = []
    report = IngestionReport()

    def fake_ingest(year, round_):
        calls.append((year, round_))
        return SimpleNamespace(run_id=42, status=RunStatus.SUCCEEDED, report=report)

    monkeypatch.setattr(tasks, "ingest_jolpica", fake_ingest)
    result = ingest_jolpica_season.apply(args=(2025,), kwargs={"round_": 1}).get()

    assert calls == [(2025, 1)]
    assert result["run_id"] == 42
    assert result["status"] == "succeeded"


def test_provider_outage_triggers_a_retry(monkeypatch):
    def unavailable(year, round_):
        raise ProviderUnavailableError("jolpica down")

    monkeypatch.setattr(tasks, "ingest_jolpica", unavailable)
    retried = []
    monkeypatch.setattr(ingest_jolpica_season, "retry", lambda exc: retried.append(exc) or exc)
    with pytest.raises(ProviderUnavailableError):
        ingest_jolpica_season.apply(args=(2025,), throw=True).get()
    assert len(retried) == 1


def test_openf1_task_passes_session_types(monkeypatch):
    seen = {}

    def fake_ingest(year, round_, *, sessions):
        seen.update(year=year, round_=round_, sessions=sessions)
        return SimpleNamespace(run_id=7, status=RunStatus.SUCCEEDED, report=IngestionReport())

    monkeypatch.setattr(tasks, "ingest_openf1", fake_ingest)
    result = ingest_openf1_season.apply(args=(2025, 1, ["race", "qualifying"])).get()
    assert result["run_id"] == 7
    assert [s.value for s in seen["sessions"]] == ["race", "qualifying"]


# --------------------------------------------------------------------------- backfill


class FakeLock:
    def __init__(self, free: bool = True) -> None:
        self.free, self.released = free, False

    def acquire(self) -> bool:
        return self.free

    def release(self) -> None:
        self.released = True


class FakeBackfill:
    pending_units: list = []
    ran: list = []
    explode: set = set()

    def __init__(self, config) -> None:
        self.config = config

    def pending(self, failed):
        return [u for u in self.pending_units if u not in failed]

    def run_unit(self, unit):
        FakeBackfill.ran.append(unit)
        if unit in self.explode:
            raise ConnectionError("provider down")


@pytest.fixture
def backfill_env(monkeypatch):
    from apex_core.ingestion.backfill import Unit

    lock = FakeLock()
    scheduled = []
    monkeypatch.setattr(
        tasks.redis.Redis, "from_url", lambda url: SimpleNamespace(lock=lambda *a, **k: lock)
    )
    monkeypatch.setattr(tasks, "Backfill", FakeBackfill)
    monkeypatch.setattr(tasks.backfill_step, "apply_async", lambda kwargs: scheduled.append(kwargs))
    FakeBackfill.pending_units = [Unit("jolpica", 2025), Unit("openf1", 2025)]
    FakeBackfill.ran, FakeBackfill.explode = [], set()
    return SimpleNamespace(lock=lock, scheduled=scheduled, Unit=Unit)


def test_backfill_step_runs_one_unit_and_schedules_the_next(backfill_env):
    result = tasks.backfill_step.apply(args=({},)).get()
    assert result["status"] == "continuing" and result["unit"] == "jolpica 2025"
    assert [str(u) for u in FakeBackfill.ran] == ["jolpica 2025"]
    (next_call,) = backfill_env.scheduled
    assert next_call["done_count"] == 1 and next_call["failed"] == []
    assert backfill_env.lock.released


def test_backfill_step_carries_failures_forward(backfill_env):
    FakeBackfill.explode = {backfill_env.Unit("jolpica", 2025)}
    tasks.backfill_step.apply(args=({},)).get()
    (next_call,) = backfill_env.scheduled
    assert next_call["failed"] == [["jolpica", 2025]]


def test_backfill_step_stops_when_nothing_is_left(backfill_env):
    FakeBackfill.pending_units = []
    result = tasks.backfill_step.apply(args=({},)).get()
    assert result["status"] == "complete"
    assert backfill_env.scheduled == []


def test_only_one_importer_at_a_time(backfill_env):
    backfill_env.lock.free = False
    result = tasks.backfill_step.apply(args=({},)).get()
    assert "another importer" in result["status"]
    assert FakeBackfill.ran == [] and backfill_env.scheduled == []
