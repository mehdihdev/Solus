"""Bounds, scope and resolution of the board services (SOLUSDEV-326 P9 review fixes, lane B)."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.interfaces import GraphContext
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import resolve_scope
from solus_api.hardware import board_design as bd
from solus_api.hardware import boards as boards_module
from solus_api.hardware import inspections
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.inspections import match_board
from solus_api.models import Domain, GraphEdge, GraphEntity
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_board_match import _runner_hearing
from test_hardware_board_writes import ROLES, run, seeded_team
from test_hardware_boards import (
    FIRMWARE,
    FIXED,
    REF,
    FakeSources,
    Seeded,
    _findings,
    add_board_part,
    seed_board,
    service,
)
from test_hardware_detect import _wire_proposal
from test_in_graph import _Team, _team

TOO_LARGE = "This schematic is too large to read here."


async def _extra(
    db: AsyncSession, seeded: Seeded, name: str, nets: list[str], **attrs: Any
) -> GraphEntity:
    """One more component in the seeded design, linked to the named nets."""
    part = GraphEntity(
        project_id=seeded.team.project_id,
        source_id=seeded.source.id,
        kind=kinds.COMPONENT,
        domain=Domain.ELECTRICAL,
        origin="connector",
        name=name,
        attrs={"value": "x", **attrs},
    )
    db.add(part)
    await db.flush()
    db.add_all(
        GraphEdge(
            project_id=seeded.team.project_id,
            source_id=seeded.source.id,
            src_id=part.id,
            dst_id=seeded.ids[f"net:{net}"],
            relation_type="connected_to",
            domain_pair="electrical<->electrical",
            attrs={"pins": ["1"]},
        )
        for net in nets
    )
    await db.commit()
    return part


def _count_analyses(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = bd.analyse

    def counting(graph: Any, deadline: float | None = None) -> Any:
        calls.append(1)
        return real(graph, deadline)

    monkeypatch.setattr(bd, "analyse", counting)
    return calls


async def _scope(db: AsyncSession, team: _Team) -> Any:
    return await resolve_scope(db, team.project_id, team.alice_id)


async def test_a_design_past_the_link_cap_is_refused_and_the_edges_query_is_limited(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    monkeypatch.setattr(bd, "MAX_DESIGN_EDGES", 10)
    sql: list[str] = []
    engine = db.bind.sync_engine

    def listener(*args: Any) -> None:
        sql.append(str(args[2]))

    event.listen(engine, "before_cursor_execute", listener)
    try:
        with pytest.raises(APIError) as refused:
            await (await service(db, team, team.alice_id)).pin_map(seeded.mcu)
    finally:
        event.remove(engine, "before_cursor_execute", listener)

    assert (refused.value.status_code, refused.value.message) == (422, TOO_LARGE)
    edge_reads = [s for s in sql if "FROM graph_edge" in s]
    assert edge_reads and all("LIMIT" in s for s in edge_reads)


async def test_a_slow_analysis_is_a_503_in_words(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    monkeypatch.setattr(boards_module, "ANALYSIS_TIMEOUT_S", 0.05)
    monkeypatch.setattr(bd, "analyse", lambda graph, deadline=None: time.sleep(0.4))

    with pytest.raises(APIError) as refused:
        await (await service(db, team, team.alice_id)).pin_map(seeded.mcu)

    assert (refused.value.status_code, refused.value.message) == (
        503,
        "Reading this schematic took too long.",
    )


async def test_a_dense_design_answers_within_a_bound(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    for i in range(250):
        await _extra(db, seeded, f"X{i}", ["ISENSE", "ENC_A"])
    start = time.perf_counter()

    found = await (await service(db, team, team.alice_id)).pin_map(None)

    assert found["boards"] and time.perf_counter() - start < 5.0


async def test_each_read_analyses_the_design_once(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    part = await add_board_part(db, seeded)
    calls = _count_analyses(monkeypatch)
    boards = await service(db, team, team.alice_id)

    await boards.pin_map(seeded.mcu)
    await boards.board(part.id)
    await boards.firmware_check(seeded.mcu, REF, FakeSources())

    assert len(calls) == 3


async def test_add_board_analyses_once_and_scopes_roles_to_the_chosen_chip(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    other = await _extra(db, seeded, "U9", [], libsource="MCU_ST:STM32F4", value="STM32F405")
    calls = _count_analyses(monkeypatch)

    lone = await run(db, team, team.alice_id, other.id)
    assert lone.value["planned"] == [] and len(calls) == 1
    full = await run(db, team, team.alice_id, seeded.mcu)

    assert {p["role"] for p in full.value["planned"]} == ROLES and len(calls) == 2


async def test_a_check_on_a_design_the_caller_cannot_see_raises_no_project_finding(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db, hidden=True)
    part = await add_board_part(db, seeded, in_graph=False, onboarded_by=str(team.alice_id))

    check = await (await service(db, team, team.alice_id)).firmware_check(
        seeded.mcu, REF, FakeSources()
    )

    assert len(check["mismatches"]) == 1
    assert await _findings(db) == []
    await db.refresh(part)
    assert len(part.attrs["firmware_check"]["mismatches"]) == 1


async def test_a_hidden_design_on_a_shared_board_part_stores_counts_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """Security confirm NEW-1: the design is kept out but the board part is in the graph, so a
    teammate's board panel reads the stored check: it carries no mismatch rows."""
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db, hidden=True)
    part = await add_board_part(db, seeded)  # in the graph: every member reads its attrs

    check = await (await service(db, team, team.alice_id)).firmware_check(
        seeded.mcu, REF, FakeSources()
    )

    assert len(check["mismatches"]) == 1  # the caller still gets the answer
    assert await _findings(db) == []
    await db.refresh(part)
    stored = part.attrs["firmware_check"]
    assert stored["mismatches"] == [] and stored["checked"] >= 1


async def test_a_changed_wrong_value_resolves_the_old_finding_and_raises_the_new(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    boards = await service(db, team, team.alice_id)

    await boards.firmware_check(seeded.mcu, REF, FakeSources())
    await boards.firmware_check(seeded.mcu, REF, FakeSources(FIRMWARE.replace(b"PB1", b"PB2")))

    by_code = {f.attrs["evidence"]["code"]: f.attrs["status"] for f in await _findings(db)}
    assert by_code == {"PB1": "resolved", "PB2": "open"}


async def test_checking_file_b_does_not_resolve_a_mismatch_from_file_a(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    boards = await service(db, team, team.alice_id)
    await boards.firmware_check(seeded.mcu, REF, FakeSources())

    clean = await boards.firmware_check(seeded.mcu, f"source:{uuid.uuid4()}", FakeSources(FIXED))

    assert clean["mismatches"] == []
    (finding,) = await _findings(db)
    assert finding.attrs["status"] == "open"
    await boards.firmware_check(seeded.mcu, REF, FakeSources(FIXED))
    assert (await _findings(db))[0].attrs["status"] == "resolved"


async def test_a_clean_gain_on_one_net_does_not_resolve_a_mismatch_on_another(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team, seeded = await seeded_team(client, alice_headers, bob_headers, db)
    await _extra(db, seeded, "A1", ["ENC_A"], Gain="20")
    boards = await service(db, team, team.alice_id)
    both = FIXED.replace(b"ISENSE_GAIN = 20.0f", b"ISENSE_GAIN = 25.0f") + (
        b"\nconst float ENC_A_GAIN = 20.0f;\n"
    )

    first = await boards.firmware_check(seeded.mcu, REF, FakeSources(both))
    assert [(m["kind"], m["net"]) for m in first["mismatches"]] == [("gain", "ISENSE")]
    only_enc = await boards.firmware_check(
        seeded.mcu, REF, FakeSources(b"const float ENC_A_GAIN = 20.0f;\n")
    )

    assert [c["ok"] for c in only_enc["checked"]] == [True]
    (finding,) = await _findings(db)
    assert finding.attrs["status"] == "open"


async def test_a_chip_family_is_filtered_in_sql_before_the_limit(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    for name in ("A1", "A2", "A3"):
        await _extra(db, seeded, name, [], libsource="MCU_Other:Chip", value="o")
    monkeypatch.setattr(inspections, "MAX_DESIGNS", 2)

    found = await inspections._designs_of_family(db, await _scope(db, team), "STM32")

    assert [c.id for c in found] == [seeded.mcu]


async def test_percent_and_underscore_in_a_family_token_are_literal(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)
    scope = await _scope(db, team)

    assert await inspections._designs_of_family(db, scope, "S%") == []
    assert await inspections._designs_of_family(db, scope, "ST_32") == []


async def test_an_unreadable_device_list_makes_the_match_ambiguous(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await seed_board(db, team)
    runner = _runner_hearing()

    def broken() -> Any:
        raise OSError("no list")

    runner.detect_devices = broken  # type: ignore[method-assign]
    proposal = ProposalOut.model_validate({**_wire_proposal(), "headline": "an STM32"})

    _, match, candidates = await match_board(db, runner, proposal, team.project_id, team.alice_id)

    assert match is None and candidates == 2


async def test_present_device_refs_survives_a_detection_error() -> None:
    class Broken:
        def detect_devices(self) -> Any:
            raise OSError("no list")

    assert await boards_module.present_device_refs(Broken()) == frozenset()


# ------------------------------------------------------------------ round 2: bounded executor


def _team_uuid(team: _Team) -> uuid.UUID:
    return uuid.UUID(team.team)


async def test_slow_analyses_never_starve_the_default_executor(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    release = threading.Event()
    seen: list[str] = []

    def slow(graph: Any, deadline: float | None = None) -> Any:
        seen.append(threading.current_thread().name)
        release.wait(2)
        raise bd.AnalysisTimeout

    monkeypatch.setattr(bd, "analyse", slow)
    running = asyncio.create_task((await service(db, team, team.alice_id)).pin_map(seeded.mcu))
    await asyncio.sleep(0.1)

    await asyncio.wait_for(asyncio.to_thread(lambda: None), 1)
    release.set()
    with pytest.raises(APIError) as refused:
        await running

    assert refused.value.status_code == 503
    assert seen and all(n.startswith("board-analysis") for n in seen)


async def test_a_second_analysis_for_the_same_team_is_a_429(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    release = threading.Event()
    real = bd.analyse

    def slow(graph: Any, deadline: float | None = None) -> Any:
        release.wait(2)
        return real(graph, deadline)

    monkeypatch.setattr(bd, "analyse", slow)
    first = asyncio.create_task((await service(db, team, team.alice_id)).pin_map(seeded.mcu))
    await asyncio.sleep(0.1)

    with pytest.raises(APIError) as refused:
        await boards_module._within_limits(lambda deadline: None, _team_uuid(team))
    release.set()
    await first

    assert (refused.value.status_code, refused.value.message) == (
        429,
        "Solus is already reading a schematic: try again in a moment.",
    )
    assert await boards_module._within_limits(lambda deadline: 1, _team_uuid(team)) == 1


async def test_at_most_two_analyses_run_at_once() -> None:
    release = threading.Event()
    held = [
        asyncio.create_task(
            boards_module._within_limits(lambda deadline: release.wait(2), uuid.uuid4())
        )
        for _ in range(2)
    ]
    await asyncio.sleep(0.1)

    with pytest.raises(APIError) as refused:
        await boards_module._within_limits(lambda deadline: None, uuid.uuid4())
    release.set()
    await asyncio.gather(*held)

    assert refused.value.status_code == 429


async def test_a_timed_out_analysis_thread_ends_by_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(boards_module, "ANALYSIS_TIMEOUT_S", 0.2)
    finished: list[float] = []

    def spin(deadline: float) -> None:
        d = bd.analyse(GraphContext(entities=[], edges=[]), deadline)
        try:
            while True:
                d.check()
        finally:
            finished.append(time.monotonic())

    start = time.monotonic()
    with pytest.raises(APIError) as refused:
        await boards_module._within_limits(spin, uuid.uuid4())
    await asyncio.sleep(0.2)

    assert refused.value.status_code == 503
    assert finished and finished[0] - start < 0.2 + 0.3


async def test_a_busy_team_is_refused_before_its_design_is_loaded(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    """Security confirm NEW-2: the 429 comes before the design's entities are queried."""
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    queried: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        if "graph_edges" in statement:
            queried.append(statement)

    engine = db.bind.sync_engine  # type: ignore[union-attr]
    boards_module._READING.add(_team_uuid(team))
    event.listen(engine, "before_cursor_execute", count)
    try:
        with pytest.raises(APIError) as refused:
            await (await service(db, team, team.alice_id)).load(seeded.mcu)
    finally:
        event.remove(engine, "before_cursor_execute", count)
        boards_module._READING.discard(_team_uuid(team))
    assert refused.value.status_code == 429
    assert queried == []  # the design's links were never read


async def test_a_hidden_design_stores_no_mismatch_details(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security confirm NEW-1: with any part kept out, the stored check (which a teammate's board
    panel reads) carries the counts only, never the mismatch rows."""
    team = await _team(client, alice_headers, bob_headers)
    svc = await service(db, team, team.alice_id)
    stored: list[Any] = []

    async def keep(mcu_id: uuid.UUID, check: Any, seen: bool) -> None:
        stored.append((check, seen))

    async def quiet(check: Any) -> None:
        return None

    monkeypatch.setattr(svc, "_store", keep)
    monkeypatch.setattr(svc, "_emit", quiet)
    monkeypatch.setattr(
        boards_module.BoardService, "_seen_by_all", staticmethod(lambda f, c: False)
    )
    mismatch = {
        "kind": "gain",
        "code": 10.0,
        "schematic": 20.0,
        "net": "ISENSE",
        "file": "a",
        "line": 1,
    }
    check = {"checked": [mismatch], "mismatches": [mismatch], "unknown": []}
    chip = SimpleNamespace(id=uuid.uuid4())
    found = boards_module.Loaded(chip, GraphContext(entities=[], edges=[]), None, None)  # type: ignore[arg-type]

    await svc._record(found, check, set())

    assert stored == [(check, False)]  # _store strips the rows when the board part is in the graph


async def test_a_design_past_the_entity_cap_is_refused_not_read_cut_short(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A design cut short would compare a partial schematic (false mismatches): refused instead."""
    team = await _team(client, alice_headers, bob_headers)
    seeded = await seed_board(db, team)
    monkeypatch.setattr(boards_module, "MAX_DESIGN_ENTITIES", 5)  # the fixture has 35

    with pytest.raises(APIError) as refused:
        await (await service(db, team, team.alice_id)).pin_map(seeded.mcu)

    assert (refused.value.status_code, refused.value.message) == (422, TOO_LARGE)
