"""A unit sync applies only under its unit's `external_ref` prefix (SOLUSDEV-330 P8-25, 1.21).

`runtime.apply_sync_result(..., key_prefix=...)` reads, tombstones and reconciles only the rows
under the prefix; every row of another unit stays byte-equal, a result row outside the unit is
refused as one error and never written, and `None` is today's whole-source apply. The scene
refresh (`cad_refresh.prepare`) takes only the unit's scenes, so a scene bound to another
document keeps its refresh state.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import test_scene_cad_refresh as _tsa_cad
from solus_api.connectors.contracts import Domain, EntityOut, RelationOut, SyncResult
from solus_api.connectors.runtime import apply_sync_result
from solus_api.connectors.scoped_apply import OUTSIDE_UNIT_MESSAGE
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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

scene = _tsa_cad.scene  # the CAD scene fixture: a model bound to document `doc`
_tsa_bind: Any = _tsa_cad.bind  # binds that model to the fixture's leaf (an untyped helper)

_TSA_WHOLE = ("A:document", "A:e1:p1", "A:e1:p2", "B:document", "B:e1:p1", "AB:e1:p1")
_TSA_EDGES = (
    ("A:document", "A:e1:p1"),
    ("A:e1:p1", "A:e1:p2"),
    ("B:document", "B:e1:p1"),
    ("AB:e1:p1", "AB:e1:p1"),
)


@pytest.fixture
def maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


def _tsa_entity(key: str, name: str | None = None) -> EntityOut:
    return EntityOut(
        source_key=key,
        type="part",
        domain=Domain.MECHANICAL,
        name=name or key,
        properties={"k": key},
    )


def _tsa_result(
    keys: tuple[str, ...], edges: tuple[tuple[str, str], ...], **names: str
) -> SyncResult:
    return SyncResult(
        entities=[_tsa_entity(key, names.get(key.replace(":", "_"))) for key in keys],
        relations=[RelationOut(from_key=a, to_key=b, type="contains") for a, b in edges],
    )


async def _tsa_seed(maker: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    """A source holding units A, B and AB, applied whole once."""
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
            type=SourceType.ONSHAPE,
            name="cad",
            status=SourceStatus.CONNECTED,
            config={},
        )
        db.add(source)
        await db.flush()
        await apply_sync_result(db, source, _tsa_result(_TSA_WHOLE, _TSA_EDGES))
        await db.commit()
        return source.id


async def _tsa_apply(
    maker: async_sessionmaker[AsyncSession],
    source_id: uuid.UUID,
    result: SyncResult,
    **kwargs: Any,
) -> tuple[Any, list[dict[str, str]]]:
    async with maker() as db:
        source = await db.get(Source, source_id)
        assert source is not None
        counts, errors = await apply_sync_result(db, source, result, **kwargs)
        await db.commit()
        return counts, errors


async def _tsa_rows(
    maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID
) -> dict[str, tuple[Any, ...]]:
    """Every row of the source by ref (live and tombstoned): name, version, attrs, deleted_at."""
    async with maker() as db:
        rows = (
            await db.scalars(select(GraphEntity).where(GraphEntity.source_id == source_id))
        ).all()
        return {
            str(row.external_ref): (row.name, row.version, dict(row.attrs), row.deleted_at)
            for row in rows
        }


async def _tsa_edges(
    maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID
) -> dict[tuple[str, str], tuple[Any, ...]]:
    async with maker() as db:
        refs = {
            row.id: str(row.external_ref)
            for row in (
                await db.scalars(select(GraphEntity).where(GraphEntity.source_id == source_id))
            ).all()
        }
        edges = (await db.scalars(select(GraphEdge).where(GraphEdge.source_id == source_id))).all()
        return {
            (refs[edge.src_id], refs[edge.dst_id]): (dict(edge.attrs), edge.deleted_at)
            for edge in edges
        }


def _tsa_other_units(rows: dict[str, Any]) -> dict[str, Any]:
    return {ref: value for ref, value in rows.items() if not ref.startswith("A:")}


async def test_a_unit_apply_moves_only_its_own_rows(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source_id = await _tsa_seed(maker)
    before = await _tsa_rows(maker, source_id)
    edges_before = await _tsa_edges(maker, source_id)

    counts, errors = await _tsa_apply(
        maker,
        source_id,
        _tsa_result(("A:document", "A:e1:p1"), (("A:document", "A:e1:p1"),), A_e1_p1="renamed"),
        key_prefix="A:",
    )

    after = await _tsa_rows(maker, source_id)
    edges_after = await _tsa_edges(maker, source_id)
    assert errors == []
    assert (counts.entities_updated, counts.entities_deleted, counts.relations_deleted) == (1, 1, 1)
    assert after["A:e1:p1"][:2] == ("renamed", 2)
    assert after["A:e1:p2"][3] is not None  # A's missing row is tombstoned
    assert after["A:document"] == before["A:document"]
    # Every row of B and of AB (whose ref only shares the letter) is byte-equal.
    assert _tsa_other_units(after) == _tsa_other_units(before)
    # A's edge that left the result is tombstoned; B's and AB's are not reconciled at all.
    assert edges_after[("A:e1:p1", "A:e1:p2")][1] is not None
    assert edges_after[("A:document", "A:e1:p1")] == edges_before[("A:document", "A:e1:p1")]
    for edge in (("B:document", "B:e1:p1"), ("AB:e1:p1", "AB:e1:p1")):
        assert edges_after[edge] == edges_before[edge]


async def test_a_unit_apply_refuses_every_row_outside_the_unit(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source_id = await _tsa_seed(maker)
    before = await _tsa_rows(maker, source_id)
    edges_before = await _tsa_edges(maker, source_id)
    result = _tsa_result(
        ("A:document", "A:e1:p1", "A:e1:p2", "B:e1:p9", "B:document", "AB:e1:p1"),
        (
            ("A:document", "A:e1:p1"),
            ("A:e1:p1", "A:e1:p2"),
            ("B:document", "B:e1:p9"),
            ("A:document", "B:document"),
        ),
        B_document="taken over",
    )

    counts, errors = await _tsa_apply(maker, source_id, result, key_prefix="A:")

    assert sorted(errors, key=lambda error: error["item"]) == [
        {"item": item, "message": OUTSIDE_UNIT_MESSAGE}
        for item in sorted(
            (
                "B:e1:p9",
                "B:document",
                "AB:e1:p1",
                "B:document -> B:e1:p9",
                "A:document -> B:document",
            )
        )
    ]
    after = await _tsa_rows(maker, source_id)
    assert "B:e1:p9" not in after
    assert _tsa_other_units(after) == _tsa_other_units(before)
    assert await _tsa_edges(maker, source_id) == edges_before
    assert not counts.changed


async def test_a_prefix_is_matched_literally_never_as_a_pattern(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source_id = await _tsa_seed(maker)
    before = await _tsa_rows(maker, source_id)

    counts, errors = await _tsa_apply(maker, source_id, SyncResult(), key_prefix="A_:")

    assert (counts.entities_deleted, errors) == (0, [])
    assert await _tsa_rows(maker, source_id) == before


@pytest.mark.parametrize("kwargs", [{}, {"key_prefix": None}], ids=["omitted", "none"])
async def test_no_prefix_is_the_whole_source_apply(
    maker: async_sessionmaker[AsyncSession], kwargs: dict[str, Any]
) -> None:
    source_id = await _tsa_seed(maker)

    counts, errors = await _tsa_apply(
        maker, source_id, _tsa_result(("A:document", "B:e1:p9"), ()), **kwargs
    )

    after = await _tsa_rows(maker, source_id)
    assert errors == []
    assert counts.entities_created == 1
    assert counts.entities_deleted == len(_TSA_WHOLE) - 1
    assert after["B:document"][3] is not None
    assert all(value[1] is not None for value in (await _tsa_edges(maker, source_id)).values())


async def test_a_unit_apply_still_takes_the_source_lock(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source_id = await _tsa_seed(maker)
    async with maker() as db:
        source = await db.get(Source, source_id)
        assert source is not None
        await apply_sync_result(db, source, SyncResult(), key_prefix="A:")
        async with maker() as other:
            acquired = await other.scalar(
                select(
                    func.pg_try_advisory_xact_lock(func.hashtextextended(f"sync:{source_id}", 0))
                )
            )
        await db.rollback()
    assert acquired is False


async def _tsa_unit_sync(db: AsyncSession, source: Source, unit_key: str | None) -> Sync:
    sync = Sync(
        source_id=source.id,
        project_id=source.project_id,
        trigger=SyncTrigger.MANUAL,
        status=JobStatus.SUCCEEDED,
        unit_key=unit_key,
    )
    db.add(sync)
    await db.commit()
    return sync


async def _tsa_status(client: Any, headers: dict[str, str], base: str) -> tuple[Any, Any]:
    model = (await client.get(base + "/models", headers=headers)).json()["data"]["models"][0]
    return model["refresh_status"], model["model"]


async def test_a_scene_of_another_document_keeps_its_refresh_state(
    client: Any, alice_headers: dict[str, str], db: AsyncSession, app: Any, scene: Any
) -> None:
    from solus_api.livebench.scene.cad_refresh import complete, prepare

    base, source, _, _, _ = scene
    await _tsa_bind(client, alice_headers, scene)
    before = await _tsa_status(client, alice_headers, base)
    sync = await _tsa_unit_sync(db, source, "other")
    maker = async_sessionmaker(db.bind, expire_on_commit=False)
    async with maker() as session:
        plan = await prepare(session, source.id, unit_key="other")

    assert (plan.models, plan.imports, plan.capture.targets, plan.force) == ([], [], set(), False)
    await complete(maker, app.state.artifact_store, plan, sync.id, None)
    assert before[0] == "queued"
    assert await _tsa_status(client, alice_headers, base) == before


async def test_a_pending_import_of_another_document_waits_for_its_own_sync(
    db: AsyncSession, scene: Any
) -> None:
    from solus_api.livebench.scene.cad_import import IMPORT_KIND
    from solus_api.livebench.scene.cad_refresh import prepare

    _, source, leaf, _, _ = scene
    row = GraphEntity(
        project_id=source.project_id,
        domain=Domain.SIMULATION,
        kind=IMPORT_KIND,
        origin="manual",
        name="Import",
        attrs={
            "source_entity_id": str(leaf.id),
            "cad_source_id": str(source.id),
            "status": "pending",
        },
    )
    db.add(row)
    await db.commit()
    maker = async_sessionmaker(db.bind, expire_on_commit=False)
    plans = {}
    for unit_key in ("other", "doc", None):
        async with maker() as session:
            plans[unit_key] = await prepare(session, source.id, unit_key=unit_key)

    assert (plans["other"].imports, plans["other"].capture.targets) == ([], set())
    for unit_key in ("doc", None):
        assert plans[unit_key].imports == [row.id]
        assert plans[unit_key].capture.targets == {("doc", "element")}


async def test_the_unit_of_a_scene_refreshes_it_against_that_units_sync_only(
    client: Any,
    alice_headers: dict[str, str],
    db: AsyncSession,
    app: Any,
    scene: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.livebench.scene import cad_refresh

    async def parse(*args: Any) -> dict[str, Any]:
        return {"shape": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]}}

    monkeypatch.setattr(cad_refresh, "tessellate_isolated", parse)
    base, source, _, _, _ = scene
    await _tsa_bind(client, alice_headers, scene)
    maker = async_sessionmaker(db.bind, expire_on_commit=False)
    whole = await _tsa_unit_sync(db, source, None)
    async with maker() as session:
        plan = await cad_refresh.prepare(session, source.id, unit_key="doc")
    assert plan.capture.targets == {("doc", "element")} and len(plan.models) == 1
    plan.capture.observe("doc", "element", "r1", "captured")

    # A plan for the unit never completes against another sync's row (here: a whole one).
    await cad_refresh.complete(maker, app.state.artifact_store, plan, whole.id, None)
    assert (await _tsa_status(client, alice_headers, base))[0] == "error"

    unit = await _tsa_unit_sync(db, source, "doc")
    async with maker() as session:
        plan = await cad_refresh.prepare(session, source.id, unit_key="doc")
    plan.capture.observe("doc", "element", "r1", "captured")
    await cad_refresh.complete(maker, app.state.artifact_store, plan, unit.id, None)
    assert (await _tsa_status(client, alice_headers, base))[0] == "current"
