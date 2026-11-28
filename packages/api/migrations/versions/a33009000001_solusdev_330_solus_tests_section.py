"""SOLUSDEV-330 P9-04: the `.solus` section `tests` (docs/api/solus.md §1).

Revision ID: a33009000001
Revises: a33000080001
Create Date: 2026-11-22

The seven `.solus` sections become eight: the CHECK `solussection` on `solus_entries.section`
admits `tests` (a saved bench test, written only by SOL's card `bench.save_test`). DDL only. The
downgrade removes the soft-deleted `tests` rows, refuses while a live one is left (a downgrade
must never drop a team's tests silently), then restores the seven-value CHECK.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a33009000001"
down_revision: str | None = "a33000080001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEVEN = (
    "goals",
    "constraints",
    "documentation",
    "errors",
    "environment",
    "members",
    "history",
)
EIGHT = (*SEVEN, "tests")


def _section_check(values: Sequence[str]) -> None:
    op.drop_constraint("solussection", "solus_entries", type_="check")
    op.create_check_constraint(
        "solussection", "solus_entries", sa.column("section").in_(list(values))
    )


def upgrade() -> None:
    _section_check(EIGHT)


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        sa.text("DELETE FROM solus_entries WHERE section = 'tests' AND deleted_at IS NOT NULL")
    )
    live = bind.execute(
        sa.text("SELECT count(*) FROM solus_entries WHERE section = 'tests'")
    ).scalar_one()
    if live:
        raise RuntimeError("live .solus tests remain; delete them before downgrading")
    _section_check(SEVEN)
