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
