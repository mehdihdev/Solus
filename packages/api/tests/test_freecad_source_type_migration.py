"""SOLUSDEV-331: the `sources.type` CHECK admits `freecad`, and a rollback removes it again."""

from alembic import command
from test_hardware_data_migration import MigrationDatabase
from test_hardware_data_migration import migration_db as migration_db

PREVIOUS = "a33000080003"
REVISION = "a33100000001"
_CHECK = (
    "SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint "
    "WHERE conrelid = 'sources'::regclass AND conname = 'sourcetype'"
)


def _allowed(db: MigrationDatabase) -> str:
    (row,) = db.rows(_CHECK)
    return str(row["definition"])


def test_upgrade_admits_freecad_beside_every_earlier_provider(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(PREVIOUS)
    assert "'freecad'" not in _allowed(migration_db)

    migration_db.upgrade(REVISION)

    allowed = _allowed(migration_db)
    for provider in ("github", "gitlab", "kicad", "onshape", "ros", "altium", "local", "freecad"):
        assert f"'{provider}'" in allowed


def test_downgrade_restores_the_earlier_value_set(migration_db: MigrationDatabase) -> None:
    migration_db.upgrade(REVISION)

    command.downgrade(migration_db.config, PREVIOUS)

    allowed = _allowed(migration_db)
    assert "'freecad'" not in allowed and "'local'" in allowed
