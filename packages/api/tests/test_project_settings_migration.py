"""a32600000003 (SOLUSDEV-326): `projects.settings`, the per-project preferences (the ROS domain
and middleware; docs/api/API.md §2.3). JSON, NOT NULL, server default `{}`: an existing project
reads an empty object, and the downgrade drops the column again.
"""

from __future__ import annotations

import uuid

from alembic import command
from alembic.script import ScriptDirectory
from test_hardware_data_migration import API_DIR, MigrationDatabase
from test_hardware_data_migration import _schema as _schema
from test_hardware_data_migration import migration_db as migration_db

PREVIOUS = "a32600000002"
REVISION = "a32600000003"
SHAPE = {"data_type": "json", "is_nullable": "NO", "column_default": "'{}'::json"}


def _column_shape(db: MigrationDatabase) -> dict[str, str] | None:
    rows = db.rows(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
        "WHERE table_name='projects' AND column_name='settings'"
    )
    return rows[0] if rows else None


def _seed_project(db: MigrationDatabase) -> uuid.UUID:
    team, project = uuid.uuid4(), uuid.uuid4()
    db.execute(
        "INSERT INTO teams (id, name, kind, plan_status, settings, created_at, updated_at) "
        "VALUES (:id, 'T', 'collaborative', 'trial', '{}', now(), now())",
        {"id": team},
    )
    db.execute(
        "INSERT INTO projects (id, team_id, name, created_at, updated_at) "
        "VALUES (:id, :team, 'P', now(), now())",
        {"id": project, "team": team},
    )
    return project


def test_the_revision_descends_from_the_previous_head_and_is_the_only_head() -> None:
    script = ScriptDirectory(str(API_DIR / "migrations"))
    heads = script.get_heads()
    assert len(heads) == 1  # one head; a later migration of any phase may sit above REVISION
    assert REVISION in {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    revision = script.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == PREVIOUS


def test_upgrade_adds_a_not_null_json_column_and_existing_projects_read_empty(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(PREVIOUS)
    assert _column_shape(migration_db) is None
    old = _seed_project(migration_db)

    migration_db.upgrade(REVISION)

    assert _column_shape(migration_db) == SHAPE
    new = _seed_project(migration_db)  # an insert that names no settings takes the default
    rows = migration_db.rows("SELECT id, settings FROM projects")
    assert {row["id"]: row["settings"] for row in rows} == {old: {}, new: {}}


def test_downgrade_drops_the_column_and_upgrade_is_repeatable(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(REVISION)
    _seed_project(migration_db)

    command.downgrade(migration_db.config, PREVIOUS)
    assert _column_shape(migration_db) is None
    assert migration_db.rows("SELECT count(*) AS n FROM projects")[0]["n"] == 1

    migration_db.upgrade(REVISION)
    assert _column_shape(migration_db) == SHAPE
