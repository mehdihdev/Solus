"""SOLUSDEV-330 P8-23: sync per node (`source_sync_units`, `node_sync_reviews`, two syncs columns).

Revision ID: a33000080002
Revises: a33009000001
Create Date: 2026-11-22

`source_sync_units`: one row per unit of a source (one document, or `''` for the whole source),
holding its sync policy and its change mark; unique per (source, unit). `node_sync_reviews`: one
person's staged sync of one unit, kept until applied, discarded or expired. Both go with their
source and their project (CASCADE); a review also goes with its node and its reviewer. `syncs`
gains `unit_key` (null: a whole-source sync, every row before P8) and `unchanged` (false on every
existing row). Every read filters by `project_id` AND `team_id` (docs/schemas/sync-units.md).
Chained after P9-04's migration (orchestrator amendment A11). The downgrade drops both tables and
both columns.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a33000080002"
down_revision: str | None = "a33009000001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UNITS = "source_sync_units"
REVIEWS = "node_sync_reviews"
SYNCS = "syncs"
UNIT_UNIQUE = "uq_source_sync_units_source_unit"
UNIT_SOURCE = "ix_source_sync_units_source_id"
CASCADE = "CASCADE"
SET_NULL = "SET NULL"


def _su_ref(name: str, target: str, ondelete: str) -> sa.Column[UUID]:
    """A uuid foreign key: a CASCADE reference is required, a SET NULL one is optional."""
    return sa.Column(
        name,
        sa.Uuid(),
        sa.ForeignKey(f"{target}.id", ondelete=ondelete),
        nullable=ondelete == SET_NULL,
    )


def _su_time(name: str) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _su_optional_time(name: str) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def _su_create_units() -> None:
    op.create_table(
        UNITS,
        sa.Column("id", sa.Uuid(), nullable=False),
        _su_ref("project_id", "projects", CASCADE),
        _su_ref("team_id", "teams", CASCADE),
        _su_ref("source_id", "sources", CASCADE),
        sa.Column("unit_key", sa.String(64), nullable=False, server_default=sa.text("''")),
        sa.Column("policy", sa.String(16), nullable=True),
        _su_optional_time("changed_at"),
        sa.Column("changed_via", sa.String(16), nullable=True),
        sa.Column("changed_verified", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("changed_token", sa.String(128), nullable=True),
        sa.Column("synced_token", sa.String(128), nullable=True),
        _su_optional_time("synced_at"),
        _su_ref("last_sync_id", "syncs", SET_NULL),
        _su_ref("updated_by", "users", SET_NULL),
        _su_time("updated_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_id", "unit_key", name=UNIT_UNIQUE),
    )
    op.create_index(UNIT_SOURCE, UNITS, ["source_id"])


def _su_create_reviews() -> None:
    op.create_table(
        REVIEWS,
        sa.Column("id", sa.Uuid(), nullable=False),
        _su_ref("project_id", "projects", CASCADE),
        _su_ref("team_id", "teams", CASCADE),
        _su_ref("source_id", "sources", CASCADE),
        sa.Column("unit_key", sa.String(64), nullable=False),
        _su_ref("entity_id", "graph_entity", CASCADE),
        _su_ref("user_id", "users", CASCADE),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("base_sync_id", sa.Uuid(), nullable=True),
        sa.Column("base_cursor_digest", sa.String(64), nullable=False),
        sa.Column("calls", sa.Integer(), nullable=True),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("summary", postgresql.JSONB(), nullable=True),
        _su_time("created_at"),
        _su_optional_time("ready_at"),
        _su_optional_time("expires_at"),
        sa.PrimaryKeyConstraint("id"),
    )


def upgrade() -> None:
    _su_create_units()
    _su_create_reviews()
    op.add_column(SYNCS, sa.Column("unit_key", sa.String(64), nullable=True))
    op.add_column(
        SYNCS,
        sa.Column("unchanged", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column(SYNCS, "unchanged")
    op.drop_column(SYNCS, "unit_key")
    op.drop_table(REVIEWS)
    op.drop_index(UNIT_SOURCE, table_name=UNITS)
    op.drop_table(UNITS)
