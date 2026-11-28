"""SOLUSDEV-330 P2-08 — P2 server acceptance on a scripted provider: the bench screen's server.

The P1 acceptance's bench (`_LbaBench`: a real `SessionManager` with the real rules, ticked by
the test, a real `RunCaptureManager`, the fake local runner with a drivable tap, the fake arm
plus one lone part Alice keeps out of the graph) under the app's own routes: the part views,
the session read with its links, and the SOL message route. Every SOL turn here goes through
that route with the production runner (`LlmRunner` over the gateway, the route's own registry
and gates) and ONE substitution: the provider adapter is `_BaccModel`, defined here, which
plays each scenario's scripted rounds in process and keeps what each call was sent
(`build_adapter_registry` is forbidden for the module). The notice limits run on a clock the
test moves (`sol_bench_notice._bn_now`), so its 2 s debounce costs no wall time.

Each scenario's scripted calls must equal the gateway's `model call start` lines; one table
prints at the end. Scenario 7 runs on the app's own session manager, because the Hardware
page's connection listens to that one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

import pytest
from fastapi import FastAPI
from fixtures.fake_arm import CHANNELS, DEVICE_REF, PART_NAMES, ROBOT_NAME, FakeArm, seed_fake_arm
from httpx import AsyncClient, Response
from solus_api.agent import prompt
from solus_api.agent.confirmations import ASK_USER_TOOL
from solus_api.agent.modes import ActionMode
from solus_api.agent.runtime import AgentRunContext, LlmRunner
from solus_api.agent.stream import AgentEvent
from solus_api.agent.tools.bench_tool_types import LIST_SESSIONS
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import part_ref
from solus_api.models import (
    ConversationTurn,
    CreditLedger,
    GraphEntity,
    ToolConfirmation,
    TurnRole,
    utcnow,
)
from solus_api.orchestration.providers import ToolUse, Usage
from solus_api.routers import sol_bench_notice
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_detect import DEVICE_REF as DETECT_REF
from test_hardware_detect import _confirm_body, _detect_project, _detect_url
from test_hardware_detect import detect_local as detect_local  # the fixture, for scenario 7
from test_in_graph import _Team, _team
from test_sol import _create_conversation

# Siblings under acceptance/: pytest puts this directory on sys.path; mypy (whose path holds
# tests/, not tests/acceptance/) resolves them through the `acceptance` namespace package.
# `_no_real_provider` is autouse, in this module too.
if TYPE_CHECKING:
    from acceptance.test_bench_tools_acceptance import (
        GATEWAY_LOGGER,
        HZ,
        LONE_NAME,
        LONE_REF,
        START_LINE,
        _lba_lone_part,
        _LbaBench,
        _LbaModel,
        _LbaRound,
    )
    from acceptance.test_sim_acceptance import _HEADER, ReportRow, _fund, _line
    from acceptance.test_sim_acceptance import _no_real_provider as _no_real_provider
else:
    from test_bench_tools_acceptance import (
        GATEWAY_LOGGER,
        HZ,
        LONE_NAME,
        LONE_REF,
        START_LINE,
        _lba_lone_part,
        _LbaBench,
        _LbaModel,
        _LbaRound,
    )
    from test_sim_acceptance import _HEADER, ReportRow, _fund, _line
    from test_sim_acceptance import _no_real_provider as _no_real_provider

_BACC_UNITS: Final = dict(CHANNELS)
_BACC_BLOCK: Final = re.compile(r"kind=bench>>>\n(.*)\n")
_BACC_STRAY: Final = "usb:STRAY-0001"
_BACC_NOT_HERE: Final = {
    "error": {"code": "validation_error", "message": "That is not on your bench.", "details": []}
}
_BACC_ASK: Final = {
    "kind": "offer",
    "title": "Record a session?",
    "body": "A recording gives this part a reference.",
    "primary": "Record",
    "secondary": "Not now",
}
_BACC_REPORT: list[ReportRow] = []


@pytest.fixture(scope="session", autouse=True)
def _bacc_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None or not _BACC_REPORT:
        return
    for line in ("", "P2-08 bench screen acceptance", _HEADER, *map(_line, _BACC_REPORT)):
        reporter.write_line(line)


# ----------------------------------------------------------------------- the scripted model


class _BaccModel(_LbaModel):
    """The route's provider adapter: `_LbaModel`'s rounds, and the text of every call kept
    (the query and each turn), so a test reads the block the model was given."""

    def __init__(self, offered: Mapping[str, str]) -> None:
        super().__init__((), offered)
        self.sent: list[str] = []

    def script(self, *rounds: _LbaRound) -> None:
        self.rounds.extend(rounds)

    async def stream(
        self, model_name: str, query: str, **kwargs: Any
    ) -> AsyncIterator[str | ToolUse | Usage]:
        conversation = kwargs.get("conversation")
        turns = conversation.messages if conversation is not None else ()
        self.sent.append("\n".join([query, *(turn.text or "" for turn in turns)]))
        async for item in super().stream(model_name, query, **kwargs):
            yield item


class _BaccRunner:
    """The production runner, each run context kept: what the route decided for the turn."""

    def __init__(self, inner: LlmRunner) -> None:
        self.inner = inner
        self.contexts: list[AgentRunContext] = []

    async def run(self, ctx: AgentRunContext) -> AsyncIterator[AgentEvent]:
        self.contexts.append(ctx)
        async for event in self.inner.run(ctx):
            yield event


def _bacc_block(sent: str) -> dict[str, Any] | None:
    """The `kind=bench` data block in what one model call was sent, parsed; None without one."""
    found = _BACC_BLOCK.search(sent)
    return None if found is None else dict(json.loads(found.group(1)))


def _bacc_calm(n: int, count: int, **values: float) -> list[dict[str, float]]:
    """`count` rows of part n's five channels inside every fake limit; `values` replace some."""
    calm = {"position": 5.0, "commanded_position": 5.0, "current": 0.3, "temperature": 30.0}
    row = {f"servo{n}.{q}": v for q, v in {**calm, "voltage": 7.4, **values}.items()}
    return [dict(row) for _ in range(count)]


def _bacc_units(values: Mapping[str, float]) -> dict[str, str]:
    quantity = {name: name.rsplit(".", 1)[-1] for name in values}
    return {name: _BACC_UNITS[q] for name, q in quantity.items() if q in _BACC_UNITS}


# ------------------------------------------------------------------------------- the world


class _BaccWorld:
    """One project's bench for Alice (who onboards) and Bob (a teammate), with a conversation
    each, the routes, and the scripted provider behind the SOL message route."""

    def __init__(
        self,
        bench: _LbaBench,
        client: AsyncClient,
        headers: Mapping[str, dict[str, str]],
        clock: list[float],
    ) -> None:
        self.bench, self.client, self.headers, self.clock = bench, client, headers, clock
        offered = prompt.provider_tool_names(tuple(bench.registry(bench.alice).list()))
        self.model = _BaccModel({**offered, ASK_USER_TOOL: ASK_USER_TOOL})
        self.runner = _BaccRunner(LlmRunner(adapters=self.model.adapters()))
        bench.app.state.agent_runner = self.runner
        self.chats: dict[str, str] = {}
        self.arm: FakeArm | None = None
        self.lone = uuid.uuid4()

    @property
    def team(self) -> _Team:
        return self.bench.team

    @property
    def parts(self) -> tuple[uuid.UUID, ...]:
        assert self.arm is not None
        return tuple(self.arm.parts)

    def url(self, *parts: str) -> str:
        return str(self.team.url("bench", *parts))

    def starts(self) -> int:
        records = self.bench.caplog.records
        return sum(1 for r in records if r.getMessage().startswith(START_LINE))

    async def start(self, body: dict[str, Any], who: str = "alice") -> uuid.UUID:
        """`POST /bench/sessions`: the session id, its tap kept for `send`."""
        opened = await self.client.post(self.url("sessions"), json=body, headers=self.headers[who])
        assert opened.status_code == 201, opened.text
        session_id = uuid.UUID(opened.json()["data"]["id"])
        self.bench.conns[session_id] = self.bench.local.conns[-1]
        return session_id

    async def start_arm(self) -> uuid.UUID:
        assert self.arm is not None
        config = {"provider": "robot", "robot_entity_id": str(self.arm.robot)}
        return await self.start({"mode": "real", "config": config})

    async def stop(self, session_id: uuid.UUID) -> dict[str, Any]:
        stopped = await self.client.post(
            self.url("sessions", str(session_id), "stop"), headers=self.headers["alice"]
        )
        assert stopped.status_code == 200, stopped.text
        return dict(stopped.json()["data"])

    async def send(
        self,
        session_id: uuid.UUID,
        device_id: str,
        rows: Sequence[Mapping[str, float]],
        seq: Sequence[int] | None = None,
    ) -> None:
        """One packet a row through the session's tap, `HZ` apart in event time, never before
        the last packet and never before now; `seq` numbers them when given."""
        start = max(self.bench.cursor, utcnow())
        for index, values in enumerate(rows):
            packet = TelemetryPacket(
                device_id=device_id,
                timestamp=start + timedelta(seconds=index / HZ),
                values=dict(values),
                units=_bacc_units(values),
                seq=None if seq is None else seq[index],
            )
            await self.bench.conns[session_id].tap(packet)
        self.bench.cursor = start + timedelta(seconds=len(rows) / HZ)

    async def session(self, session_id: uuid.UUID, who: str = "alice") -> dict[str, Any]:
        read = await self.client.get(
            self.url("sessions", str(session_id)), headers=self.headers[who]
        )
        assert read.status_code == 200, read.text
        return dict(read.json()["data"])

    async def part_views(self, who: str = "alice", *roots: uuid.UUID) -> Response:
        params: list[tuple[str, str | int | float | bool | None]] = [
            ("root_id", str(root)) for root in roots
        ]
        return await self.client.get(
            self.url("part-views"), params=params, headers=self.headers[who]
        )

    async def rows(self, who: str = "alice", *roots: uuid.UUID) -> dict[str, dict[str, Any]]:
        """The part-view rows `who` reads, by entity id."""
        read = await self.part_views(who, *roots)
        assert read.status_code == 200, read.text
        return {row["entity_id"]: row for row in read.json()["data"]["parts"]}

    def messages(self, who: str) -> str:
        return str(self.team.url("sol", "conversations", self.chats[who], "messages"))

    async def say(self, who: str = "alice", /, **body: Any) -> Response:
        """A turn `who` typed (`content` unless the body says otherwise), in their conversation."""
        sent = {"content": "Walk me through the bench.", **body}
        return await self.client.post(self.messages(who), json=sent, headers=self.headers[who])

    async def notice(self, event: str, ref: uuid.UUID, who: str = "alice") -> Response:
        """One bench notice; the notice clock then moves past the 2 s debounce window."""
        body = {"notice": {"kind": "bench", "event": event, "ref": str(ref)}}
        told = await self.client.post(self.messages(who), json=body, headers=self.headers[who])
        self.clock[0] += 3.0
        return told

    async def solus_turns(self) -> list[ConversationTurn]:
        async with self.bench.maker() as db:
            rows = await db.scalars(
                select(ConversationTurn)
                .where(ConversationTurn.role == TurnRole.USER)
                .order_by(ConversationTurn.created_at)
            )
            return [row for row in rows if (row.attrs or {}).get("authored_by") == "solus"]

    async def finish(self, name: str, note: str = "") -> None:
        bench = self.bench
        scripted = self.model.calls + bench.narrator_model.calls + bench.summary_model.calls
        async with bench.maker() as db:
            ledger = await db.scalar(select(func.count()).select_from(CreditLedger))
            cards = await db.scalar(select(func.count()).select_from(ToolConfirmation))
        seconds = time.perf_counter() - bench.started
        row = ReportRow(name, scripted, self.starts(), int(ledger or 0), int(cards or 0), seconds)
        row.note = note
        assert row.real == 0, row  # every model call was a scripted one
        _BACC_REPORT.append(row)


@pytest.fixture
async def bacc(
    app: FastAPI,
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_BaccWorld]:
    """The team, the arm, the lone part, a conversation each, both funded; the notice limits'
    tables empty and on a clock the test moves (`_BaccWorld.notice` moves it)."""
    clock = [3_600_000.0]
    monkeypatch.setattr(sol_bench_notice, "_bn_now", lambda: clock[0])
    for table in ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings"):
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    team = await _team(client, alice_headers, bob_headers)
    arm = await seed_fake_arm(db, team.project_id, user_id=team.alice_id)
    await db.commit()
    world = _BaccWorld(
        _LbaBench(app, team, caplog), client, {"alice": alice_headers, "bob": bob_headers}, clock
    )
    world.arm, world.lone = arm, await _lba_lone_part(db, team)
    for who, user in (("alice", world.bench.alice), ("bob", world.bench.bob)):
        await _fund(world.bench.maker, user)
        chat = await _create_conversation(client, world.headers[who], team.project)
        world.chats[who] = str(chat["id"])
    try:
        yield world
    finally:
        await world.bench.narrator.aclose()
        await world.bench.captures.aclose()
        await world.bench.manager.aclose_all()


async def _bacc_streaming_arm(bacc: _BaccWorld, count: int = 20) -> uuid.UUID:
    """Alice's session on the arm, every part streaming calm rows, judged once."""
    session_id = await bacc.start_arm()
    for n in range(1, len(bacc.parts) + 1):
        await bacc.send(session_id, part_ref(DEVICE_REF, str(n)), _bacc_calm(n, count))
    await bacc.bench.judge(session_id)
    return session_id


# ============================================================================== scenario 1


async def test_scenario_1_part_views_fill_a_bench(bacc: _BaccWorld) -> None:
    session_id = await _bacc_streaming_arm(bacc)

    rows = await bacc.rows()

    arm = [rows[str(part)] for part in bacc.parts]
    connected = {"kind": "connected", "at": None, "session_id": str(session_id)}
    assert [row["status"] for row in arm] == [connected] * len(PART_NAMES)
    assert [row["name"] for row in arm] == list(PART_NAMES)
    for n, row in enumerate(arm, start=1):
        live = [(c["name"], c["unit"], c["declared"]) for c in row["channels"] if c["live"]]
        assert live == [(f"servo{n}.{q}", unit, True) for q, unit in CHANNELS], row["channels"]
        stated = {(bound["quantity"], bound["slot"], bound["source"]) for bound in row["limits"]}
        assert ("current", "limit", "config") in stated, row["limits"]
        assert row["robot_name"] == ROBOT_NAME
    lone = rows[str(bacc.lone)]
    assert lone["status"] == {"kind": "not_connected", "at": None, "session_id": None}
    assert [(c["name"], c["unit"], c["live"]) for c in lone["channels"]] == [
        (f"lone.{q}", unit, False) for q, unit in CHANNELS
    ]
    await bacc.finish("1 part views", "6 parts connected, live channels; lone not_connected")


# ============================================================================== scenario 2


async def test_scenario_2_a_session_lists_its_links_and_counts_a_seq_gap(
    bacc: _BaccWorld,
) -> None:
    session_id = await bacc.start_arm()
    device = part_ref(DEVICE_REF, "1")
    await bacc.send(session_id, device, _bacc_calm(1, 10), seq=range(1, 11))
    # The rate counts whole seconds only: wait for the one the packets arrived in to end.
    await asyncio.sleep(1.0 - time.monotonic() % 1.0 + 0.02)

    (steady,) = (await bacc.session(session_id))["links"]
    await bacc.send(session_id, device, _bacc_calm(1, 1), seq=[14])
    (gapped,) = (await bacc.session(session_id))["links"]

    assert (steady["source"], steady["device_ref"], steady["carrier"]) == (
        DEVICE_REF,
        DEVICE_REF,
        "serial",
    )
    assert (steady["packets"], steady["dropped"], steady["status"]) == (10, 0, "connected")
    assert (steady["rate_hz"], steady["resolved"]) == (10 / 5.0, True)
    assert (gapped["packets"], gapped["dropped"]) == (11, 3)
    assert gapped["lost_pct"] == round(100 * 3 / (3 + 11), 2)
    await bacc.finish("2 links", "1 link, serial, dropped 0; a gap of 3 seq reads dropped 3")


# ============================================================================== scenario 3


async def test_scenario_3_a_bench_turn_sees_the_bench(bacc: _BaccWorld) -> None:
    session_id = await bacc.start_arm()
    await bacc.send(session_id, part_ref(DEVICE_REF, "3"), _bacc_calm(3, 30, current=2.4))
    raised = await bacc.bench.judge(session_id)
    assert raised, "the arm raised no finding"

    bench_turn = await bacc.say(surface="bench")
    with_block = bacc.model.sent[-1]
    plain_turn = await bacc.say()
    without = bacc.model.sent[-1]

    assert (bench_turn.status_code, plain_turn.status_code) == (200, 200), bench_turn.text
    block = _bacc_block(with_block)
    assert block is not None and _bacc_block(without) is None
    (session,) = block["sessions"]
    assert (session["id"], session["subject_name"], session["mine"]) == (
        str(session_id),
        ROBOT_NAME,
        True,
    )
    assert PART_NAMES[2] in [part["name"] for part in session["parts"]]
    assert {finding["id"] for finding in block["findings"]} & {str(f) for f in raised}
    assert bacc.runner.contexts[0].bench is not None and bacc.runner.contexts[1].bench is None
    await bacc.finish("3 bench turn", "surface bench: block with session, parts, finding")


# ============================================================================== scenario 4


async def test_scenario_4_sol_speaks_first_and_every_call_is_counted(bacc: _BaccWorld) -> None:
    session_id = await bacc.start_arm()
    servo3 = bacc.parts[2]
    await bacc.send(session_id, part_ref(DEVICE_REF, "3"), _bacc_calm(3, 5))
    bacc.model.script([(LIST_SESSIONS, {})])  # round 1 reads the bench, round 2 answers

    before = (bacc.model.calls, bacc.starts())
    first = await bacc.notice("added", servo3)
    after_first = (bacc.model.calls, bacc.starts())
    ledger = bacc.bench.manager.model_calls(bacc.team.project_id, session_id)
    rest = [(await bacc.notice("added", servo3)).status_code for _ in range(5)]
    before_seventh = (bacc.model.calls, bacc.starts())
    seventh = await bacc.notice("added", servo3)

    assert first.status_code == 200, first.text
    assert (after_first[0] - before[0], after_first[1] - before[1]) == (2, 2)
    assert ledger.get("notice") == 2, ledger
    assert rest == [200] * 5
    assert seventh.status_code == 409 and seventh.json()["error"]["code"] == "notice_capped"
    assert (bacc.model.calls, bacc.starts()) == before_seventh  # no model call
    turns = await bacc.solus_turns()
    words = f'Solus put this on the Live Bench: the part "{PART_NAMES[2]}".'
    assert [turn.content for turn in turns] == [words] * 6
    assert bacc.bench.manager.model_calls(bacc.team.project_id, session_id)["notice"] == 7
    await bacc.finish("4 notice and ledger", "added: 2 calls, ledger 2; 6 pass, 7th capped")


# ============================================================================== scenario 5


async def _bacc_hidden_bench(bacc: _BaccWorld) -> tuple[uuid.UUID, uuid.UUID]:
    """Alice streams her hidden lone part on a session of its own, and the arm with one board
    that resolves to nothing on another."""
    lone_body = {"mode": "real", "config": {"provider": "parts", "part_ids": [str(bacc.lone)]}}
    lone = await bacc.start(lone_body)
    await bacc.send(lone, LONE_REF, [{"lone.position": 5.0}])
    arm = await bacc.start_arm()
    await bacc.send(arm, part_ref(DEVICE_REF, "1"), _bacc_calm(1, 3))
    await bacc.send(arm, _BACC_STRAY, [{"stray.level": 1.0}] * 3)
    return lone, arm


async def test_scenario_5_hidden_hardware_shows_nothing_to_a_teammate(bacc: _BaccWorld) -> None:
    lone_session, arm_session = await _bacc_hidden_bench(bacc)

    views = await bacc.part_views("bob")
    by_root = await bacc.part_views("bob", bacc.lone)
    bob_turn = await bacc.say("bob", surface="bench")
    bob_sent = bacc.model.sent[-1]
    refused = await bacc.notice("added", bacc.lone, "bob")
    unknown = await bacc.notice("added", uuid.uuid4(), "bob")
    hers = await bacc.session(arm_session)
    theirs = await bacc.session(arm_session, "bob")

    assert views.status_code == by_root.status_code == bob_turn.status_code == 200
    assert str(bacc.lone) not in {row["entity_id"] for row in views.json()["data"]["parts"]}
    assert by_root.json()["data"]["parts"] == []
    block = _bacc_block(bob_sent)
    assert block is not None
    assert [(s["id"], s["mine"]) for s in block["sessions"]] == [(str(arm_session), False)]
    for secret in (LONE_NAME, str(bacc.lone), str(lone_session)):
        assert secret not in views.text + by_root.text + bob_sent, secret
    assert (refused.status_code, unknown.status_code) == (422, 422)
    assert refused.json() == unknown.json() == _BACC_NOT_HERE
    assert LONE_NAME not in refused.text
    assert {link["source"] for link in hers["links"]} == {DEVICE_REF, _BACC_STRAY}
    assert [(link["source"], link["resolved"]) for link in theirs["links"]] == [(DEVICE_REF, True)]
    await bacc.finish("5 hidden hardware", "teammate: no row, no block entry, same 422, no link")


# ============================================================================== scenario 6


def _bacc_channels(row: Mapping[str, Any]) -> list[tuple[Any, ...]]:
    keys = ("name", "unit", "display", "range", "declared", "live")
    return [tuple(channel[key] for key in keys) for channel in row["channels"]]


async def test_scenario_6_a_sim_session_connects_the_parts_it_resolves(bacc: _BaccWorld) -> None:
    servo3 = bacc.parts[2]
    async with bacc.bench.maker() as db:
        row = await db.get(GraphEntity, servo3)
        assert row is not None
        row.attrs = {**row.attrs, "sim_aliases": [{"provider": "mujoco", "device_id": "j3"}]}
        await db.commit()
    real = await bacc.start_arm()
    await bacc.send(real, part_ref(DEVICE_REF, "3"), _bacc_calm(3, 20))
    await bacc.bench.judge(real)
    on_real = (await bacc.rows())[str(servo3)]
    await bacc.stop(real)

    sim = await bacc.start({"mode": "sim", "config": {"provider": "mujoco", "scene_name": "arm"}})
    await bacc.send(sim, "j3", _bacc_calm(3, 20))
    await bacc.bench.judge(sim)
    rows = await bacc.rows()

    on_sim = rows[str(servo3)]
    assert on_sim["status"] == {"kind": "connected", "at": None, "session_id": str(sim)}
    assert on_real["status"]["session_id"] == str(real)
    assert _bacc_channels(on_sim) == _bacc_channels(on_real)
    assert sum(channel["live"] for channel in on_sim["channels"]) == len(CHANNELS)
    assert "j3" in on_sim["device_keys"]
    others = [rows[str(part)]["status"]["kind"] for part in bacc.parts if part != servo3]
    assert set(others) == {"not_connected"}
    await bacc.finish("6 sim session", "servo3 connected on the sim session, same channels")


# ============================================================================== scenario 7


async def _bacc_kinds(
    client: AsyncClient, url: str, headers: dict[str, str], parts: Sequence[str]
) -> list[dict[str, Any]]:
    read = await client.get(url, headers=headers)
    assert read.status_code == 200, read.text
    rows = {row["entity_id"]: row for row in read.json()["data"]["parts"]}
    return [rows[part]["status"] for part in parts]


async def _bacc_connection(app: FastAPI, robot_id: uuid.UUID) -> dict[str, Any]:
    async with app.state.sessionmaker() as db:
        robot = await db.get(GraphEntity, robot_id, populate_existing=True)
        assert robot is not None
        return dict(robot.attrs.get("connection") or {})


async def test_scenario_7_taking_the_last_part_off_stops_a_hardware_page_connection(
    app: FastAPI,
    client: AsyncClient,
    alice_headers: dict[str, str],
    detect_local: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """On the app's own session manager, which the Hardware page's connection listens to."""
    caplog.set_level(logging.INFO, logger=GATEWAY_LOGGER)
    started = time.perf_counter()
    project, _ = await _detect_project(client, alice_headers)
    confirm = _detect_url(project, "detected", DETECT_REF, "confirm")
    confirmed = await client.post(
        confirm, headers=alice_headers, json=_confirm_body(start_session=True)
    )
    assert confirmed.status_code == 201, confirmed.text
    robot_id = uuid.UUID(confirmed.json()["data"]["robot"]["id"])
    await app.state.hardware_connections.drain()
    bench = f"/api/v1/projects/{project}/bench"
    (held,) = (await client.get(f"{bench}/sessions", headers=alice_headers)).json()["data"]
    views = f"{bench}/part-views?root_id={robot_id}"
    listed = (await client.get(views, headers=alice_headers)).json()["data"]["parts"]
    parts = [row["entity_id"] for row in listed]

    before = await _bacc_kinds(client, views, alice_headers, parts)
    stopped = await client.post(f"{bench}/sessions/{held['id']}/stop", headers=alice_headers)
    await app.state.hardware_connections.drain()
    connection = await _bacc_connection(app, robot_id)
    after = await _bacc_kinds(client, views, alice_headers, parts)
    config = {"provider": "robot", "robot_entity_id": str(robot_id)}
    restarted = await client.post(
        f"{bench}/sessions", json={"mode": "real", "config": config}, headers=alice_headers
    )
    assert restarted.status_code == 201, restarted.text
    again = restarted.json()["data"]["id"]
    sample = {"shoulder_pan.position": 1.0}
    await detect_local.conns[-1].tap(
        TelemetryPacket(device_id=f"{DETECT_REF}/1", timestamp=utcnow(), values=sample)
    )
    resumed = await _bacc_kinds(client, views, alice_headers, parts)

    assert held["started_via"] == "hardware" and len(parts) == 2
    assert {status["kind"] for status in before} == {"connected"}
    assert stopped.status_code == 200 and stopped.json()["data"]["status"] == "ended"
    assert (connection["status"], connection["session_id"]) == ("disconnected", None)
    assert {status["kind"] for status in after} == {"not_connected"}
    assert resumed[0] == {"kind": "connected", "at": None, "session_id": again}
    await app.state.bench_sessions.aclose_all()
    starts = sum(1 for r in caplog.records if r.getMessage().startswith(START_LINE))
    seconds = time.perf_counter() - started
    note = "hardware session stopped; parts not_connected; a new start works"
    _BACC_REPORT.append(ReportRow("7 last part off", 0, starts, 0, 0, seconds, note))
    assert starts == 0


# ============================================================================== scenario 8


async def test_scenario_8_an_offer_under_a_message_is_a_card(bacc: _BaccWorld) -> None:
    build: dict[str, Any] = {"surface": "bench", "action_mode": "do", "force_confirmation": True}
    bacc.model.script([(ASK_USER_TOOL, _BACC_ASK)], ["I asked."])

    asked = await bacc.say(**build)
    opened = await bacc.client.get(
        bacc.team.url("sol", "cards", "open"), headers=bacc.headers["alice"]
    )
    card = opened.json()["data"]["card"]
    answer = {"question_id": card["confirmation_id"], "choice": 0}
    answered = await bacc.say(**{**build, "content": None, "answer": answer})

    assert asked.status_code == opened.status_code == 200, asked.text
    assert answered.status_code == 200, answered.text
    assert (card["tool"], card["conversation_id"]) == (ASK_USER_TOOL, bacc.chats["alice"])
    assert (card["card"]["primary"], card["card"]["secondary"]) == ("Record", "Not now")
    first, second = bacc.runner.contexts
    for ctx in (first, second):
        assert (ctx.action_mode, ctx.force_confirmation) == (ActionMode.DO, True)
        assert ctx.bench is not None and ctx.on_model_call is None
    assert second.prompt.startswith("Chose"), second.prompt
    async with bacc.bench.maker() as db:
        stored = await db.get(ToolConfirmation, uuid.UUID(card["confirmation_id"]))
    assert stored is not None and stored.tool == ASK_USER_TOOL
    await bacc.finish("8 offer card", "ask_user card listed; answer runs do + confirmation")
