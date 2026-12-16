import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def load_fixture():
    def _load(relative_path: str) -> Any:
        return json.loads((FIXTURES / relative_path).read_text(encoding="utf-8"))

    return _load


# --------------------------------------------------------------------------- database


@pytest.fixture
def connection():
    """A connection inside a transaction that is always rolled back.

    Registers the test-only providers used by `ingestion_helpers.isolate`.
    """
    from apex_core.domain.f1.enums import LicenseClass
    from apex_core.infrastructure.database.models import Provider
    from apex_core.infrastructure.database.session import engine
    from sqlalchemy.exc import OperationalError

    try:
        conn = engine.connect()
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable")
    transaction = conn.begin()
    for slug in ("apex_test", "apex_test2"):
        conn.execute(
            Provider.__table__.insert().values(
                slug=slug,
                name=f"Test provider {slug}",
                license_class=LicenseClass.INTERNAL_DERIVED.value,
            )
        )
    try:
        yield conn
    finally:
        transaction.rollback()
        conn.close()


def new_session(conn):
    from sqlalchemy.orm import Session

    return Session(bind=conn, join_transaction_mode="create_savepoint")
