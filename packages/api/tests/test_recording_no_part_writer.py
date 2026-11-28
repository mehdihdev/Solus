"""SOLUSDEV-330 P6-20: the RUNTIME proof that a recording writes no part (P6 spec 1.12, 1.14).

The user's rule: "The import path has no part writer, and a test proves it." The static half is
`test_recording_part_writer_ratchet.py` (the call graph from the import's entry points); this is
the runtime half. A committed fixture goes through the upload route, the real converter child,
the filing and the offline judging, while a `before_flush` listener on every ORM session (and a
`do_orm_execute` listener for bulk statements) watches for a new, dirty or deleted row of the part
kinds. Before and after, every row of those kinds (id, version, name, external_ref, attrs,
deleted_at) and the project's edge count are read: they are identical.

The listener is shown to be live: it sees the run and the findings being written, and a part
write made under it is caught. No model is reachable (`build_adapter_registry` fails the test);
the usage ledger holds no row. Each scenario prints what it saw and the model calls by purpose.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.config import Settings
from solus_api.models import CreditLedger, GraphEdge, GraphEntity
from solus_api.orchestration import gateway
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import ORMExecuteState, Session, UOWTransaction
from test_bounded_sqlite import _TBS_RECURSIVE_VIEW, _TBS_TOPICS, _tbs_make
from test_in_graph import _Team, _team
from test_intake_route import _tir_consent, _tir_post, _tir_read, _tir_spool
from test_recording_judge import _trj_parts

#: the kinds a recording may never create or change (the card's list, and the part's config row)
TRNPW_PART_KINDS: Final = (
    "part",
    "component",
    "cad_part",
    "assembly",
    "physical_robot",
    "ros_topic",
    "ros_node",
    "hardware_config",
)
_TRNPW_FIXTURES: Final = Path(__file__).parent / "fixtures" / "recordings"
_TRNPW_WAIT_S: Final = 180.0
_TRNPW_REPORT: list[str] = []
type TrnpwSnapshot = tuple[dict[uuid.UUID, tuple[Any, ...]], int]


@pytest.fixture(scope="session", autouse=True)
def _trnpw_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and _TRNPW_REPORT:
        for line in ("", "P6-20 no part writer (runtime)", *_TRNPW_REPORT):
            reporter.write_line(line)


@pytest.fixture(autouse=True)
def _trnpw_no_real_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway call without `adapters=` would build the real registry: forbidden here."""

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a real provider adapter was built")

    monkeypatch.setattr(gateway, "build_adapter_registry", forbidden)


@dataclass
class TrnpwWatch:
    """What every ORM session flushed or bulk-executed while the watch was armed: the kinds of
    graph rows by state, and each part-kind row touched (state, kind, id)."""

    flushes: int = 0
    seen: Counter[tuple[str, str]] = field(default_factory=Counter)
    touched: list[tuple[str, str, str]] = field(default_factory=list)
    bulk: list[str] = field(default_factory=list)

    def flushed(self, session: Session, _context: UOWTransaction, _instances: Any) -> None:
        self.flushes += 1
        for state, rows in (("new", session.new), ("dirty", session.dirty)):
            for row in rows:
                if state == "new" or session.is_modified(row):
                    self._saw(state, row)
        for row in session.deleted:
            self._saw("deleted", row)

    def _saw(self, state: str, row: object) -> None:
        if not isinstance(row, GraphEntity):
            return
        self.seen[state, str(row.kind)] += 1
        if row.kind in TRNPW_PART_KINDS:
            self.touched.append((state, str(row.kind), str(row.id)))

    def executed(self, state: ORMExecuteState) -> None:
        """An ORM bulk UPDATE or DELETE of graph rows bypasses the flush: each is kept."""
        if not (state.is_update or state.is_delete):
            return
        mapper = state.bind_mapper
        if mapper is not None and mapper.class_ is GraphEntity:
            self.bulk.append(str(state.statement).split(" WHERE ")[0])


@contextlib.contextmanager
def trnpw_watching() -> Iterator[TrnpwWatch]:
    """Arm the two listeners on every ORM session of the process; disarmed on exit."""
    watch = TrnpwWatch()
    event.listen(Session, "before_flush", watch.flushed)
    event.listen(Session, "do_orm_execute", watch.executed)
    try:
        yield watch
    finally:
        event.remove(Session, "do_orm_execute", watch.executed)
        event.remove(Session, "before_flush", watch.flushed)


async def trnpw_snapshot(
    maker: async_sessionmaker[AsyncSession], project_id: uuid.UUID
) -> TrnpwSnapshot:
    """Every row of the part kinds (live or deleted) and the project's count of edges that do
    not start at a finding (a finding's `observed` edges are its own: `trnpw_finding_edges`)."""
    async with maker() as db:
        rows = await db.execute(
            select(
                GraphEntity.id, GraphEntity.kind, GraphEntity.version, GraphEntity.name,
                GraphEntity.external_ref, GraphEntity.attrs, GraphEntity.deleted_at,
            ).where(
                GraphEntity.project_id == project_id, GraphEntity.kind.in_(TRNPW_PART_KINDS)
            )
        )  # fmt: skip
        findings = select(GraphEntity.id).where(GraphEntity.kind == "finding")
        edges = await db.scalar(
            select(func.count())
            .select_from(GraphEdge)
            .where(GraphEdge.project_id == project_id, GraphEdge.src_id.not_in(findings))
        )
    return {row[0]: tuple(row[1:]) for row in rows.tuples()}, int(edges or 0)


async def trnpw_finding_edges(
    maker: async_sessionmaker[AsyncSession], project_id: uuid.UUID
) -> list[tuple[str, bool]]:
    """Each edge that starts at a finding: its relation and whether the finding is recorded."""
    async with maker() as db:
        rows = await db.execute(
            select(GraphEdge.relation_type, GraphEntity.attrs)
            .join(GraphEntity, GraphEntity.id == GraphEdge.src_id)
            .where(GraphEdge.project_id == project_id, GraphEntity.kind == "finding")
        )
        return [
            (str(relation), (attrs.get("evidence") or {}).get("recorded") is True)
            for relation, attrs in rows.tuples()
        ]


async def trnpw_purposes(maker: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """The gateway's usage rows by purpose."""
    async with maker() as db:
        rows = await db.scalars(select(CreditLedger.attrs))
        return dict(Counter(str(a["purpose"]) for a in rows if a and "purpose" in a))


async def trnpw_ended(
    client: AsyncClient, team: _Team, headers: dict[str, str], import_id: str,
    seconds: float = _TRNPW_WAIT_S,
) -> dict[str, Any]:  # fmt: skip
    """The job read until it is `done` or `failed`, within `seconds`."""
    async with asyncio.timeout(seconds):
        while True:
            answer = await _tir_read(client, team, headers, import_id)
            assert answer.status_code == 200, answer.text
            data: dict[str, Any] = answer.json()["data"]
            if data["state"] in ("done", "failed"):
                return data
            await asyncio.sleep(0.05)


async def trnpw_spool_empty(app: FastAPI, seconds: float = 30.0) -> None:
    """The import spool holds no `.part`, `.bag`, `.work` or `.out` entry (waited for)."""
    spool = _tir_spool(app)
    async with asyncio.timeout(seconds):
        while spool.exists() and any(True for _ in spool.iterdir()):
            await asyncio.sleep(0.05)


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"bench_recording_import_spool_dir": tmp_path / "imports"})


@pytest.fixture(autouse=True)
async def _trnpw_closed(app: FastAPI) -> AsyncIterator[None]:
    yield
    await app.state.bench_recordings.aclose()


@dataclass(frozen=True)
class _TrnpwWorld:
    maker: async_sessionmaker[AsyncSession]
    team: _Team
    arm: uuid.UUID
    camera: uuid.UUID


@pytest.fixture
async def world(
    client: AsyncClient, engine: AsyncEngine, alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> _TrnpwWorld:  # fmt: skip
    """Alice's project: the arm robot with its joint part (`/joint_states/arm`) and the camera
    part answering `/camera/image_raw` by its `ros2` alias, a 25 % brightness limit on it."""
    team = await _team(client, alice_headers, bob_headers)
    await _tir_consent(client, alice_headers)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        _, arm, camera = await _trj_parts(db, team, 25.0)
    return _TrnpwWorld(maker, team, arm, camera)


async def _trnpw_upload(
    app: FastAPI, client: AsyncClient, world: _TrnpwWorld, headers: dict[str, str],
    body: bytes, name: str,
) -> dict[str, Any]:  # fmt: skip
    answer = await _tir_post(client, world.team, headers, body, name=name)
    assert answer.status_code == 202, answer.text
    job = await trnpw_ended(client, world.team, headers, answer.json()["data"]["import_id"])
    await trnpw_spool_empty(app)
    return job


@pytest.mark.parametrize("fixture", ["bench_sqlite.db3", "bench_mcap_zstd.mcap"])
async def test_an_upload_converted_filed_and_judged_writes_no_part_row(
    app: FastAPI, client: AsyncClient, world: _TrnpwWorld, alice_headers: dict[str, str],
    fixture: str,
) -> None:  # fmt: skip
    before = await trnpw_snapshot(world.maker, world.team.project_id)
    body = (_TRNPW_FIXTURES / fixture).read_bytes()
    with trnpw_watching() as watch:
        job = await _trnpw_upload(app, client, world, alice_headers, body, fixture)
    assert job["state"] == "done", job
    assert watch.touched == [] and watch.bulk == [], (watch.touched, watch.bulk)
    # the watch was live: it saw the run record and the camera's findings being written
    assert watch.seen["new", "bench_run"] == 1 and watch.seen["new", "finding"] >= 2, watch.seen
    assert await trnpw_snapshot(world.maker, world.team.project_id) == before
    observed = await trnpw_finding_edges(world.maker, world.team.project_id)
    assert observed and set(observed) == {("observed", True)}  # the findings' own edges only
    purposes = await trnpw_purposes(world.maker)
    assert purposes == {}
    written = sorted(f"{state} {kind} x{n}" for (state, kind), n in watch.seen.items())
    _TRNPW_REPORT.append(
        f"  {fixture:<22} {watch.flushes} flushes, graph rows {written}; part rows touched 0; "
        f"{len(observed)} observed edges of recorded findings; model calls by purpose {purposes}"
    )


async def test_a_refused_file_writes_no_part_row_either(
    app: FastAPI, client: AsyncClient, world: _TrnpwWorld, alice_headers: dict[str, str],
    tmp_path: Path,
) -> None:  # fmt: skip
    before = await trnpw_snapshot(world.maker, world.team.project_id)
    body = _tbs_make(tmp_path, _TBS_TOPICS, _TBS_RECURSIVE_VIEW).read_bytes()
    with trnpw_watching() as watch:
        job = await _trnpw_upload(app, client, world, alice_headers, body, "view.db3")
    assert (job["state"], job["run_id"]) == ("failed", None), job
    assert watch.touched == [] and watch.bulk == [] and watch.seen["new", "bench_run"] == 0
    assert await trnpw_snapshot(world.maker, world.team.project_id) == before
    assert await trnpw_purposes(world.maker) == {}
    _TRNPW_REPORT.append(
        f"  {'a recursive view .db3':<22} {job['reason']}; part rows touched 0; "
        "model calls by purpose {}"
    )


async def test_the_watch_catches_a_part_write_made_under_it(world: _TrnpwWorld) -> None:
    """The proof is not vacuous: a part's attrs changed under the watch is seen as dirty."""
    with trnpw_watching() as watch:
        async with world.maker() as db:
            part = await db.get(GraphEntity, world.camera)
            assert part is not None
            part.attrs = {**part.attrs, "touched": True}
            await db.commit()
    assert watch.touched == [("dirty", "part", str(world.camera))]
