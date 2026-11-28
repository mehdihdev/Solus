"""a33009000001 (SOLUSDEV-330 P9-04): the `.solus` section `tests`. The upgrade widens the CHECK
`solussection` on `solus_entries.section` with `tests`; the downgrade removes the soft-deleted
`tests` rows, refuses while a live one is left (a team's tests are never dropped silently), and
restores the seven-value CHECK."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from test_hardware_data_migration import API_DIR, MigrationDatabase
from test_hardware_data_migration import _schema as _schema
from test_hardware_data_migration import migration_db as migration_db

PREVIOUS = "a33000080001"
REVISION = "a33009000001"
SEVEN = ("goals", "constraints", "documentation", "errors", "environment", "members", "history")
REFUSAL = "live .solus tests remain; delete them before downgrading"


def _tstsm_check(db: MigrationDatabase) -> str:
    rows = db.rows(
        "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint WHERE conname='solussection'"
    )
    return str(rows[0]["def"])


def _tstsm_project(db: MigrationDatabase) -> uuid.UUID:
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


def _tstsm_entry(
    db: MigrationDatabase, project: uuid.UUID, section: str, *, deleted: bool = False
) -> uuid.UUID:
    entry = uuid.uuid4()
    db.execute(
        "INSERT INTO solus_entries (id, project_id, section, kind, text, author, created_at, "
        "updated_at, deleted_at) VALUES (:id, :pid, :section, 'sol', 'Sweep the shoulder', 'sol', "
        "now(), now(), CASE WHEN :deleted THEN now() ELSE NULL END)",
        {"id": entry, "pid": project, "section": section, "deleted": deleted},
    )
    return entry


def _tstsm_ids(db: MigrationDatabase) -> set[uuid.UUID]:
    return {row["id"] for row in db.rows("SELECT id FROM solus_entries")}


def _tstsm_version(db: MigrationDatabase) -> str:
    return str(db.rows("SELECT version_num FROM alembic_version")[0]["version_num"])


def test_the_revision_hangs_off_the_previous_head_and_is_the_only_head() -> None:
    script = ScriptDirectory(str(API_DIR / "migrations"))
    heads = script.get_heads()
    assert len(heads) == 1  # one head; a later migration of any phase may sit above REVISION
    assert REVISION in {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    revision = script.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == PREVIOUS


def test_the_upgrade_admits_a_tests_row(migration_db: MigrationDatabase) -> None:
    migration_db.upgrade(PREVIOUS)
    project = _tstsm_project(migration_db)
    assert "'tests'" not in _tstsm_check(migration_db)
    with pytest.raises(Exception, match="solussection"):
        _tstsm_entry(migration_db, project, "tests")

    migration_db.upgrade(REVISION)
    check = _tstsm_check(migration_db)
    for value in (*SEVEN, "tests"):
        assert f"'{value}'" in check
    entry = _tstsm_entry(migration_db, project, "tests")
    assert entry in _tstsm_ids(migration_db)
    with pytest.raises(Exception, match="solussection"):
        _tstsm_entry(migration_db, project, "secrets")  # still a closed vocabulary


def test_a_downgrade_with_only_deleted_tests_removes_them_and_restores_the_check(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(REVISION)
    project = _tstsm_project(migration_db)
    goal = _tstsm_entry(migration_db, project, "goals")
    deleted_goal = _tstsm_entry(migration_db, project, "goals", deleted=True)
    _tstsm_entry(migration_db, project, "tests", deleted=True)
    _tstsm_entry(migration_db, project, "tests", deleted=True)

    command.downgrade(migration_db.config, PREVIOUS)

    assert _tstsm_ids(migration_db) == {goal, deleted_goal}  # only the tests rows went
    check = _tstsm_check(migration_db)
    assert "'tests'" not in check
    for value in SEVEN:
        assert f"'{value}'" in check
    with pytest.raises(Exception, match="solussection"):
        _tstsm_entry(migration_db, project, "tests")
    assert _tstsm_version(migration_db) == PREVIOUS
    migration_db.upgrade(REVISION)  # and back up again
    assert "'tests'" in _tstsm_check(migration_db)


def test_a_downgrade_with_a_live_test_raises_and_changes_nothing(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(REVISION)
    project = _tstsm_project(migration_db)
    live = _tstsm_entry(migration_db, project, "tests")
    deleted = _tstsm_entry(migration_db, project, "tests", deleted=True)
    before = _tstsm_check(migration_db)

    with pytest.raises(RuntimeError, match=REFUSAL):
        command.downgrade(migration_db.config, PREVIOUS)

    assert _tstsm_ids(migration_db) == {live, deleted}  # the deletion rolled back with it
    assert _tstsm_check(migration_db) == before
    assert _tstsm_version(migration_db) == REVISION
