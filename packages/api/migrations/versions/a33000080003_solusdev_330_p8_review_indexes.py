"""SOLUSDEV-330 P8b (amendment A23 c): an index for every filter on `node_sync_reviews`.

Revision ID: a33000080003
Revises: a33000080002
Create Date: 2026-11-24

A person's review in flight (`user_id, source_id, unit_key, created_at`; also a review by id and
user, the person's earlier ready reviews, and the user cascade); the purge (`expires_at` where a
result is kept); the hourly delete of ended rows (`state, created_at`); the source and the node
cascades (`source_id`, `entity_id`). No row changes. The downgrade drops the five indexes.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a33000080003"
down_revision: str | None = "a33000080002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REVIEWS = "node_sync_reviews"
KEPT = "ix_node_sync_reviews_kept_expires"
#: (name, columns) of every plain index; KEPT is partial and made apart.
INDEXES: tuple[tuple[str, list[str]], ...] = (
    ("ix_node_sync_reviews_user_source_unit", ["user_id", "source_id", "unit_key", "created_at"]),
    ("ix_node_sync_reviews_state_created", ["state", "created_at"]),
    ("ix_node_sync_reviews_source_id", ["source_id"]),
    ("ix_node_sync_reviews_entity_id", ["entity_id"]),
)


def upgrade() -> None:
    for name, columns in INDEXES:
        op.create_index(name, REVIEWS, columns)
    op.create_index(KEPT, REVIEWS, ["expires_at"], postgresql_where=sa.text("result IS NOT NULL"))


def downgrade() -> None:
    op.drop_index(KEPT, table_name=REVIEWS)
    for name, _columns in reversed(INDEXES):
        op.drop_index(name, table_name=REVIEWS)
