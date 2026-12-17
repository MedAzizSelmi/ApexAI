"""points precision

Points to 4 decimal places (numeric(8,4)). 1950s points include fractions with no exact
two-place form: a fastest lap shared by seven drivers (1954 British GP, 1/7 point each)
and shared drives (8/3 points). At numeric(6,2) those rows were rejected on import.

Revision ID: 20261217_0005
Revises: 20261214_0004
Create Date: 2026-12-17 18:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261217_0005"
down_revision: str | Sequence[str] | None = "20261214_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("session_results", "driver_standings", "constructor_standings")


def upgrade() -> None:
    """Widen points: every existing value fits, nothing is rounded."""
    for table in TABLES:
        op.alter_column(
            table,
            "points",
            type_=sa.Numeric(8, 4),
            existing_type=sa.Numeric(6, 2),
            existing_nullable=table == "session_results",
        )


def downgrade() -> None:
    """Narrowing rounds values with more than 2 decimals (e.g. 0.1429 -> 0.14)."""
    for table in TABLES:
        op.alter_column(
            table,
            "points",
            type_=sa.Numeric(6, 2),
            existing_type=sa.Numeric(8, 4),
            existing_nullable=table == "session_results",
        )
