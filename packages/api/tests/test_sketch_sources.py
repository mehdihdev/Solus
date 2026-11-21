"""SOLUSDEV-326 P5-T11: the member's own workspace sketches as inspection evidence
(`hardware/sketch_sources.py`).

A sketch entity of a LOCAL source the member linked is read through that member's companion
(`machine.read_code_file`) and handed to the local runner beside their authorized sources, where
the print-order parser names a line stream's channels. Only the member's own connected sources in
this project are read; a sketch the companion cannot read skips only itself; at most 32 are read.
The companion is a fake: no file and no device is opened.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.tools.shapes import ToolError, ToolErrorCode, ToolResult
from solus_api.agent.tools.tool import ToolException
from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
from solus_api.graph import kinds
from solus_api.hardware import sketch_sources
from solus_api.hardware.inspections import InspectionStore, inspect_device
from solus_api.hardware.sketch_sources import (
    MAX_SKETCH_BYTES,
    MAX_SKETCHES,
    workspace_sketch_sources,
)
from solus_api.models import Domain, GraphEntity, Source, SourceStatus, SourceType, utcnow
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_detect import DEVICE_REF
from test_hardware_onboarding import _Local
from test_hardware_onboarding import private_home as private_home
from test_in_graph import _Team, _team
from test_local_acquire import MACHINE, _session

READ = "machine.read_code_file"
SKETCH = (
    "void setup() { Serial.begin(115200); }\n"
    "void loop() { Serial.print(ax); Serial.print(','); Serial.println(ay); delay(20); }\n"
)
CAP = 262_144


class Companion:
    """The member's companion as the bridge reaches it: the files it would answer, and every
    path it was asked for."""

    def __init__(self, files: dict[str, Any] | None = None) -> None:
        self.files: dict[str, Any] = dict(files or {})
        self.asked: list[str] = []

    async def dispatch(
        self, session: BridgeSession, name: str, args: dict[str, Any], **kwargs: Any
    ) -> ToolResult:
        assert name == READ and kwargs == {"call_cap_bytes": CAP}
        path = args["path"]
        self.asked.append(path)
        answer = self.files.get(path)
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            return ToolResult.failure("c", ToolError(code=ToolErrorCode.NOT_FOUND, message="gone"))
        value = answer if isinstance(answer, dict) else {"content": answer}
        return ToolResult.success("c", {"path": path, "encoding": "utf-8", **value})


@pytest.fixture
def companion(monkeypatch: pytest.MonkeyPatch) -> Companion:
    fake = Companion()
    monkeypatch.setattr(sketch_sources, "dispatch", fake.dispatch)
    return fake


def online(
    team: _Team, user: uuid.UUID, *, tools: tuple[str, ...] = (READ,), machine: str = MACHINE
) -> InMemoryBridgeSessionRegistry:
    """A bridge registry where `user`'s companion is connected for the team's project."""
    bridge = InMemoryBridgeSessionRegistry()
    scope = (user, uuid.UUID(team.team), team.project_id)
    bridge.bind(_session([], scope, tools=tools, machine=machine))
    return bridge


async def linked(
    db: AsyncSession,
    team: _Team,
    user: uuid.UUID,
    *paths: str,
    project: uuid.UUID | None = None,
    status: SourceStatus = SourceStatus.CONNECTED,
    kind: str = kinds.ARDUINO_SKETCH,
    deleted: bool = False,
) -> list[GraphEntity]:
    """A LOCAL source `user` linked from MACHINE, with one sketch entity per path."""
    source = Source(
        project_id=project or team.project_id,
        team_id=uuid.UUID(team.team),
        type=SourceType.LOCAL,
        name="workspace",
        status=status,
        created_by=user,
        config={"machine_id": MACHINE, "user_id": str(user)},
    )
    db.add(source)
    await db.flush()
    entities = [
        GraphEntity(
            project_id=source.project_id,
            source_id=source.id,
            kind=kind,
            domain=Domain.CODE,
            name=path.rsplit("/", 1)[-1],
            attrs={"path": path.rpartition("/")[0] or ".", "sketch_file": path},
            deleted_at=utcnow() if deleted else None,
        )
        for path in paths
    ]
    db.add_all(entities)
    await db.commit()
    return entities


async def read(
    db: AsyncSession, team: _Team, user: uuid.UUID, bridge: Any, **scope: Any
) -> list[dict[str, Any]]:
    project: uuid.UUID = scope.get("project_id", team.project_id)
    return await workspace_sketch_sources(
        db,
        bridge,
        project_id=project,
        user_id=user,
        team_id=uuid.UUID(team.team),
        call_cap_bytes=CAP,
    )


def _bob(team: _Team) -> uuid.UUID:
    return uuid.UUID(team.bob["id"])


async def test_only_the_members_own_connected_local_sketches_are_read(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
) -> None:
    from conftest import create_project

    team = await _team(client, alice_headers, bob_headers)
    other = uuid.UUID((await create_project(client, alice_headers, team.team))["id"])
    await linked(db, team, team.alice_id, "rover/rover.ino")
    await linked(db, team, _bob(team), "bobs/bobs.ino")
    await linked(db, team, team.alice_id, "elsewhere/elsewhere.ino", project=other)
    await linked(db, team, team.alice_id, "gone/gone.ino", deleted=True)
    await linked(db, team, team.alice_id, "off/off.ino", status=SourceStatus.DISCONNECTED)
    await linked(db, team, team.alice_id, "lib/module.py", kind=kinds.CODE_MODULE)
    companion.files = {
        path: SKETCH
        for path in (
            "rover/rover.ino",
            "bobs/bobs.ino",
            "elsewhere/elsewhere.ino",
            "gone/gone.ino",
            "off/off.ino",
            "lib/module.py",
        )
    }

    sources = await read(db, team, team.alice_id, online(team, team.alice_id))

    assert sources == [{"source_ref": "rover.ino", "suffix": ".ino", "content": SKETCH.encode()}]
    assert companion.asked == ["rover/rover.ino"]
    # Bob's companion is never asked for Alice's sketch, nor Alice's for Bob's.
    assert await read(db, team, _bob(team), online(team, team.alice_id)) == []
    assert companion.asked == ["rover/rover.ino"]


async def test_a_sketch_the_companion_cannot_read_skips_only_itself(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    paths = [
        "a/good.ino",
        "b/missing.ino",
        "c/refused.ino",
        "d/slow.ino",
        "e/binary.ino",
        "f/other.ino",
        "g/big.ino",
        "h/lone.ino",
        "i/not text.ino",
        "j/numbers.ino",
        "k/also_good.py",
    ]
    await linked(db, team, team.alice_id, *paths)
    companion.files = {
        "a/good.ino": SKETCH,
        "c/refused.ino": ToolException("bridge busy", retryable=True),
        "d/slow.ino": TimeoutError(),
        "e/binary.ino": {"encoding": "base64", "content": "AAAA"},
        "f/other.ino": {"path": "a/good.ino", "content": SKETCH},
        "g/big.ino": "x" * (MAX_SKETCH_BYTES + 1),
        "h/lone.ino": "\ud800",
        "i/not text.ino": SKETCH,
        "j/numbers.ino": {"content": 7},
        "k/also_good.py": "while True:\n    print(a)\n",
    }

    sources = await read(db, team, team.alice_id, online(team, team.alice_id))

    assert [(source["source_ref"], source["suffix"]) for source in sources] == [
        ("also_good.py", ".py"),
        ("good.ino", ".ino"),
    ]
    assert sorted(companion.asked) == sorted(path for path in paths if path != "i/not text.ino")


async def test_an_entity_without_a_sketch_path_is_never_asked_for(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    [bare, odd] = await linked(db, team, team.alice_id, "x/x.ino", "y/y.ino")
    bare.attrs = {"path": "x"}
    odd.attrs = {"path": "y", "sketch_file": ["y/y.ino"]}
    await db.commit()

    assert await read(db, team, team.alice_id, online(team, team.alice_id)) == []
    assert companion.asked == []


async def test_at_most_32_sketches_are_read_and_a_repeated_file_once(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    paths = [f"s{index:02d}/s{index:02d}.ino" for index in range(MAX_SKETCHES + 8)]
    await linked(db, team, team.alice_id, *paths)
    companion.files = {path: f"{SKETCH}// {path}\n" for path in paths}

    sources = await read(db, team, team.alice_id, online(team, team.alice_id))

    assert MAX_SKETCHES == 32 and len(sources) == len(companion.asked) == 32
    assert [source["source_ref"] for source in sources] == [f"s{i:02d}.ino" for i in range(32)]

    # The same file under one name, linked twice, is one source.
    await linked(db, team, _bob(team), "one/twin.ino", "two/twin.ino")
    companion.files = {"one/twin.ino": SKETCH, "two/twin.ino": SKETCH}
    twins = await read(db, team, _bob(team), online(team, _bob(team)))
    assert [source["source_ref"] for source in twins] == ["twin.ino"]


async def test_reads_stop_at_the_time_budget_and_keep_what_was_read(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await linked(db, team, team.alice_id, "a/a.ino", "b/b.ino", "c/c.ino")
    companion.files = {"a/a.ino": SKETCH, "c/c.ino": SKETCH}
    answer = companion.dispatch

    async def hangs(session: Any, name: str, args: dict[str, Any], **kwargs: Any) -> ToolResult:
        if args["path"] == "b/b.ino":
            await asyncio.Event().wait()
        return await answer(session, name, args, **kwargs)

    monkeypatch.setattr(sketch_sources, "dispatch", hangs)
    monkeypatch.setattr(sketch_sources, "READ_BUDGET_S", 0.05)

    sources = await read(db, team, team.alice_id, online(team, team.alice_id))

    assert [source["source_ref"] for source in sources] == ["a.ino"]


async def test_no_companion_reads_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    companion: Companion,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    await linked(db, team, team.alice_id, "rover/rover.ino")
    companion.files = {"rover/rover.ino": SKETCH}
    alice = team.alice_id

    assert await read(db, team, alice, None) == []
    assert await read(db, team, alice, InMemoryBridgeSessionRegistry()) == []
    # A companion on another machine than the one the source was linked from, one that does
    # not offer the read, and one connected for another project.
    assert await read(db, team, alice, online(team, alice, machine="c" * 32)) == []
    assert await read(db, team, alice, online(team, alice, tools=("local.scan_folder",))) == []
    assert await read(db, team, alice, online(team, alice), project_id=uuid.uuid4()) == []
    assert companion.asked == []


async def test_an_inspection_hands_the_runner_the_extra_sources_after_the_authorized_ones(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    authorized = [
        {"source_ref": f"source:{uuid.uuid4()}", "suffix": ".json", "content": b"{}"}
        for _ in range(30)
    ]
    monkeypatch.setattr(
        "solus_api.hardware.inspections.authorized_sources", lambda *_: list(authorized)
    )
    sketches = [
        {"source_ref": f"s{index}.ino", "suffix": ".ino", "content": SKETCH.encode()}
        for index in range(5)
    ]
    local, store = _Local(), InspectionStore()

    scope: Any = {"project_id": team.project_id, "user_id": team.alice_id, "store": store}

    await inspect_device(db, local, device_ref=DEVICE_REF, **scope)
    await inspect_device(db, local, device_ref=DEVICE_REF, extra_sources=sketches, **scope)

    assert local.asked[0]["repo_sources"] == authorized
    assert local.asked[1]["repo_sources"] == [*authorized, *sketches[:2]]  # 32 in all
