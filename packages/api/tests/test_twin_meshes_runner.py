"""SOLUSDEV-330 P8-07: one twin mesh job, the in-process runner and the ARQ function (spec 1.12).

A job reads its row, its source and the connector's stored-export hook, and tessellates in the
bounded child: zero connector calls, no connector built, no sync enqueued. The export is untrusted
bytes: size checked before the child starts, each failure mapped to a fixed reason with one log
line naming the row and the exception class, never the content. A hostile export never crashes
the runner. The runner is bounded (512 waiting) and its close cancels the running child.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
import respx
from conftest import requires_occt as _ttmr_occt
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors import step_tessellation, worker
from solus_api.connectors.step_parser import parse_step
from solus_api.connectors.step_tessellation import CadGeometryError
from solus_api.livebench.twin import twin_meshes
from solus_api.models import Artifact, CadTwinMesh, DataEvent
from solus_api.routers import sources as sources_router
from solus_api.services.artifacts import TWIN_MESH_TOOL
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_meshes import _TTM_FP, _ttm_leaf, _ttm_rows, _ttm_world, _TtmWorld

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
_TTMR_REQUIRES_OCCT: pytest.MarkDecorator = _ttmr_occt
_TTMR_FIXTURE: Final = Path(__file__).parent / "fixtures" / "bracket.step"
_TTMR_MARK: Final = "PRIVATE-GEOMETRY-MARK"
_TTMR_LOGGER: Final = "solus.livebench.twin.meshes"
_TTMR_FAILURES: Final = [
    (CadGeometryError(), "too_detailed"),
    (TimeoutError(), "too_detailed"),
    (ValueError("CAD occurrence missing"), "unreadable"),
    (ValueError("CAD tessellation failed or exceeds limits"), "unreadable"),
    (RuntimeError("child crashed"), "unreadable"),
]


def _ttmr_bracket_keys() -> list[str]:
    nodes = parse_step(_TTMR_FIXTURE.read_text()).nodes
    return sorted(node.key for node in nodes if not node.is_assembly)


async def _ttmr_queued(
    db: AsyncSession, keys: list[str], *, element: str = "el", world: _TtmWorld | None = None
) -> tuple[_TtmWorld, uuid.UUID]:
    """A world whose element `element` has one queued mesh row for `keys`."""
    world = world or await _ttm_world(db)
    leaves = [await _ttm_leaf(db, world, element, key) for key in keys]
    done = await twin_meshes.request_meshes(db, world.ctx, [leaf.id for leaf in leaves])
    await db.commit()
    (row_id,) = done.dispatch
    return world, row_id


def _ttmr_hook(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, world: _TtmWorld, export: str | None
) -> list[dict[str, Any]]:
    """The source's connector answers `export` from its stored-export hook; the attrs it was
    asked with are recorded."""
    seen: list[dict[str, Any]] = []
    connector_type = type(app.state.connector_registry.create(world.source.type.value))

    async def stored(self: Any, cache: Any, account_ref: str, attrs: Mapping[str, Any]) -> Any:
        seen.append(dict(attrs))
        return export

    monkeypatch.setattr(connector_type, "stored_export", stored)
    return seen


def _ttmr_tessellation(monkeypatch: pytest.MonkeyPatch, outcome: Any) -> list[list[str]]:
    """`tessellate_isolated` raises `outcome` (an exception) or answers two triangles per key."""
    calls: list[list[str]] = []

    async def fake(content: str, keys: list[str]) -> dict[str, Any]:
        calls.append(list(keys))
        if isinstance(outcome, BaseException):
            raise outcome
        return {key: {"vertices": [0.0] * 18} for key in keys}

    monkeypatch.setattr(step_tessellation, "tessellate_isolated", fake)
    return calls


def _ttmr_spies(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> tuple[list[Any], list[Any]]:
    """Every scoped connector build and every sync enqueue, recorded."""
    builds: list[Any] = []
    syncs: list[Any] = []
    registry = app.state.connector_registry
    real = registry.create_scoped

    def scoped(*args: Any, **kwargs: Any) -> Any:
        builds.append(args)
        return real(*args, **kwargs)

    async def enqueue(*args: Any, **kwargs: Any) -> None:
        syncs.append(args)

    monkeypatch.setattr(registry, "create_scoped", scoped)
    monkeypatch.setattr(sources_router, "enqueue_sync", enqueue)
    return builds, syncs


async def _ttmr_row(db: AsyncSession, world: _TtmWorld, row_id: uuid.UUID) -> CadTwinMesh:
    rows = {row.id: row for row in await _ttm_rows(db, world)}
    return rows[row_id]


def _ttmr_deps(app: FastAPI) -> twin_meshes.MeshJobDeps:
    return twin_meshes.MeshJobDeps.of_app(app.state)


# ----------------------------------------------------------------------------- one job


@_TTMR_REQUIRES_OCCT
async def test_a_stored_export_becomes_one_retained_artifact_with_zero_calls(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = _ttmr_bracket_keys()
    world, row_id = await _ttmr_queued(db, keys)
    seen = _ttmr_hook(app, monkeypatch, world, _TTMR_FIXTURE.read_text())
    builds, syncs = _ttmr_spies(app, monkeypatch)

    async with respx.mock(assert_all_called=False) as router:
        catch_all = router.route().mock(return_value=httpx.Response(599))
        await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)

    assert catch_all.call_count == 0 and builds == [] and syncs == []
    assert seen == [
        {
            "document_id": "doc",
            "element_id": "el",
            "export_revision": "r1",
            "export_fingerprint": _TTM_FP,
        }
    ]
    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.reason) == ("ready", None)
    assert [entry["key"] for entry in row.keys] == keys
    each = [entry["triangles"] for entry in row.keys]
    assert all(isinstance(count, int) and count > 0 for count in each)
    assert row.triangles == sum(each)
    artifact = await db.get(Artifact, row.artifact_id, populate_existing=True)
    assert artifact is not None and artifact.retained
    assert (artifact.source_tool, artifact.project_id) == (TWIN_MESH_TOOL, world.project_id)
    stored = json.loads(await app.state.artifact_store.get(str(artifact.id)))
    assert sorted(stored) == keys
    assert [len(stored[key]["vertices"]) // 9 for key in keys] == each


async def test_an_export_over_8_mib_is_too_large_and_the_child_never_starts(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    _ttmr_hook(app, monkeypatch, world, "x" * (step_tessellation.MAX_BYTES + 1))
    calls = _ttmr_tessellation(monkeypatch, None)

    await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)

    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.reason, row.artifact_id) == ("refused", "too_large", None)
    assert calls == []


async def test_no_stored_export_is_no_stored_geometry(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    _ttmr_hook(app, monkeypatch, world, None)
    calls = _ttmr_tessellation(monkeypatch, None)

    await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)

    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.reason) == ("refused", "no_stored_geometry")
    assert calls == []


@pytest.mark.parametrize(("failure", "reason"), _TTMR_FAILURES)
async def test_each_child_failure_maps_to_its_reason_with_one_log_line(
    app: FastAPI,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: BaseException,
    reason: str,
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    _ttmr_hook(app, monkeypatch, world, f"ISO-10303-21; {_TTMR_MARK}")
    _ttmr_tessellation(monkeypatch, failure)

    with caplog.at_level(logging.INFO, logger=_TTMR_LOGGER):
        await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)

    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.reason, row.artifact_id) == ("refused", reason, None)
    named = [
        record
        for record in caplog.records
        if str(row_id) in record.getMessage() and type(failure).__name__ in record.getMessage()
    ]
    assert len(named) == 1
    assert _TTMR_MARK not in caplog.text


async def test_a_job_for_a_row_no_longer_queued_or_unknown_changes_nothing(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    row = await _ttmr_row(db, world, row_id)
    row.status, row.reason = "refused", "too_large"
    await db.commit()
    seen = _ttmr_hook(app, monkeypatch, world, "ISO-10303-21;")

    await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)
    await twin_meshes.prepare_mesh(_ttmr_deps(app), uuid.UUID(int=99))
    await twin_meshes.prepare_mesh(_ttmr_deps(app), "not-a-uuid")

    assert seen == []
    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.reason) == ("refused", "too_large")


async def test_the_job_end_event_carries_ids_words_and_counts_only(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    world.ctx.user.data_collection_consent = True
    await db.commit()
    _ttmr_hook(app, monkeypatch, world, f"ISO-10303-21; {_TTMR_MARK}")
    _ttmr_tessellation(monkeypatch, None)

    await twin_meshes.prepare_mesh(_ttmr_deps(app), row_id)

    events = list(
        await db.scalars(
            select(DataEvent).where(DataEvent.event_type == "bench.twin_mesh_prepared")
        )
    )
    assert [(event.user_id, event.project_id) for event in events] == [
        (world.ctx.user.id, world.project_id)
    ]
    assert events[0].payload == {
        "mesh_id": str(row_id),
        "status": "ready",
        "reason": None,
        "triangles": 2,
    }


# ------------------------------------------------------------------------------- hostile


@_TTMR_REQUIRES_OCCT
@pytest.mark.parametrize("hostile", ["external_references", "random_text"])
async def test_a_hostile_export_is_refused_without_crashing_the_runner(
    app: FastAPI,
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    hostile: str,
) -> None:
    if hostile == "external_references":
        line = "#1=DOCUMENT_FILE('a','',$,$,'','');\n"
        export = line * (2 * 1024 * 1024 // len(line))
    else:
        export = base64.b64encode(os.urandom(6 * 1024 * 1024)).decode()
    world, row_id = await _ttmr_queued(db, ["k"])
    _ttmr_hook(app, monkeypatch, world, export)
    done = asyncio.Event()
    real = twin_meshes.prepare_mesh

    async def watched(deps: twin_meshes.MeshJobDeps, target: uuid.UUID) -> None:
        await real(deps, target)
        done.set()

    monkeypatch.setattr(twin_meshes, "prepare_mesh", watched)
    jobs = twin_meshes.TwinMeshJobs()
    try:
        assert jobs.submit(_ttmr_deps(app), row_id)
        await asyncio.wait_for(done.wait(), timeout=step_tessellation.TIMEOUT_SECONDS + 20)
        assert jobs.submit(_ttmr_deps(app), uuid.UUID(int=98))  # the runner still takes work
    finally:
        await jobs.aclose()

    row = await _ttmr_row(db, world, row_id)
    assert row.status == "refused" and row.reason in {"unreadable", "too_detailed"}
    assert (await client.get("/healthz")).status_code == 200


# -------------------------------------------------------------------------------- runner


async def test_the_queue_past_512_refuses_a_submit(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = asyncio.Event()

    async def held(deps: twin_meshes.MeshJobDeps, row_id: uuid.UUID) -> None:
        await gate.wait()

    monkeypatch.setattr(twin_meshes, "prepare_mesh", held)
    jobs = twin_meshes.TwinMeshJobs()
    deps = _ttmr_deps(app)
    try:
        accepted = [jobs.submit(deps, uuid.UUID(int=index)) for index in range(512)]
        assert all(accepted)
        assert not jobs.submit(deps, uuid.UUID(int=600))
    finally:
        gate.set()
        await asyncio.wait_for(jobs.aclose(), timeout=10)


class _TtmrChild:
    """A tessellation child that runs until it is killed."""

    def __init__(self) -> None:
        self.returncode: int | None = None
        self.killed = False
        self.started = asyncio.Event()

    async def wait(self) -> int:
        while not self.killed:
            await asyncio.sleep(0.01)
        self.returncode = -9
        return -9

    def kill(self) -> None:
        self.killed = True


async def test_aclose_cancels_the_running_job_and_kills_its_child(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, row_id = await _ttmr_queued(db, ["k"])
    _ttmr_hook(app, monkeypatch, world, "ISO-10303-21;")
    child = _TtmrChild()

    async def launch(*args: Any, **kwargs: Any) -> _TtmrChild:
        child.started.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    jobs = twin_meshes.TwinMeshJobs()
    assert jobs.submit(_ttmr_deps(app), row_id)
    await asyncio.wait_for(child.started.wait(), timeout=10)

    await asyncio.wait_for(jobs.aclose(), timeout=10)

    assert child.killed and child.returncode == -9
    assert not jobs.submit(_ttmr_deps(app), row_id)
    row = await _ttmr_row(db, world, row_id)
    assert (row.status, row.artifact_id) == ("queued", None)


# --------------------------------------------------------------------------------- ARQ


@pytest.mark.parametrize("export", ["ISO-10303-21;", None])
async def test_the_arq_function_gives_the_same_row_states(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, export: str | None
) -> None:
    world, inline = await _ttmr_queued(db, ["k"], element="inline")
    _, queued = await _ttmr_queued(db, ["k"], element="queued", world=world)
    _ttmr_hook(app, monkeypatch, world, export)
    _ttmr_tessellation(monkeypatch, None)
    builds, syncs = _ttmr_spies(app, monkeypatch)
    ctx = {
        "sessionmaker": app.state.sessionmaker,
        "registry": app.state.connector_registry,
        "integration_cache": app.state.integration_cache,
        "artifact_store": app.state.artifact_store,
    }

    await twin_meshes.prepare_mesh(_ttmr_deps(app), inline)
    await worker.twin_mesh_prepare(ctx, str(queued))

    first, second = await _ttmr_row(db, world, inline), await _ttmr_row(db, world, queued)
    states = [(row.status, row.reason, row.triangles, row.keys) for row in (first, second)]
    assert states[0] == states[1]
    assert states[0][0] == ("ready" if export else "refused")
    assert builds == [] and syncs == []
