"""SOLUSDEV-330 P8-23: the delivery 2 tables (spec 1.20, docs/schemas/sync-units.md), migration
`a33000080002`.

`source_sync_units` holds one unit's policy and change mark; `node_sync_reviews` one person's
staged sync of one unit. Both go with their source and their project; a review also goes with its
node and its reviewer. `syncs` gains `unit_key` (null on every row before P8) and `unchanged`
(false on every row before P8). The downgrade drops both tables and both columns.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from solus_api.core.errors import APIError
from solus_api.models import (
    Base,
    Domain,
    GraphEntity,
    JobStatus,
    NodeSyncReview,
    Project,
    Source,
    SourceSyncUnit,
    SourceType,
    Sync,
    Team,
    User,
    utcnow,
)
from solus_api.services.node_sync import node_sync_service as nss
from solus_api.services.node_sync import staged_review
from solus_api.services.node_sync import sync_units as su
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_hardware_data_migration import API_DIR, MigrationDatabase
from test_hardware_data_migration import migration_db as migration_db  # its own scratch database

PREVIOUS = "a33009000001"
REVISION = "a33000080002"
UNITS = "source_sync_units"
REVIEWS = "node_sync_reviews"
INDEXED = "a33000080003"  # A23 (c): the review table's indexes
_SUTB_CTX = ("project", "team", "user")  # what a read takes of a ProjectContext: their ids
_SUTB_WAIT = 10.0  # seconds a purge may take; one that waits on a held row fails here
_SUTB_KEPT = "ix_node_sync_reviews_kept_expires"  # partial: WHERE result IS NOT NULL
_SUTB_REVIEW_INDEXES = {
    "ix_node_sync_reviews_user_source_unit": ("user_id", "source_id", "unit_key", "created_at"),
    _SUTB_KEPT: ("expires_at",),
    "ix_node_sync_reviews_state_created": ("state", "created_at"),
    "ix_node_sync_reviews_source_id": ("source_id",),
    "ix_node_sync_reviews_entity_id": ("entity_id",),
}

_SUTB_UNIT_COLUMNS = {
    "id": ("uuid", "NO"),
    "project_id": ("uuid", "NO"),
    "team_id": ("uuid", "NO"),
    "source_id": ("uuid", "NO"),
    "unit_key": ("character varying", "NO"),
    "policy": ("character varying", "YES"),
    "changed_at": ("timestamp with time zone", "YES"),
    "changed_via": ("character varying", "YES"),
    "changed_verified": ("boolean", "NO"),
    "changed_token": ("character varying", "YES"),
    "synced_token": ("character varying", "YES"),
    "synced_at": ("timestamp with time zone", "YES"),
    "last_sync_id": ("uuid", "YES"),
    "updated_by": ("uuid", "YES"),
    "updated_at": ("timestamp with time zone", "NO"),
}
_SUTB_REVIEW_COLUMNS = {
    "id": ("uuid", "NO"),
    "project_id": ("uuid", "NO"),
    "team_id": ("uuid", "NO"),
    "source_id": ("uuid", "NO"),
    "unit_key": ("character varying", "NO"),
    "entity_id": ("uuid", "NO"),
    "user_id": ("uuid", "NO"),
    "state": ("character varying", "NO"),
    "reason": ("character varying", "YES"),
    "base_sync_id": ("uuid", "YES"),
    "base_cursor_digest": ("character varying", "NO"),
    "calls": ("integer", "YES"),
    "result": ("jsonb", "YES"),
    "summary": ("jsonb", "YES"),
    "created_at": ("timestamp with time zone", "NO"),
    "ready_at": ("timestamp with time zone", "YES"),
    "expires_at": ("timestamp with time zone", "YES"),
}
_SUTB_LENGTHS = {
    UNITS: {
        "unit_key": 64,
        "policy": 16,
        "changed_via": 16,
        "changed_token": 128,
        "synced_token": 128,
    },
    REVIEWS: {"unit_key": 64, "state": 16, "reason": 64, "base_cursor_digest": 64},
}
# (column, referenced table, delete rule) as information_schema spells them.
_SUTB_UNIT_FKS = {
    ("project_id", "projects", "CASCADE"),
    ("team_id", "teams", "CASCADE"),
    ("source_id", "sources", "CASCADE"),
    ("last_sync_id", "syncs", "SET NULL"),
    ("updated_by", "users", "SET NULL"),
}
_SUTB_REVIEW_FKS = {
    ("project_id", "projects", "CASCADE"),
    ("team_id", "teams", "CASCADE"),
    ("source_id", "sources", "CASCADE"),
    ("entity_id", "graph_entity", "CASCADE"),
    ("user_id", "users", "CASCADE"),
}
_SUTB_FK_SQL = (
    "SELECT kcu.column_name, ccu.table_name AS target, rc.delete_rule "
    "FROM information_schema.referential_constraints rc "
    "JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = rc.constraint_name "
    "JOIN information_schema.constraint_column_usage ccu "
    "ON ccu.constraint_name = rc.constraint_name "
    "WHERE kcu.table_name = :table"
)
_SUTB_INDEX_SQL = (
    "SELECT i.relname AS name, ix.indisunique AS is_unique, "
    "array_agg(a.attname ORDER BY k.n) AS columns "
    "FROM pg_index ix JOIN pg_class i ON i.oid = ix.indexrelid "
    "JOIN pg_class t ON t.oid = ix.indrelid "
    "CROSS JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, n) "
    "JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum "
    "WHERE t.relname = :table AND NOT ix.indisprimary GROUP BY i.relname, ix.indisunique"
)


async def _sutb_columns(db: AsyncSession, table: str) -> dict[str, tuple[str, str]]:
    rows = await db.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = :table"
        ),
        {"table": table},
    )
    return {row.column_name: (row.data_type, row.is_nullable) for row in rows}


async def _sutb_lengths(db: AsyncSession, table: str) -> dict[str, int]:
    rows = await db.execute(
        text(
            "SELECT column_name, character_maximum_length AS n FROM information_schema.columns "
            "WHERE table_name = :table AND character_maximum_length IS NOT NULL"
        ),
        {"table": table},
    )
    return {row.column_name: row.n for row in rows}


async def _sutb_fks(db: AsyncSession, table: str) -> set[tuple[str, str, str]]:
    rows = await db.execute(text(_SUTB_FK_SQL), {"table": table})
    return {(row.column_name, row.target, row.delete_rule) for row in rows}


async def _sutb_indexes(db: AsyncSession, table: str) -> set[tuple[bool, tuple[str, ...]]]:
    rows = await db.execute(text(_SUTB_INDEX_SQL), {"table": table})
    return {(row.is_unique, tuple(row.columns)) for row in rows}


async def _sutb_project(db: AsyncSession, label: str = "a") -> dict[str, uuid.UUID]:
    user = User(supabase_user_id=f"sub-{uuid.uuid4()}", email=f"sync-{label}@example.com")
    team = Team(name=f"sync team {label}")
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name=f"sync project {label}")
    db.add(project)
    await db.flush()
    source = Source(project_id=project.id, team_id=team.id, type=SourceType.ONSHAPE, name="CAD")
    db.add(source)
    await db.flush()
    node = GraphEntity(
        project_id=project.id,
        source_id=source.id,
        kind="cad_document",
        domain=Domain.MECHANICAL,
        name="Arm",
        origin="connector",
    )
    sync = Sync(source_id=source.id, project_id=project.id, status=JobStatus.SUCCEEDED)
    db.add_all([node, sync])
    await db.flush()
    return {
        "user": user.id,
        "team": team.id,
        "project": project.id,
        "source": source.id,
        "entity": node.id,
        "sync": sync.id,
    }


def _sutb_unit(ids: dict[str, uuid.UUID], **overrides: Any) -> SourceSyncUnit:
    values: dict[str, Any] = {
        "project_id": ids["project"],
        "team_id": ids["team"],
        "source_id": ids["source"],
        "unit_key": "doc1",
        "policy": "tell_me",
        "last_sync_id": ids["sync"],
        "updated_by": ids["user"],
        **overrides,
    }
    return SourceSyncUnit(**values)


def _sutb_review(ids: dict[str, uuid.UUID], **overrides: Any) -> NodeSyncReview:
    values: dict[str, Any] = {
        "project_id": ids["project"],
        "team_id": ids["team"],
        "source_id": ids["source"],
        "unit_key": "doc1",
        "entity_id": ids["entity"],
        "user_id": ids["user"],
        "state": "queued",
        "base_sync_id": ids["sync"],
        "base_cursor_digest": "d" * 64,
        **overrides,
    }
    return NodeSyncReview(**values)


async def _sutb_count(db: AsyncSession, model: type[Base]) -> int:
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one())


async def _sutb_delete(db: AsyncSession, table: str, row_id: uuid.UUID) -> None:
    # `table` is one of this module's fixed literals; the id is a bound parameter.
    await db.execute(text(f"DELETE FROM {table} WHERE id = :id"), {"id": row_id})
    await db.commit()


async def test_the_unit_table_has_the_columns_keys_and_cascades_of_the_spec(
    db: AsyncSession,
) -> None:
    assert await _sutb_columns(db, UNITS) == _SUTB_UNIT_COLUMNS
    assert await _sutb_lengths(db, UNITS) == _SUTB_LENGTHS[UNITS]
    assert await _sutb_fks(db, UNITS) == _SUTB_UNIT_FKS
    assert await _sutb_indexes(db, UNITS) == {
        (True, ("source_id", "unit_key")),
        (False, ("source_id",)),
    }


async def test_the_review_table_has_the_columns_and_cascades_of_the_spec(
    db: AsyncSession,
) -> None:
    assert await _sutb_columns(db, REVIEWS) == _SUTB_REVIEW_COLUMNS
    assert await _sutb_lengths(db, REVIEWS) == _SUTB_LENGTHS[REVIEWS]
    assert await _sutb_fks(db, REVIEWS) == _SUTB_REVIEW_FKS


async def test_syncs_gains_a_nullable_unit_key_and_a_false_unchanged(db: AsyncSession) -> None:
    columns = await _sutb_columns(db, "syncs")
    assert columns["unit_key"] == ("character varying", "YES")
    assert columns["unchanged"] == ("boolean", "NO")
    assert (await _sutb_lengths(db, "syncs"))["unit_key"] == 64
    ids = await _sutb_project(db)
    await db.commit()
    sync = await db.get(Sync, ids["sync"], populate_existing=True)
    assert sync is not None
    assert (sync.unit_key, sync.unchanged) == (None, False)


async def test_server_defaults_fill_the_whole_source_key_the_verified_flag_and_the_times(
    db: AsyncSession,
) -> None:
    ids = await _sutb_project(db)
    await db.execute(
        text(f"INSERT INTO {UNITS} (id, project_id, team_id, source_id) VALUES (:id, :p, :t, :s)"),
        {"id": uuid.uuid4(), "p": ids["project"], "t": ids["team"], "s": ids["source"]},
    )
    await db.execute(
        text(
            f"INSERT INTO {REVIEWS} (id, project_id, team_id, source_id, unit_key, entity_id, "
            "user_id, state, base_cursor_digest) "
            "VALUES (:id, :p, :t, :s, '', :e, :u, 'queued', 'x')"
        ),
        {
            "id": uuid.uuid4(),
            "p": ids["project"],
            "t": ids["team"],
            "s": ids["source"],
            "e": ids["entity"],
            "u": ids["user"],
        },
    )
    unit = (await db.execute(text(f"SELECT * FROM {UNITS}"))).one()
    review = (await db.execute(text(f"SELECT created_at FROM {REVIEWS}"))).one()
    assert (unit.unit_key, unit.changed_verified, unit.policy, unit.changed_at) == (
        "",
        True,
        None,
        None,
    )
    assert unit.updated_at is not None
    assert review.created_at is not None


async def test_one_source_holds_one_row_per_unit(db: AsyncSession) -> None:
    ids = await _sutb_project(db)
    db.add_all([_sutb_unit(ids), _sutb_unit(ids, unit_key="doc2"), _sutb_unit(ids, unit_key="")])
    await db.commit()
    assert await _sutb_count(db, SourceSyncUnit) == 3

    db.add(_sutb_unit(ids))
    with pytest.raises(Exception, match="(?i)unique"):
        await db.commit()
    await db.rollback()


async def test_deleting_the_project_removes_both_tables_rows(db: AsyncSession) -> None:
    ids = await _sutb_project(db)
    db.add_all([_sutb_unit(ids), _sutb_review(ids)])
    await db.commit()

    await _sutb_delete(db, "projects", ids["project"])

    assert await _sutb_count(db, SourceSyncUnit) == 0
    assert await _sutb_count(db, NodeSyncReview) == 0


async def test_deleting_the_source_removes_both_tables_rows(db: AsyncSession) -> None:
    ids = await _sutb_project(db)
    db.add_all([_sutb_unit(ids), _sutb_review(ids)])
    await db.commit()

    await _sutb_delete(db, "sources", ids["source"])

    assert await _sutb_count(db, SourceSyncUnit) == 0
    assert await _sutb_count(db, NodeSyncReview) == 0


@pytest.mark.parametrize(("table", "key"), [("graph_entity", "entity"), ("users", "user")])
async def test_a_review_goes_with_its_node_and_with_its_reviewer(
    db: AsyncSession, table: str, key: str
) -> None:
    ids = await _sutb_project(db)
    db.add(_sutb_review(ids))
    await db.commit()

    await _sutb_delete(db, table, ids[key])

    assert await _sutb_count(db, NodeSyncReview) == 0


async def test_a_gone_sync_or_policy_setter_leaves_the_unit_with_nulls(db: AsyncSession) -> None:
    ids = await _sutb_project(db)
    db.add(_sutb_unit(ids))
    await db.commit()

    await db.execute(text("DELETE FROM syncs WHERE id = :id"), {"id": ids["sync"]})
    await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ids["user"]})
    await db.commit()

    unit = (await db.execute(select(SourceSyncUnit))).scalar_one()
    await db.refresh(unit)
    assert (unit.last_sync_id, unit.updated_by, unit.policy) == (None, None, "tell_me")


async def _sutb_reads(
    db: AsyncSession, rows: dict[str, uuid.UUID], caller: dict[str, uuid.UUID]
) -> tuple[int, int, bool, bool]:
    """What each production read of these tables answers `caller` about `rows`' source, unit and
    review: the unit rows, the marked units, the open review, the review by id."""
    ctx: Any = SimpleNamespace(**{key: SimpleNamespace(id=caller[key]) for key in _SUTB_CTX})
    source: Any = SimpleNamespace(
        id=rows["source"], project_id=caller["project"], team_id=caller["team"]
    )
    units = await su.unit_rows(db, source)
    marks, _more = await su.marked_units(db, caller["project"], caller["team"])
    subject: Any = SimpleNamespace(source=source, unit_key="doc1")
    open_review = await nss._nss_review(db, ctx, subject)
    try:
        await staged_review._sr_own(db, ctx, rows["review"], with_result=False)
    except APIError:
        return len(units), len(marks), open_review is not None, False
    return len(units), len(marks), open_review is not None, True


async def test_the_production_reads_never_answer_another_teams_rows(db: AsyncSession) -> None:
    """Finding 21: the reads the routes use (`unit_rows`, `marked_units`, a person's open review,
    a review by id), not a WHERE clause the test writes, with one id of another team's."""
    mine, theirs = await _sutb_project(db, "a"), await _sutb_project(db, "b")
    for ids in (mine, theirs):
        review = _sutb_review(ids)
        db.add_all([_sutb_unit(ids, changed_at=utcnow()), review])
        await db.flush()
        ids["review"] = review.id
    await db.commit()

    for ids, other in ((mine, theirs), (theirs, mine)):
        assert await _sutb_reads(db, ids, ids) == (1, 1, True, True)  # the control: its own
        for key in ("team", "project"):
            assert await _sutb_reads(db, ids, {**ids, key: other[key]}) == (0, 0, False, False)


async def test_a_project_delete_leaves_the_other_teams_unit_and_review_rows(
    db: AsyncSession,
) -> None:
    mine = await _sutb_project(db, "a")
    theirs = await _sutb_project(db, "b")
    db.add_all([_sutb_unit(mine), _sutb_review(mine), _sutb_unit(theirs), _sutb_review(theirs)])
    await db.commit()

    await _sutb_delete(db, "projects", mine["project"])
    units = (await db.execute(select(SourceSyncUnit))).scalars().all()
    reviews = (await db.execute(select(NodeSyncReview))).scalars().all()
    assert {row.team_id for row in units} == {theirs["team"]}
    assert {row.team_id for row in reviews} == {theirs["team"]}


async def _sutb_index_map(db: AsyncSession) -> dict[str, tuple[str, ...]]:
    rows = await db.execute(text(_SUTB_INDEX_SQL), {"table": REVIEWS})
    return {row.name: tuple(row.columns) for row in rows}


async def test_every_filter_on_the_review_table_has_its_index(db: AsyncSession) -> None:
    """A23 (c): the purge, a person's review in flight, a review by id and user (the key and the
    person's index), the retention delete, and the source and node cascades; the model says so."""
    assert await _sutb_index_map(db) == _SUTB_REVIEW_INDEXES
    model = {
        ix.name: tuple(col.name for col in ix.columns)
        for ix in Base.metadata.tables[REVIEWS].indexes
    }
    assert model == _SUTB_REVIEW_INDEXES
    predicate = await db.scalar(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = :name"), {"name": _SUTB_KEPT}
    )
    assert str(predicate).endswith("WHERE (result IS NOT NULL)")


async def test_the_hourly_purge_deletes_ended_reviews_older_than_seven_days(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    """A23 (c): applied, failed and expired rows older than 7 days go (their summary with them);
    a younger one stays; a queued or running row past its expires_at ends failed sync_cancelled
    and goes after 7 days; a ready one of any age stays."""
    ids = await _sutb_project(db)
    rows: dict[tuple[str, int], NodeSyncReview] = {}
    for state in ("applied", "failed", "expired", "queued", "running", "ready"):
        for days in (6, 8):
            made = utcnow() - timedelta(days=days)
            expires = made if state in ("queued", "running") else None
            rows[(state, days)] = _sutb_review(
                ids, state=state, created_at=made, expires_at=expires, summary={}
            )
    db.add_all(rows.values())
    await db.commit()
    names = {row.id: key for key, row in rows.items()}

    await staged_review.purge_stored_reviews(async_sessionmaker(engine))

    left = await db.execute(select(NodeSyncReview.id, NodeSyncReview.state, NodeSyncReview.reason))
    ends = {names[row]: (state, reason) for row, state, reason in left.tuples()}
    gone = {("applied", 8), ("failed", 8), ("expired", 8), ("queued", 8), ("running", 8)}
    assert set(ends) == set(rows) - gone
    assert ends[("queued", 6)] == ends[("running", 6)] == ("failed", "sync_cancelled")
    assert ends[("ready", 6)][0] == ends[("ready", 8)][0] == "ready"


async def test_the_purge_passes_over_a_review_a_transaction_holds(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    """A23 (e): a review whose Apply is committing holds its row; the purge skips it (it neither
    waits nor expires it) and takes it once the row is free."""
    ids = await _sutb_project(db)
    late = utcnow() - timedelta(seconds=1)
    review = _sutb_review(ids, state="ready", result={"entities": []}, expires_at=late)
    db.add(review)
    await db.commit()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    held = select(NodeSyncReview.id).where(NodeSyncReview.id == review.id).with_for_update()

    async with maker() as apply, maker() as purge:
        await apply.execute(held)
        purged = await asyncio.wait_for(staged_review.purge_reviews(purge), _SUTB_WAIT)
        await apply.rollback()
    async with maker() as again:
        later = await asyncio.wait_for(staged_review.purge_reviews(again), _SUTB_WAIT)

    assert (purged, later) == (0, 1)


def test_the_metadata_holds_both_tables_so_the_conftest_truncates_them() -> None:
    names = {table.name for table in Base.metadata.sorted_tables}
    assert {UNITS, REVIEWS} <= names


def test_the_revision_hangs_off_the_previous_head_and_is_the_only_head() -> None:
    script = ScriptDirectory(str(API_DIR / "migrations"))
    heads = script.get_heads()
    assert len(heads) == 1  # one head; a later migration of any phase may sit above REVISION
    assert REVISION in {rev.revision for rev in script.walk_revisions(base="base", head=heads[0])}
    revision = script.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == PREVIOUS


def _sutb_seed_sync(db: MigrationDatabase) -> uuid.UUID:
    """A sync row written before the revision, by SQL (the ORM names columns not there yet)."""
    team, project, source, sync = (uuid.uuid4() for _ in range(4))
    db.execute(
        "INSERT INTO teams (id, name, kind, plan_status, settings, created_at, updated_at) "
        "VALUES (:id, 'T', 'collaborative', 'trial', '{}', now(), now())",
        {"id": team},
    )
    db.execute(
        "INSERT INTO projects (id, team_id, name, created_at, updated_at) "
        "VALUES (:id, :t, 'P', now(), now())",
        {"id": project, "t": team},
    )
    db.execute(
        "INSERT INTO sources (id, project_id, team_id, type, name, status, config, cursor, "
        "created_at, updated_at) VALUES (:id, :p, :t, 'github', 'S', 'pending', '{}', '{}', "
        "now(), now())",
        {"id": source, "p": project, "t": team},
    )
    db.execute(
        "INSERT INTO syncs (id, source_id, project_id, trigger, status, entities_created, "
        "entities_updated, relations_created, relations_deleted, errors, created_at) "
        "VALUES (:id, :s, :p, 'manual', 'succeeded', 0, 0, 0, 0, '[]', now())",
        {"id": sync, "s": source, "p": project},
    )
    return sync


def _sutb_tables(db: MigrationDatabase) -> set[str]:
    rows = db.rows(
        f"SELECT relname FROM pg_class WHERE relname IN ('{UNITS}', '{REVIEWS}') AND relkind = 'r'"
    )
    return {row["relname"] for row in rows}


def _sutb_sync_columns(db: MigrationDatabase) -> set[str]:
    rows = db.rows(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'syncs' "
        "AND column_name IN ('unit_key', 'unchanged')"
    )
    return {row["column_name"] for row in rows}


def test_existing_syncs_read_whole_source_and_changed_after_the_upgrade(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(PREVIOUS)
    sync = _sutb_seed_sync(migration_db)
    assert _sutb_sync_columns(migration_db) == set()

    migration_db.upgrade(REVISION)

    rows = migration_db.rows("SELECT id, unit_key, unchanged FROM syncs")
    assert [(row["id"], row["unit_key"], row["unchanged"]) for row in rows] == [(sync, None, False)]


def test_the_downgrade_drops_both_tables_and_both_columns_and_the_upgrade_is_repeatable(
    migration_db: MigrationDatabase,
) -> None:
    migration_db.upgrade(PREVIOUS)
    assert (_sutb_tables(migration_db), _sutb_sync_columns(migration_db)) == (set(), set())

    migration_db.upgrade(REVISION)
    assert _sutb_tables(migration_db) == {UNITS, REVIEWS}
    assert _sutb_sync_columns(migration_db) == {"unit_key", "unchanged"}

    command.downgrade(migration_db.config, PREVIOUS)
    assert (_sutb_tables(migration_db), _sutb_sync_columns(migration_db)) == (set(), set())

    migration_db.upgrade(REVISION)
    assert _sutb_tables(migration_db) == {UNITS, REVIEWS}
    assert _sutb_sync_columns(migration_db) == {"unit_key", "unchanged"}


def _sutb_review_index_names(db: MigrationDatabase) -> set[str]:
    rows = db.rows(
        f"SELECT indexname FROM pg_indexes WHERE tablename = '{REVIEWS}' "
        "AND indexname NOT LIKE '%_pkey'"
    )
    return {row["indexname"] for row in rows}


def test_the_index_revision_hangs_off_the_tables_and_round_trips(
    migration_db: MigrationDatabase,
) -> None:
    revision = ScriptDirectory(str(API_DIR / "migrations")).get_revision(INDEXED)
    assert revision is not None and revision.down_revision == REVISION
    migration_db.upgrade(REVISION)
    assert _sutb_review_index_names(migration_db) == set()

    migration_db.upgrade(INDEXED)
    assert _sutb_review_index_names(migration_db) == set(_SUTB_REVIEW_INDEXES)

    command.downgrade(migration_db.config, REVISION)
    assert _sutb_review_index_names(migration_db) == set()
    migration_db.upgrade(INDEXED)
    assert _sutb_review_index_names(migration_db) == set(_SUTB_REVIEW_INDEXES)
