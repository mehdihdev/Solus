"""SOLUSDEV-326: `projects.settings` — per-project preferences (the ROS domain and middleware).

Revision ID: a32600000003
Revises: a32600000002
Create Date: 2026-11-18

docs/api/API.md §2.3: keys are validated by `schemas.ProjectSettings`; the five `code.ros2_*`
reads take their domain and middleware from here, never from the model. JSON like
`teams.settings`, NOT NULL with a server default of `{}`, so every existing project reads an
empty object. The downgrade drops the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a32600000003"
down_revision: str | None = "a32600000002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "projects"
COLUMN = "settings"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column(TABLE, COLUMN)
