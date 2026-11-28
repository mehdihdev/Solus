"""SOLUSDEV-330 P8-02: the delivery 1 tables (spec 1.7), migration `a33000080001`.

`cad_twin_meshes` holds one mesh row per CAD element at one export revision; it goes with its
project and with its source. `bench_run_twin_pins` holds one run's pinned twin; it goes with the
run entity and the project. Every foreign key's delete rule is the one 1.7 names; the downgrade
drops both tables.
"""

from __future__ import annotations

import uuid
from typing import Any

from alembic import command
from solus_api.models import (
    Artifact,
    ArtifactStorage,
    Base,
    BenchRunTwinPin,
    CadTwinMesh,
    Domain,
    GraphEntity,
    Project,
    Source,
    SourceType,
    Team,
    User,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_data_migration import MigrationDatabase
from test_hardware_data_migration import migration_db as migration_db  # its own scratch database

PREVIOUS = "a32600000003"
REVISION = "a33000080001"
MESHES = "cad_twin_meshes"
PINS = "bench_run_twin_pins"
UNIQUE = (
    "project_id",
    "source_id",
    "document_key",
    "element_key",
    "export_revision",
    "export_fingerprint",
)

_TTTB_MESH_COLUMNS = {
    "id": ("uuid", "NO"),
    "project_id": ("uuid", "NO"),
    "team_id": ("uuid", "NO"),
    "source_id": ("uuid", "NO"),
    "document_key": ("character varying", "NO"),
    "element_key": ("character varying", "NO"),
    "export_revision": ("character varying", "NO"),
    "export_fingerprint": ("character varying", "NO"),
    "keys": ("jsonb", "NO"),
    "status": ("character varying", "NO"),
    "reason": ("character varying", "YES"),
    "artifact_id": ("uuid", "YES"),
    "triangles": ("integer", "YES"),
    "requested_by": ("uuid", "YES"),
    "created_at": ("timestamp with time zone", "NO"),
    "updated_at": ("timestamp with time zone", "NO"),
}
_TTTB_PIN_COLUMNS = {
    "run_id": ("uuid", "NO"),
    "project_id": ("uuid", "NO"),
    "team_id": ("uuid", "NO"),
    "pinned_by": ("uuid", "YES"),
    "pin": ("jsonb", "NO"),
    "puts": ("integer", "NO"),
    "updated_at": ("timestamp with time zone", "NO"),
}
# (column, referenced table, delete rule) as information_schema spells them.
_TTTB_MESH_FKS = {
    ("project_id", "projects", "CASCADE"),
    ("team_id", "teams", "CASCADE"),
    ("source_id", "sources", "CASCADE"),
    ("artifact_id", "artifacts", "SET NULL"),
    ("requested_by", "users", "SET NULL"),
}
_TTTB_PIN_FKS = {
    ("run_id", "graph_entity", "CASCADE"),
    ("project_id", "projects", "CASCADE"),
    ("team_id", "teams", "CASCADE"),
    ("pinned_by", "users", "SET NULL"),
}
_TTTB_FK_SQL = (
    "SELECT kcu.column_name, ccu.table_name AS target, rc.delete_rule "
    "FROM information_schema.referential_constraints rc "
    "JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = rc.constraint_name "
    "JOIN information_schema.constraint_column_usage ccu "
    "ON ccu.constraint_name = rc.constraint_name "
    "WHERE kcu.table_name = :table"
)


async def _tttb_columns(db: AsyncSession, table: str) -> dict[str, tuple[str, str]]:
    rows = await db.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = :table"
        ),
        {"table": table},
    )
    return {row.column_name: (row.data_type, row.is_nullable) for row in rows}


async def _tttb_fks(db: AsyncSession, table: str) -> set[tuple[str, str, str]]:
    rows = await db.execute(text(_TTTB_FK_SQL), {"table": table})
    return {(row.column_name, row.target, row.delete_rule) for row in rows}


async def _tttb_index_columns(db: AsyncSession, table: str) -> dict[str, tuple[bool, list[str]]]:
    rows = await db.execute(
        text(
            "SELECT i.relname AS name, ix.indisunique AS is_unique, "
            "array_agg(a.attname ORDER BY k.n) AS columns "
            "FROM pg_index ix JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "CROSS JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, n) "
            "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
            "WHERE t.relname = :table GROUP BY i.relname, ix.indisunique"
        ),
        {"table": table},
    )
    return {row.name: (row.is_unique, list(row.columns)) for row in rows}


async def _tttb_project(db: AsyncSession) -> dict[str, uuid.UUID]:
    user = User(supabase_user_id=f"sub-{uuid.uuid4()}", email="twin@example.com")
    team = Team(name="twin team")
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name="twin project")
    db.add(project)
    await db.flush()
    source = Source(project_id=project.id, team_id=team.id, type=SourceType.ONSHAPE, name="CAD")
    artifact = Artifact(
        project_id=project.id,
        uri="artifact://mesh",
        media_type="application/json",
        storage_location=ArtifactStorage.LOCAL,
        source_tool="bench.twin_mesh",
        retained=True,
    )
    run = GraphEntity(
        project_id=project.id, kind="bench_run", domain=Domain.RUNTIME, name="Run", origin="system"
    )
    db.add_all([source, artifact, run])
    await db.flush()
    return {
        "user": user.id,
        "team": team.id,
        "project": project.id,
        "source": source.id,
        "artifact": artifact.id,
        "run": run.id,
    }


def _tttb_mesh(ids: dict[str, uuid.UUID], **overrides: Any) -> CadTwinMesh:
    values: dict[str, Any] = {
        "project_id": ids["project"],
        "team_id": ids["team"],
        "source_id": ids["source"],
        "document_key": "doc1",
        "element_key": "el1",
        "export_revision": "rev1",
        "export_fingerprint": "fp1",
        "keys": [{"key": "k1", "triangles": 12}],
        "status": "ready",
        "artifact_id": ids["artifact"],
        "triangles": 12,
        "requested_by": ids["user"],
        **overrides,
    }
    return CadTwinMesh(**values)


def _tttb_pin(ids: dict[str, uuid.UUID]) -> BenchRunTwinPin:
    return BenchRunTwinPin(
        run_id=ids["run"],
        project_id=ids["project"],
        team_id=ids["team"],
        pinned_by=ids["user"],
        pin={"roots": [], "pinned": True},
    )


async def _tttb_count(db: AsyncSession, model: type[Base]) -> int:
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one())


async def test_the_mesh_table_has_the_columns_keys_and_cascades_of_the_spec(
    db: AsyncSession,
) -> None:
    assert await _tttb_columns(db, MESHES) == _TTTB_MESH_COLUMNS
    assert await _tttb_fks(db, MESHES) == _TTTB_MESH_FKS
    indexes = await _tttb_index_columns(db, MESHES)
    assert (True, list(UNIQUE)) in indexes.values()
    assert (False, ["team_id", "status"]) in indexes.values()
    assert (False, ["project_id"]) in indexes.values()
    assert (False, ["source_id"]) in indexes.values()


async def test_the_pin_table_has_the_columns_keys_and_cascades_of_the_spec(
    db: AsyncSession,
) -> None:
    assert await _tttb_columns(db, PINS) == _TTTB_PIN_COLUMNS
    assert await _tttb_fks(db, PINS) == _TTTB_PIN_FKS
    indexes = await _tttb_index_columns(db, PINS)
    assert (True, ["run_id"]) in indexes.values()  # the primary key
    assert (False, ["project_id"]) in indexes.values()


async def test_server_defaults_fill_the_times_and_the_put_count(db: AsyncSession) -> None:
    ids = await _tttb_project(db)
    await db.execute(
        text(
            f"INSERT INTO {PINS} (run_id, project_id, team_id, pin) "
            "VALUES (:run, :project, :team, CAST(:pin AS jsonb))"
        ),
        {"run": ids["run"], "project": ids["project"], "team": ids["team"], "pin": "{}"},
    )
    row = (await db.execute(text(f"SELECT puts, updated_at FROM {PINS}"))).one()
    assert row.puts == 1
    assert row.updated_at is not None


async def test_two_documents_of_one_source_with_the_same_element_hold_two_rows(
    db: AsyncSession,
) -> None:
    ids = await _tttb_project(db)
    db.add_all([_tttb_mesh(ids, document_key="docA"), _tttb_mesh(ids, document_key="docB")])
    await db.commit()
    assert await _tttb_count(db, CadTwinMesh) == 2


async def test_the_same_element_twice_at_one_revision_is_refused(db: AsyncSession) -> None:
    ids = await _tttb_project(db)
    db.add_all([_tttb_mesh(ids), _tttb_mesh(ids)])
    try:
        await db.commit()
    except Exception as exc:  # noqa: BLE001 - the driver's IntegrityError, wrapped
        assert "unique" in str(exc).lower()
        await db.rollback()
    else:
        raise AssertionError("a duplicate mesh row was stored")


async def test_deleting_the_project_removes_meshes_pins_and_the_mesh_artifact(
    db: AsyncSession,
) -> None:
    ids = await _tttb_project(db)
    db.add_all([_tttb_mesh(ids), _tttb_pin(ids)])
    await db.commit()

    await db.execute(text("DELETE FROM projects WHERE id = :id"), {"id": ids["project"]})
    await db.commit()

    assert await _tttb_count(db, CadTwinMesh) == 0
    assert await _tttb_count(db, BenchRunTwinPin) == 0
    assert await db.get(Artifact, ids["artifact"], populate_existing=True) is None


async def test_deleting_a_source_removes_its_meshes(db: AsyncSession) -> None:
    ids = await _tttb_project(db)
    db.add(_tttb_mesh(ids))
    await db.commit()

    await db.execute(text("DELETE FROM sources WHERE id = :id"), {"id": ids["source"]})
    await db.commit()

    assert await _tttb_count(db, CadTwinMesh) == 0


async def test_deleting_the_run_entity_removes_its_pin(db: AsyncSession) -> None:
    ids = await _tttb_project(db)
    db.add(_tttb_pin(ids))
    await db.commit()

    await db.execute(text("DELETE FROM graph_entity WHERE id = :id"), {"id": ids["run"]})
    await db.commit()

    assert await _tttb_count(db, BenchRunTwinPin) == 0


async def test_deleting_the_artifact_or_the_user_keeps_the_rows_with_nulls(
    db: AsyncSession,
) -> None:
    ids = await _tttb_project(db)
    db.add_all([_tttb_mesh(ids), _tttb_pin(ids)])
    await db.commit()

    await db.execute(text("DELETE FROM artifacts WHERE id = :id"), {"id": ids["artifact"]})
    await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ids["user"]})
    await db.commit()

    mesh = (await db.execute(select(CadTwinMesh))).scalar_one()
    pin = (await db.execute(select(BenchRunTwinPin))).scalar_one()
    await db.refresh(mesh)
    await db.refresh(pin)
    assert (mesh.artifact_id, mesh.requested_by, pin.pinned_by) == (None, None, None)


def test_the_metadata_holds_both_tables_so_the_conftest_truncates_them() -> None:
    names = {table.name for table in Base.metadata.sorted_tables}
    assert {MESHES, PINS} <= names


def _tttb_present(db: MigrationDatabase) -> set[str]:
    rows = db.rows(
        f"SELECT relname FROM pg_class WHERE relname IN ('{MESHES}', '{PINS}') AND relkind = 'r'"
    )
    return {row["relname"] for row in rows}


def test_the_downgrade_drops_both_tables_and_the_upgrade_is_repeatable(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(PREVIOUS)
    assert _tttb_present(migration_db) == set()

    migration_db.upgrade(REVISION)
    assert _tttb_present(migration_db) == {MESHES, PINS}

    command.downgrade(migration_db.config, PREVIOUS)
    assert _tttb_present(migration_db) == set()

    migration_db.upgrade(REVISION)
    assert _tttb_present(migration_db) == {MESHES, PINS}
