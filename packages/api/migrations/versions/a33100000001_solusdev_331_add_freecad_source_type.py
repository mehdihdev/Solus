"""solusdev-331 add freecad source type

Adds `freecad` to the `sources.type` value set (SOLUSDEV-331: mechanical CAD from a saved
`.FCStd`, the FreeCAD connector's source). `SourceType` is a portable VARCHAR + named CHECK
(`_enum_column`, native_enum=False), so widening it means rebuilding the `sourcetype` CHECK, via
`batch_alter_table` for Postgres and the SQLite test DB alike (same recipe as c7d8e9f0a1b2 for
`local` and 5c2c022b4d39 for `altium`).

Revision ID: a33100000001
Revises: a33000080003
Create Date: 2026-12-04 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a33100000001"
down_revision: str | None = "a33000080003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BASE = ("github", "gitlab", "kicad", "onshape", "ros", "altium", "local")
_WITH_FREECAD = (*_BASE, "freecad")


def _source_type(values: Sequence[str]) -> sa.Enum:
    return sa.Enum(
        *values,
        name="sourcetype",
        native_enum=False,
        length=32,
        create_constraint=True,
    )


def upgrade() -> None:
    with op.batch_alter_table("sources") as batch:
        batch.alter_column(
            "type",
            existing_type=_source_type(_BASE),
            type_=_source_type(_WITH_FREECAD),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("sources") as batch:
        batch.alter_column(
            "type",
            existing_type=_source_type(_WITH_FREECAD),
            type_=_source_type(_BASE),
            existing_nullable=False,
        )
