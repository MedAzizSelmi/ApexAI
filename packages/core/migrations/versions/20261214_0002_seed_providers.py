"""seed providers

Reference rows for the data providers described in docs/architecture/data-model.md, section 2.
License details reflect each provider's published terms as of December 2026; review them
before any commercial use (ADR-0005).

Revision ID: 20261214_0002
Revises: 20261214_0001
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20261214_0002"
down_revision: str | Sequence[str] | None = "20261214_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# A lightweight table stub: data migrations must not import ORM models, which change over time.
providers = sa.table(
    "providers",
    sa.column("slug", sa.String),
    sa.column("name", sa.String),
    sa.column("base_url", sa.String),
    sa.column("license_class", sa.String),
    sa.column("license_url", sa.String),
    sa.column("commercial_use_allowed", sa.Boolean),
    sa.column("rate_limit_notes", sa.Text),
)

PROVIDERS = [
    {
        "slug": "jolpica",
        "name": "Jolpica F1 (Ergast-compatible API)",
        "base_url": "https://api.jolpi.ca/ergast/f1",
        "license_class": "non_commercial_terms",
        "license_url": "https://github.com/jolpica/jolpica-f1/blob/main/TERMS.md",
        "commercial_use_allowed": False,
        "rate_limit_notes": "Burst 4 req/s, sustained 500 req/h. Historical data from 1950.",
    },
    {
        "slug": "openf1",
        "name": "OpenF1",
        "base_url": "https://api.openf1.org/v1",
        "license_class": "cc_by_nc_sa_4_0",
        "license_url": "https://openf1.org",
        "commercial_use_allowed": False,
        "rate_limit_notes": (
            "Free tier: 3 req/s and 30 req/min, historical data from 2023. "
            "Live data requires the paid sponsor tier."
        ),
    },
    {
        "slug": "fastf1",
        "name": "FastF1 (F1 live timing archive)",
        "base_url": "https://docs.fastf1.dev",
        "license_class": "subscription_restricted",
        "license_url": "https://docs.fastf1.dev/api_reference/accounts_auth.html",
        "commercial_use_allowed": False,
        "rate_limit_notes": (
            "Requires an F1TV Access (or higher) account since F1 added API authentication "
            "in October 2026. Tokens expire after about 4 days. Optional adapter."
        ),
    },
    {
        "slug": "apex",
        "name": "Apex AI (derived data)",
        "base_url": None,
        "license_class": "internal_derived",
        "license_url": None,
        "commercial_use_allowed": False,
        "rate_limit_notes": (
            "Values computed by Apex (e.g. neutralisations). Derived data inherits the "
            "usage restrictions of its inputs."
        ),
    },
]


def upgrade() -> None:
    op.bulk_insert(providers, PROVIDERS)


def downgrade() -> None:
    slugs = [p["slug"] for p in PROVIDERS]
    op.execute(providers.delete().where(providers.c.slug.in_(slugs)))
