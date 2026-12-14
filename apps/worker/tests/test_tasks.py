from types import SimpleNamespace

import pytest
from apex_core.domain.f1.enums import RunStatus
from apex_core.infrastructure.providers.http import ProviderUnavailableError
from apex_core.ingestion.report import IngestionReport
from apex_worker import tasks
from apex_worker.tasks import ingest_jolpica_season, ping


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
