"""SOLUSDEV-330 P8-02: the Live Bench twin's tables (`cad_twin_meshes`, `bench_run_twin_pins`).

Revision ID: a33000080001
Revises: a32600000003
Create Date: 2026-11-22

`cad_twin_meshes`: one mesh row per CAD element at one export revision (docs/schemas/
twin-meshes.md); its bytes are a retained Solus artifact. The row goes with its project and with
its source (CASCADE); a gone artifact or user leaves the row with a null. Revocation touches
neither table. `bench_run_twin_pins`: one run's pinned twin, keyed by the run entity, going with
it and with the project. Every read filters by `project_id` AND `team_id`. The downgrade drops
both tables.
"""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a33000080001"
down_revision: str | None = "a32600000003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MESHES = "cad_twin_meshes"
PINS = "bench_run_twin_pins"
MESH_UNIQUE = "uq_cad_twin_meshes_export"
MESH_TEAM_STATUS = "ix_cad_twin_meshes_team_status"
MESH_PROJECT = "ix_cad_twin_meshes_project_id"
MESH_SOURCE = "ix_cad_twin_meshes_source_id"
PIN_PROJECT = "ix_bench_run_twin_pins_project_id"
CASCADE = "CASCADE"
SET_NULL = "SET NULL"


def _ref(name: str, target: str, ondelete: str) -> sa.Column[UUID]:
    """A uuid foreign key: a CASCADE reference is required, a SET NULL one is optional."""
    return sa.Column(
        name,
        sa.Uuid(),
        sa.ForeignKey(f"{target}.id", ondelete=ondelete),
        nullable=ondelete == SET_NULL,
    )


def _time(name: str) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _create_meshes() -> None:
    op.create_table(
        MESHES,
        sa.Column("id", sa.Uuid(), nullable=False),
        _ref("project_id", "projects", CASCADE),
        _ref("team_id", "teams", CASCADE),
        _ref("source_id", "sources", CASCADE),
        sa.Column("document_key", sa.String(64), nullable=False),
        sa.Column("element_key", sa.String(64), nullable=False),
        sa.Column("export_revision", sa.String(64), nullable=False),
        sa.Column("export_fingerprint", sa.String(128), nullable=False),
        sa.Column("keys", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32), nullable=True),
        _ref("artifact_id", "artifacts", SET_NULL),
        sa.Column("triangles", sa.Integer(), nullable=True),
        _ref("requested_by", "users", SET_NULL),
        _time("created_at"),
        _time("updated_at"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "source_id",
            "document_key",
            "element_key",
            "export_revision",
            "export_fingerprint",
            name=MESH_UNIQUE,
        ),
    )
    op.create_index(MESH_PROJECT, MESHES, ["project_id"])
    op.create_index(MESH_SOURCE, MESHES, ["source_id"])
    op.create_index(MESH_TEAM_STATUS, MESHES, ["team_id", "status"])


def _create_pins() -> None:
    op.create_table(
        PINS,
        _ref("run_id", "graph_entity", CASCADE),
        _ref("project_id", "projects", CASCADE),
        _ref("team_id", "teams", CASCADE),
        _ref("pinned_by", "users", SET_NULL),
        sa.Column("pin", postgresql.JSONB(), nullable=False),
        sa.Column("puts", sa.Integer(), nullable=False, server_default=sa.text("1")),
        _time("updated_at"),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index(PIN_PROJECT, PINS, ["project_id"])


def upgrade() -> None:
    _create_meshes()
    _create_pins()


def downgrade() -> None:
    op.drop_index(PIN_PROJECT, table_name=PINS)
    op.drop_table(PINS)
    op.drop_index(MESH_TEAM_STATUS, table_name=MESHES)
    op.drop_index(MESH_SOURCE, table_name=MESHES)
    op.drop_index(MESH_PROJECT, table_name=MESHES)
    op.drop_table(MESHES)
