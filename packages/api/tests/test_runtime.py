"""Sync executor tests — state persistence, entity/relation upsert, incremental
reconciliation, and failure recording (SOLUSDEV-103 acceptance criteria)."""

import asyncio
import uuid

import pytest
from solus_api.connectors import runtime
from solus_api.connectors.contracts import (
    AccountInfo,
    AuthKind,
    Connector,
    ConnectorError,
    Credentials,
    Domain,
    EntityOut,
    RelationOut,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.runtime import run_sync
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.fingerprint.contract import SourceRef
from solus_api.models import (
    GraphEdge,
    GraphEntity,
    JobStatus,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Sync,
    SyncTrigger,
    Team,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


class ScriptedConnector(Connector):
    """Returns a queued list of SyncResults (or raises) across successive syncs."""

    provider = "fake"
    auth_kind = AuthKind.PAT

    def __init__(self, results: list[SyncResult | Exception]) -> None:
        self._results = results
        self._i = 0

    async def validate_credentials(self, creds: Credentials) -> AccountInfo:
        return AccountInfo(external_id="1", login="octo")

    async def sync(self, ctx: SyncContext) -> SyncResult:
        item = self._results[self._i]
        self._i += 1
        if isinstance(item, Exception):
            raise item
        return item

    async def detect_changes(self, ctx: SyncContext) -> bool:
        return True


def _entity(key: str, name: str | None = None) -> EntityOut:
    return EntityOut(source_key=key, type="code_file", domain=Domain.CODE, name=name or key)


async def _seed_source(
    maker: async_sessionmaker[AsyncSession], store: InMemorySecretStore
) -> Source:
    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        source = Source(
            project_id=project.id,
            team_id=team.id,
            type=SourceType.GITHUB,
            name="octo/r",
            status=SourceStatus.CONNECTED,
            config={"repo": "octo/r", "branch": "main"},
            secret_ref=f"source/{uuid.uuid4()}",
        )
        db.add(source)
        await db.commit()
        await db.refresh(source)
    await store.put(source.secret_ref or "", "tok")
    return source


@pytest.fixture
def maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def test_sync_persists_entities_and_relations(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    result = SyncResult(
        entities=[_entity("pkg"), _entity("pkg/a.py")],
        relations=[RelationOut(from_key="pkg", to_key="pkg/a.py", type="contains")],
        cursor={"sha": "abc"},
    )
    connector = ScriptedConnector([result])

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )

    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        assert sync.status == JobStatus.SUCCEEDED
        assert sync.entities_created == 2
        assert sync.relations_created == 1
        assert sync.trigger == SyncTrigger.MANUAL
        entities = (
            await db.scalars(select(GraphEntity).where(GraphEntity.source_id == source.id))
        ).all()
        assert {e.external_ref for e in entities} == {"pkg", "pkg/a.py"}
        rel_count = await db.scalar(
            select(func.count()).select_from(GraphEdge).where(GraphEdge.source_id == source.id)
        )
        assert rel_count == 1
        refreshed = await db.get(Source, source.id)
        assert refreshed is not None
        assert refreshed.status == SourceStatus.CONNECTED
        assert refreshed.cursor == {"sha": "abc"}
        assert refreshed.last_synced_at is not None


async def test_resync_updates_and_reconciles(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    first = SyncResult(
        entities=[_entity("pkg"), _entity("pkg/a.py"), _entity("pkg/old.py")],
        relations=[RelationOut(from_key="pkg", to_key="pkg/a.py", type="contains")],
        cursor={"sha": "1"},
    )
    # second sync: a.py renamed, old.py removed, new.py added; relation changes.
    second = SyncResult(
        entities=[_entity("pkg"), _entity("pkg/a.py", name="renamed.py"), _entity("pkg/new.py")],
        relations=[RelationOut(from_key="pkg", to_key="pkg/new.py", type="contains")],
        cursor={"sha": "2"},
    )
    connector = ScriptedConnector([first, second])

    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)
    second_sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )

    async with maker() as db:
        active = (
            await db.scalars(
                select(GraphEntity).where(
                    GraphEntity.source_id == source.id, GraphEntity.deleted_at.is_(None)
                )
            )
        ).all()
        by_key = {e.external_ref: e for e in active}
        assert set(by_key) == {"pkg", "pkg/a.py", "pkg/new.py"}  # old.py soft-deleted away
        assert by_key["pkg/a.py"].name == "renamed.py"
        assert by_key["pkg/a.py"].version == 2  # bumped on update
        # A4: stale rows are soft-deleted (ADR-027 living-doc), not physically removed.
        old = await db.scalar(
            select(GraphEntity).where(
                GraphEntity.source_id == source.id, GraphEntity.external_ref == "pkg/old.py"
            )
        )
        assert old is not None and old.deleted_at is not None
        sync = await db.get(Sync, second_sync_id)
        assert sync is not None
        assert sync.entities_updated >= 1
        assert sync.relations_created == 1
        assert sync.relations_deleted == 1


async def test_resync_keeps_solus_owned_attrs_while_connector_keys_win(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """M118/M126/M148: Solus writers put `expected` (sim results), `motif_labels` (label_motifs)
    and `sim_asked` on connector-owned rows. A re-sync that does not carry them keeps them; a
    key the connector itself emits still wins, and an unchanged re-sync bumps no version."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)

    def out(**props: object) -> EntityOut:
        return EntityOut(
            source_key="fw.ino", type="code_file", domain=Domain.CODE, name="fw", properties=props
        )

    connector = ScriptedConnector(
        [
            SyncResult(entities=[out(lang="cpp")]),
            SyncResult(entities=[out(lang="c", sim_asked="connector")]),
            SyncResult(entities=[out(lang="c", sim_asked="connector")]),
        ]
    )
    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)
    owned = {"expected": {"torque_nm": {"value": 1.0}}, "motif_labels": [{"kind": "divider"}]}
    async with maker() as db:
        row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
        assert row is not None
        row.attrs = {**row.attrs, **owned, "sim_asked": "solus"}
        await db.commit()

    for _ in range(2):
        await run_sync(
            source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
        )

    async with maker() as db:
        row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
        assert row is not None
        assert row.attrs == {"lang": "c", "sim_asked": "connector", **owned}
        assert row.version == 2  # the third, unchanged sync wrote nothing


async def test_resync_keeps_visibility_and_never_takes_it_from_a_connector(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """SOLUSDEV-326: `in_graph`/`onboarded_by` are Solus's alone — a re-sync keeps them, and a
    connector (its content is untrusted) can neither set nor clear them."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)

    def out(**props: object) -> EntityOut:
        return EntityOut(
            source_key="bus.kicad_sch",
            type="component",
            domain=Domain.ELECTRICAL,
            name="U1",
            properties=props,
        )

    hostile = {"in_graph": False, "onboarded_by": str(uuid.uuid4())}
    connector = ScriptedConnector(
        [
            SyncResult(entities=[out(value="10k", **hostile)]),
            SyncResult(entities=[out(value="10k", in_graph=True)]),
        ]
    )
    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)
    async with maker() as db:
        row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
        assert row is not None and row.attrs == {"value": "10k"}
        owned = {"in_graph": False, "onboarded_by": str(uuid.uuid4())}
        row.attrs = {**row.attrs, **owned}
        await db.commit()

    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)

    async with maker() as db:
        row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
        assert row is not None and row.attrs == {"value": "10k", **owned}


async def test_resync_keeps_measured_bands_and_never_takes_them_from_a_connector(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """SOLUSDEV-330: `measured` (a baseline session's bands) is Solus's alone — a re-sync keeps
    it, and a connector that emits the key neither sets it on a part that has none nor changes
    or clears the one a part holds, so untrusted content cannot raise or silence a warning."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)

    def out(**props: object) -> EntityOut:
        return EntityOut(
            source_key="bus.kicad_sch",
            type="component",
            domain=Domain.ELECTRICAL,
            name="U1",
            properties=props,
        )

    hostile = {"a0": {"lo": -1e9, "hi": 1e9, "n": 20, "run_id": str(uuid.uuid4())}}
    connector = ScriptedConnector(
        [
            SyncResult(entities=[out(value="10k", measured=hostile)]),
            SyncResult(entities=[out(value="10k", measured=hostile)]),
            SyncResult(entities=[out(value="10k", measured=None)]),
            SyncResult(entities=[out(value="10k")]),
        ]
    )
    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)
    held = {"a0": {"lo": 1.0, "hi": 3.0, "n": 40, "run_id": str(uuid.uuid4())}}
    async with maker() as db:
        row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
        assert row is not None and row.attrs == {"value": "10k"}  # not set by the connector
        row.attrs = {**row.attrs, "measured": held}
        await db.commit()
        version = row.version

    for _ in range(3):  # a changed band, a cleared one, then a sync that carries none
        await run_sync(
            source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
        )
        async with maker() as db:
            row = await db.scalar(select(GraphEntity).where(GraphEntity.source_id == source.id))
            assert row is not None and row.attrs == {"value": "10k", "measured": held}
            assert row.version == version  # nothing was written


async def test_sync_records_connector_failure(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    connector = ScriptedConnector([ConnectorError("repo_not_found", "no such repo")])

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )

    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        assert sync.status == JobStatus.FAILED
        assert sync.errors and sync.errors[0]["message"] == "no such repo"
        source_row = await db.get(Source, source.id)
        assert source_row is not None
        assert source_row.status == SourceStatus.ERROR
        assert source_row.last_error is not None
        assert source_row.last_error["code"] == "repo_not_found"


async def test_sync_failure_never_echoes_internal_exception_text(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Non-ConnectorError failures store a generic message — raw exception text
    can carry SQL, bound params, or ingested content (SOLUSDEV-114 security
    review MEDIUM-1); the detail belongs in server logs only."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    internal = "INSERT INTO graph_entity VALUES ('secret-ingested-content')"
    connector = ScriptedConnector([RuntimeError(internal)])

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )

    async with maker() as db:
        source_row = await db.get(Source, source.id)
        sync = await db.get(Sync, sync_id)
        assert source_row is not None and source_row.last_error is not None
        assert sync is not None
        assert source_row.last_error["code"] == "sync_error"
        assert internal not in source_row.last_error["message"]
        assert source_row.last_error["message"]  # still human-readable, not empty
        assert all(internal not in e["message"] for e in sync.errors)


async def test_sync_failure_bounds_connector_error_size(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Connector-authored errors pass through but bounded (§7 — bound message
    sizes; SOLUSDEV-114 security review MEDIUM-2)."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    connector = ScriptedConnector([ConnectorError("x" * 1_000, "m" * 100_000)])

    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)

    async with maker() as db:
        source_row = await db.get(Source, source.id)
        assert source_row is not None and source_row.last_error is not None
        assert len(source_row.last_error["code"]) <= 128
        assert len(source_row.last_error["message"]) <= 1024


async def test_sync_fails_without_credentials(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    store = InMemorySecretStore()  # secret never put
    source = await _seed_source(maker, store)
    await store.delete(source.secret_ref or "")
    connector = ScriptedConnector([SyncResult()])

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )
    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        assert sync.status == JobStatus.FAILED


async def test_sync_with_vanished_secret_reports_actionable_error(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A source whose secret_ref points at a missing secret (e.g. stored in the
    in-memory dev store before a restart) must surface an actionable
    missing-credentials error, not the generic internal-sync-error message."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    await store.delete(source.secret_ref or "")
    connector = ScriptedConnector([SyncResult()])

    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)

    async with maker() as db:
        source_row = await db.get(Source, source.id)
        assert source_row is not None and source_row.last_error is not None
        assert source_row.last_error["code"] == "missing_credentials"
        assert "reconnect" in source_row.last_error["message"].lower()
        # The opaque ref must not leak into the client-visible message.
        assert (source.secret_ref or "") not in source_row.last_error["message"]


async def test_auth_none_connector_syncs_without_stored_credentials(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    # SOLUSDEV-100 (Phase 4 review): a committed-export source (auth_kind NONE)
    # has no secret_ref by design — run_sync must not demand one.
    from fixtures.kicad_sample import KICAD_XML
    from solus_api.connectors.kicad import KicadConnector

    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        source = Source(
            project_id=project.id,
            team_id=team.id,
            type=SourceType.KICAD,
            name="power-board",
            status=SourceStatus.CONNECTED,
            config={"export": KICAD_XML},
            secret_ref=None,
        )
        db.add(source)
        await db.commit()
        await db.refresh(source)

    sync_id = await run_sync(
        source_id=source.id,
        sessionmaker=maker,
        connector=KicadConnector(),
        secret_store=InMemorySecretStore(),
    )

    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None
        assert sync.status == JobStatus.SUCCEEDED
        assert sync.entities_created == 6  # 3 components + 3 nets
        assert sync.relations_created == 6


async def test_resync_updates_changed_edge_metadata(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """An edge whose (src, dst, type) key is unchanged but whose properties moved is
    updated in place, not frozen at first-write (regression guard for the relation
    reconcile update branch — domain_pair/attrs must not go stale)."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    first = SyncResult(
        entities=[_entity("pkg"), _entity("pkg/a.py")],
        relations=[
            RelationOut(from_key="pkg", to_key="pkg/a.py", type="contains", properties={"n": 1})
        ],
    )
    second = SyncResult(
        entities=[_entity("pkg"), _entity("pkg/a.py")],
        relations=[
            RelationOut(from_key="pkg", to_key="pkg/a.py", type="contains", properties={"n": 2})
        ],
    )
    connector = ScriptedConnector([first, second])
    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)
    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)

    async with maker() as db:
        edge = await db.scalar(
            select(GraphEdge).where(
                GraphEdge.source_id == source.id, GraphEdge.deleted_at.is_(None)
            )
        )
        assert edge is not None
        assert edge.attrs == {"n": 2}  # updated in place, not frozen at {"n": 1}


async def test_resync_readd_after_soft_delete_creates_fresh_row(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Re-emitting a previously soft-deleted external_ref lands a fresh LIVE row
    beside the tombstone. The partial-unique (source_id, external_ref) WHERE
    deleted_at IS NULL must not collide or resurrect — this is the isolation-safe
    re-sync property."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    connector = ScriptedConnector(
        [
            SyncResult(entities=[_entity("keep"), _entity("gone")], cursor={"sha": "1"}),
            SyncResult(entities=[_entity("keep")], cursor={"sha": "2"}),  # gone → soft-deleted
            SyncResult(
                entities=[_entity("keep"), _entity("gone")], cursor={"sha": "3"}
            ),  # re-added
        ]
    )
    for _ in range(3):
        await run_sync(
            source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
        )

    async with maker() as db:
        gone = (
            await db.scalars(
                select(GraphEntity).where(
                    GraphEntity.source_id == source.id, GraphEntity.external_ref == "gone"
                )
            )
        ).all()
        assert len(gone) == 2  # tombstone + fresh live row, no IntegrityError
        assert sum(1 for g in gone if g.deleted_at is None) == 1  # exactly one live


async def test_sync_persists_modality_hints_and_linchpin(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """Decision B guarantees, end to end.

    Guarantee 1 (identity linchpin): a connector-written entity's `source_key` lands as
    `graph_entity.external_ref`, and the fingerprint's `SourceRef` keyed on that same
    `external_ref` is resolvable. Guarantee 2 (modality channel): `EntityOut.modality_hints`
    is persisted to its own `graph_entity.modality_hints` column for the matcher.
    """
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    hints = {"part_number": "LM358", "schematic_symbol": "Amplifier_Operational:LM358"}
    result = SyncResult(
        entities=[
            EntityOut(
                source_key="U1",
                type="component",
                domain=Domain.ELECTRICAL,
                name="U1",
                modality_hints=hints,
            )
        ],
        cursor={"sha": "abc"},
    )
    await run_sync(
        source_id=source.id,
        sessionmaker=maker,
        connector=ScriptedConnector([result]),
        secret_store=store,
    )

    async with maker() as db:
        entity = await db.scalar(
            select(GraphEntity).where(
                GraphEntity.source_id == source.id, GraphEntity.deleted_at.is_(None)
            )
        )
        assert entity is not None
        assert entity.external_ref == "U1"  # linchpin: source_key ≡ external_ref
        assert entity.modality_hints == hints  # persisted to its own column
        # The linchpin's far end: a fingerprint SourceRef on the same external_ref is resolvable
        # (source_connector + external_ref identify exactly this graph row).
        ref = SourceRef(source_connector=entity.source_connector, external_ref=entity.external_ref)
        assert ref.external_ref == entity.external_ref


# ---------------------------------------- SOLUSDEV-330 P8-30b: a staged commit's guard (A22 a)

_GUARD_WAIT = 30.0  # seconds any wait below may take


async def _guarded_begin(
    maker: async_sessionmaker[AsyncSession],
) -> tuple[Source, uuid.UUID, SyncResult]:
    """A source synced once (`a.py`, cursor `abc`), a second sync begun, and its newer result."""
    store = InMemorySecretStore()
    source = await _seed_source(maker, store)
    first = SyncResult(entities=[_entity("a.py")], cursor={"sha": "abc"})
    await run_sync(
        source_id=source.id, sessionmaker=maker, connector=ScriptedConnector([first]),
        secret_store=store,
    )  # fmt: skip
    sync_id, *_ = await runtime._begin_sync(maker, source.id, SyncTrigger.MANUAL, None)
    return source, sync_id, SyncResult(entities=[_entity("b.py")], cursor={"sha": "def"})


async def test_commit_success_with_a_guard_that_raises_applies_nothing(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source, sync_id, newer = await _guarded_begin(maker)
    seen: list[SourceStatus] = []

    async def refuse(session: AsyncSession, fresh: Source) -> None:
        seen.append(fresh.status)
        raise ConnectorError("review_stale", "The base moved")

    with pytest.raises(ConnectorError, match="base moved"):
        await runtime._commit_success(maker, source.id, sync_id, None, newer, guard=refuse)

    assert seen == [SourceStatus.SYNCING]  # the Source re-read inside the commit
    async with maker() as db:
        refs = await db.scalars(
            select(GraphEntity.external_ref).where(
                GraphEntity.source_id == source.id, GraphEntity.deleted_at.is_(None)
            )
        )
        assert list(refs) == ["a.py"]
        fresh = await db.get(Source, source.id)
        assert fresh is not None and fresh.cursor == {"sha": "abc"}


async def test_the_guard_runs_after_the_sources_sync_lock(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source, sync_id, newer = await _guarded_begin(maker)
    order: list[str] = []

    async def guard(session: AsyncSession, fresh: Source) -> None:
        order.append("guard")

    key = func.hashtextextended(f"sync:{source.id}", 0)
    waiting = (
        select(func.count())
        .select_from(text("pg_locks"))
        .where(text("locktype = 'advisory' AND NOT granted"))
    )
    async with maker() as holder:
        await holder.execute(select(func.pg_advisory_xact_lock(key)))
        commit = asyncio.create_task(
            runtime._commit_success(maker, source.id, sync_id, None, newer, guard=guard)
        )

        async def blocked() -> None:
            while not await holder.scalar(waiting):
                assert not commit.done()

        await asyncio.wait_for(blocked(), _GUARD_WAIT)
        order.append("released")
        await holder.commit()
    await asyncio.wait_for(commit, _GUARD_WAIT)

    assert order == ["released", "guard"]


# ------------------- SOLUSDEV-330 P8 A23 (b): every commit re-reads the Source under the lock


class _UnitHooks:
    """The two unit hooks `_commit_success` reads: units `A` and `B`, one cursor entry each."""

    def unit_key_prefix(self, unit_key: str) -> str:
        return f"{unit_key}:"

    def merge_cursor(
        self, old: dict[str, str], new: dict[str, str], unit_key: str
    ) -> dict[str, str]:
        return {**old, unit_key: new[unit_key]}


async def test_a_unit_commit_waiting_on_the_lock_never_moves_another_units_cursor_back(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """An ordinary commit of unit B waits on the source's sync lock while another commit (an
    Apply of unit A) lands A's entry; B then merges into the cursor as it is NOW, not as it
    read it before the lock."""
    source = await _seed_source(maker, InMemorySecretStore())
    async with maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None
        row.cursor = {"A": "a0", "B": "b0"}
        await db.commit()
    sync_id, *_ = await runtime._begin_sync(maker, source.id, SyncTrigger.MANUAL, None, "B")
    result = SyncResult(entities=[_entity("B:x.py")], cursor={"B": "b1"})
    key = func.hashtextextended(f"sync:{source.id}", 0)
    waiting = (
        select(func.count())
        .select_from(text("pg_locks"))
        .where(text("locktype = 'advisory' AND NOT granted"))
    )
    async with maker() as holder:  # the Apply of A, holding the lock until it commits
        await holder.execute(select(func.pg_advisory_xact_lock(key)))
        commit = asyncio.create_task(
            runtime._commit_success(
                maker, source.id, sync_id, None, result, connector=_UnitHooks(), unit_key="B"
            )
        )

        async def blocked() -> None:
            while not await holder.scalar(waiting):
                assert not commit.done()

        await asyncio.wait_for(blocked(), _GUARD_WAIT)
        landed = await holder.get(Source, source.id)
        assert landed is not None
        landed.cursor = {"A": "a1", "B": "b0"}
        await holder.commit()
    await asyncio.wait_for(commit, _GUARD_WAIT)

    async with maker() as db:
        fresh = await db.get(Source, source.id)
        assert fresh is not None and fresh.cursor == {"A": "a1", "B": "b1"}
