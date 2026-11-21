"""`agent/tools/flash_history.record_tool_history` (SOLUSDEV-320 P5-T7, SOLUSDEV-326 P5-T13):
a clean `code.arduino_upload` run is one `firmware.flashed` history row and a clean
`code.arduino_read_chip` run is one `firmware.read` row, each from the STORED call's stamps and
linked to the part and brain when they are this project's; nothing else is a row. The two hook
sites (the runner's post-dispatch hook, `confirmations.decide_confirmation`) are driven for
real below: a flash that only the helper knows about is not an audit trail."""

from __future__ import annotations

import json
import secrets
import uuid
from contextlib import nullcontext
from typing import Any

import pytest
from conftest import create_project, create_team, me
from fixtures.fake_systems import FakeSolSystems
from httpx import AsyncClient
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.runtime import AgentRunContext, LlmRunner, build_dispatch
from solus_api.agent.tools import (
    InProcessTool,
    ToolDescriptor,
    ToolRegistry,
    board_flash,
    flash_history,
)
from solus_api.agent.tools.flash_history import FLASH_TOOL, READ_TOOL, record_tool_history
from solus_api.agent.tools.shapes import ToolCall, ToolError, ToolErrorCode, ToolResult
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.models import Activity, Domain, GraphEntity, Project, Team
from solus_api.orchestration.providers import ToolUse, Usage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_sol_reasoner import _funded_user

REF = "usb:port-5-1.2.3"
#: Shaped like the flash's ownership token (`secrets.token_hex(16)`); minted per run.
TOKEN = secrets.token_hex(16)
READBACK = "7d1f0a52-3b1c-4c8e-9a51-2f6f0f3f9b10"
HEAD = "a1b2c3d4e5f6" + "0" * 28
FLASH_OK = {"device_state": "flashed", "ok": True, "started": True, "exit_code": 0, "resumed": True}
READ_OK = {
    "dry_run": False,
    "device_state": "unchanged",
    "ok": True,
    "started": True,
    "exit_code": 0,
    "signature": "1e950f",
    "answered_fqbn": "arduino:avr:nano:cpu=atmega328old",
    "readback_id": READBACK,
    "size_bytes": 32768,
    "match": {"label": "HEAD", "commit": HEAD, "build_id": "b"},
    "resumed": True,
}


def _stored(**stamps: Any) -> dict[str, Any]:
    """A flash as the gate stores it (`board_flash.FlashStored`)."""
    return {
        "sketch": "firmware/nano_sensors",
        "fqbn": "arduino:avr:nano:cpu=atmega328old",
        "build_id": "3f0c2f0e-6c1c-4b57-9d53-0f6a7f7f0a11",
        "device_ref": REF,
        "part_entity_id": None,
        "brain_id": None,
        "plan": {"commit": "a1b2c3d4e5f6 (clean)", "application_size": "1924 bytes"},
        "saved_firmware": None,
        **stamps,
    }


def _read_stored(**stamps: Any) -> dict[str, Any]:
    kept = ("sketch", "fqbn", "device_ref", "part_entity_id", "brain_id")
    return {key: value for key, value in _stored(**stamps).items() if key in kept}


def _flash_call(**stamps: Any) -> ToolCall:
    return ToolCall(tool=FLASH_TOOL, args=_stored(**stamps), call_id="c1")


def _read_call(**stamps: Any) -> ToolCall:
    return ToolCall(tool=READ_TOOL, args=_read_stored(**stamps), call_id="c1")


async def _rows(db: AsyncSession, project_id: uuid.UUID, kind: str) -> list[Activity]:
    db.expire_all()
    return list(
        await db.scalars(
            select(Activity)
            .where(Activity.project_id == project_id, Activity.type == kind)
            .order_by(Activity.created_at)
        )
    )


async def _flash_rows(db: AsyncSession, project_id: uuid.UUID) -> list[Activity]:
    return await _rows(db, project_id, "firmware.flashed")


async def _hardware(db: AsyncSession, project_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A part and its brain in `project_id`."""
    part = GraphEntity(project_id=project_id, kind="part", domain=Domain.ELECTRICAL, name="imu")
    brain = GraphEntity(project_id=project_id, kind="endpoint", domain=Domain.ELECTRICAL, name="b")
    db.add_all([part, brain])
    await db.commit()
    return part.id, brain.id


async def _scope(
    client: AsyncClient, headers: dict[str, str], db: AsyncSession
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    await me(client, headers)
    team = await create_team(client, headers)
    project_id = uuid.UUID((await create_project(client, headers, team["id"]))["id"])
    user_id = uuid.UUID((await me(client, headers))["id"])
    part = GraphEntity(project_id=project_id, kind="part", domain=Domain.ELECTRICAL, name="fw")
    db.add(part)
    await db.commit()
    return project_id, uuid.UUID(team["id"]), user_id, part.id


async def test_a_clean_flash_is_one_row_from_the_stored_stamps_with_both_entity_ids(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _, user_id, _ = await _scope(client, alice_headers, db)
    part, brain = await _hardware(db, project_id)
    maker = lambda: nullcontext(db)  # noqa: E731 — the confirmation path's own shape
    scope: Any = {"project_id": project_id, "user_id": user_id, "executed": True}
    ok = ToolResult.success("c1", dict(FLASH_OK))

    await record_tool_history(
        maker,
        call=_flash_call(
            part_entity_id=str(part),
            brain_id=str(brain),
            saved_firmware={"readback_id": READBACK, "read_at": "2026-11-17T09:41:00+00:00"},
        ),
        result=ok,
        **scope,
    )
    # A dirty tree and no stamps: the row is still written, and says so.
    dirty = {
        "commit": "a1b2c3d4e5f6 + uncommitted changes in fw/x.ino",
        "application_size": "9 bytes",
    }
    await record_tool_history(maker, call=_flash_call(plan=dirty), result=ok, **scope)

    first, second = await _flash_rows(db, project_id)
    assert first.entity_ids == [str(part), str(brain)] and second.entity_ids == []
    assert first.actor_id == user_id and first.domain == "code"
    assert first.payload == {
        "tool": "code.arduino_upload",
        "device_ref": REF,
        "brain_id": str(brain),
        "sketch": "firmware/nano_sensors",
        "commit": "a1b2c3d4e5f6",
        "size_bytes": 1924,
        "saved_readback_id": READBACK,
    }
    assert second.payload == {
        **first.payload,
        "brain_id": None,
        "commit": "a1b2c3d4e5f6-dirty",
        "size_bytes": 9,
        "saved_readback_id": None,
    }


def test_history_reads_the_rows_with_the_grammar_the_card_stamped_them_by() -> None:
    """One definition of the fork's tool names and its Commit / size / device-ref shapes: a row
    the card would refuse is not a commit in history."""
    assert (board_flash.BOARD_FLASH, board_flash.CHIP_READ) == (FLASH_TOOL, READ_TOOL)
    assert board_flash._COMMIT_ROW is flash_history.COMMIT_ROW
    assert board_flash._SIZE_ROW is flash_history.SIZE_ROW
    schema = board_flash.FlashArgs.model_json_schema()["properties"]["device_ref"]
    assert schema["pattern"] == f"^{flash_history.DEVICE_REF.pattern}$"
    for commit in ("a1b2c3d4e5f6", "a1b2c3d4e5f6 and more", "not read (no git)"):
        plan = {"commit": commit, "application_size": "9 bytes"}
        assert not board_flash._COMMIT_ROW.fullmatch(commit) or commit.startswith("not read")
        assert flash_history._flashed({"plan": plan}, FLASH_OK) == {
            "commit": None,
            "size_bytes": 9,
            "saved_readback_id": None,
        }


@pytest.mark.parametrize(
    ("call", "value", "executed"),
    [
        (_flash_call(), FLASH_OK, False),  # parked
        (_flash_call(), None, True),  # failed at the transport
        (_flash_call(), {**FLASH_OK, "exit_code": 1}, True),
        (_flash_call(), {"device_state": "unknown", "ok": False, "started": True}, True),
        (_flash_call(), {"device_state": "unchanged", "ok": False, "started": False}, True),
        (_flash_call(), {"exit_code": 0}, True),  # no state said: not a known flash
        (ToolCall(tool="code.run", args=_stored(), call_id="c1"), FLASH_OK, True),
        (_read_call(), {**READ_OK, "ok": False, "reason": "read_unverified"}, True),
        (_read_call(), {**READ_OK, "ok": False, "exit_code": 1}, True),
        (_read_call(), {**READ_OK, "dry_run": True}, True),
        (_read_call(), {**READ_OK, "signature": None}, True),
        (_read_call(), FLASH_OK, True),  # nothing read
    ],
)
async def test_a_flash_or_read_that_did_not_run_clean_writes_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    db: AsyncSession,
    call: ToolCall,
    value: dict[str, Any] | None,
    executed: bool,
) -> None:
    project_id, _, user_id, _ = await _scope(client, alice_headers, db)
    failed = ToolResult.failure("c1", ToolError(code=ToolErrorCode.TOOL_ERROR, message="x"))
    await record_tool_history(
        lambda: nullcontext(db),
        project_id=project_id,
        user_id=user_id,
        call=call,
        result=failed if value is None else ToolResult.success("c1", dict(value)),
        executed=executed,
    )
    assert await _flash_rows(db, project_id) == []
    assert await _rows(db, project_id, "firmware.read") == []


async def test_a_clean_read_is_one_firmware_read_row(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _, user_id, _ = await _scope(client, alice_headers, db)
    part, brain = await _hardware(db, project_id)
    maker = lambda: nullcontext(db)  # noqa: E731
    scope: Any = {"project_id": project_id, "user_id": user_id, "executed": True}
    await record_tool_history(
        maker,
        call=_read_call(part_entity_id=str(part), brain_id=str(brain)),
        result=ToolResult.success("c1", dict(READ_OK)),
        **scope,
    )
    # An unknown build whose dump could not be kept is still a read.
    await record_tool_history(
        maker,
        call=_read_call(),
        result=ToolResult.success("c1", {**READ_OK, "match": None, "readback_id": None}),
        **scope,
    )

    first, second = await _rows(db, project_id, "firmware.read")
    assert first.entity_ids == [str(part), str(brain)]
    assert first.actor_id == user_id and first.domain == "code"
    assert first.payload == {
        "tool": "code.arduino_read_chip",
        "device_ref": REF,
        "brain_id": str(brain),
        "sketch": "firmware/nano_sensors",
        "readback_id": READBACK,
        "size_bytes": 32768,
        "signature": "1e950f",
        "answered_fqbn": "arduino:avr:nano:cpu=atmega328old",
        "match_commit": HEAD,
    }
    assert second.entity_ids == []
    assert second.payload == {
        **first.payload,
        "brain_id": None,
        "readback_id": None,
        "match_commit": None,
    }
    assert await _flash_rows(db, project_id) == []


async def test_no_payload_carries_a_path_a_token_or_another_projects_entity(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    """The result is a companion's words and the arguments are only as good as their gate:
    neither can put a device path, the ownership token or a foreign id into history, and no
    shape of them raises."""
    project_id, team_id, user_id, _ = await _scope(client, alice_headers, db)
    other = uuid.UUID((await create_project(client, alice_headers, str(team_id)))["id"])
    theirs, their_brain = await _hardware(db, other)
    maker = lambda: nullcontext(db)  # noqa: E731
    scope: Any = {"project_id": project_id, "user_id": user_id, "executed": True}
    hostile = {
        "port": "/dev/ttyUSB0",
        "ownership_token": TOKEN,
        "signature": f"/dev/ttyUSB0 {TOKEN}",
        "answered_fqbn": "/dev/ttyACM0",
        "readback_id": f"../../{TOKEN}",
        "size_bytes": "/dev/ttyUSB0",
        "match": {"commit": f"/dev/ttyUSB0{TOKEN}"},
    }
    stamps = {
        "part_entity_id": str(theirs),
        "brain_id": str(their_brain),
        "device_ref": "/dev/ttyUSB0",
        "sketch": "/dev/ttyUSB0",
        "ownership_token": TOKEN,
        "saved_firmware": {"readback_id": "/dev/ttyUSB0", "read_at": TOKEN},
        "plan": {"commit": f"/dev/ttyUSB0 {TOKEN}", "application_size": TOKEN},
    }
    await record_tool_history(
        maker,
        call=_flash_call(**stamps),
        result=ToolResult.success("c1", {**FLASH_OK, **hostile}),
        **scope,
    )
    await record_tool_history(
        maker,
        call=_read_call(**stamps),
        result=ToolResult.success("c1", {**READ_OK, **hostile, "signature": "1e950f"}),
        **scope,
    )
    # Stamps of no readable shape at all: blank, never an exception.
    for args in ({"plan": "x", "saved_firmware": 7, "brain_id": "not-a-uuid"}, {"plan": None}):
        await record_tool_history(
            maker,
            call=ToolCall(tool=FLASH_TOOL, args=args, call_id="c3"),
            result=ToolResult.success("c3", dict(FLASH_OK)),
            **scope,
        )

    # Read each kind's values before the next query expires them.
    rows = [(r.entity_ids, r.payload) for r in await _flash_rows(db, project_id)]
    rows += [(r.entity_ids, r.payload) for r in await _rows(db, project_id, "firmware.read")]
    assert len(rows) == 4 and all(entity_ids == [] for entity_ids, _ in rows)
    payloads = [payload for _, payload in rows]
    stored = json.dumps(payloads)
    assert "/dev/" not in stored and TOKEN not in stored and ".." not in stored
    assert str(theirs) not in stored and str(their_brain) not in stored
    assert payloads[0] == {
        "tool": "code.arduino_upload",
        "device_ref": None,
        "brain_id": None,
        "sketch": None,
        "commit": None,
        "size_bytes": None,
        "saved_readback_id": None,
    }
    assert payloads[3] == {
        "tool": "code.arduino_read_chip",
        "device_ref": None,
        "brain_id": None,
        "sketch": None,
        "readback_id": None,
        "size_bytes": None,
        "signature": "1e950f",
        "answered_fqbn": None,
        "match_commit": None,
    }
    assert await _flash_rows(db, other) == []


async def test_a_history_write_that_fails_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    def broken() -> Any:
        raise RuntimeError("no database")

    await record_tool_history(
        broken,
        project_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        call=_flash_call(),
        result=ToolResult.success("c1", dict(FLASH_OK)),
        executed=True,
    )
    assert "flash history skipped" in caplog.text and "no database" not in caplog.text


def _flash_tool(*, gated: bool) -> InProcessTool:
    async def upload(args: dict[str, Any]) -> dict[str, Any]:
        return dict(FLASH_OK)

    return InProcessTool(
        ToolDescriptor(
            name="code.arduino_upload",
            description="Flash a sketch.",
            params={"type": "object"},
            returns={"type": "object"},
            requires_confirmation=gated,
            consent_summary="Flash the board" if gated else None,
            files_errors=True,
        ),
        upload,
    )


async def _flash_registry(*, gated: bool) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(_flash_tool(gated=gated))
    return registry


async def test_a_confirmed_flash_writes_one_history_row(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, engine: AsyncEngine
) -> None:
    """`decide_confirmation` is where a gated flash RUNS (the turn only parked it)."""
    project_id, team_id, user_id, part_id = await _scope(client, alice_headers, db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    registry = await _flash_registry(gated=True)

    async def _park(args: dict[str, Any]) -> uuid.UUID:
        async with maker() as session:
            parked = await request_confirmation(
                session,
                registry,
                ToolCall(tool="code.arduino_upload", args=args),
                project_id=project_id,
                team_id=team_id,
                user_id=user_id,
            )
            await session.commit()
        assert parked is not None and parked.confirmation_id is not None
        return parked.confirmation_id

    async def _decide(confirmation_id: uuid.UUID, *, approve: bool) -> ToolResult:
        async with maker() as session:
            result = await decide_confirmation(
                session,
                registry,
                confirmation_id,
                approve=approve,
                project_id=project_id,
                user_id=user_id,
            )
            await session.commit()
        return result

    # Parked: nothing ran, nothing filed.
    own = await _park(_stored(part_entity_id=str(part_id)))
    assert await _flash_rows(db, project_id) == []
    assert (await _decide(own, approve=True)).ok is True
    # Rejected: never runs, never a row.
    assert (await _decide(await _park(_stored()), approve=False)).ok is False
    # Another project's entity in the args: the flash is recorded, the foreign id is not.
    other_project = uuid.UUID((await create_project(client, alice_headers, str(team_id)))["id"])
    foreign = GraphEntity(
        project_id=other_project, kind="part", domain=Domain.ELECTRICAL, name="theirs"
    )
    db.add(foreign)
    await db.commit()
    foreign_id = foreign.id
    assert (await _decide(await _park(_stored(part_entity_id=str(foreign_id))), approve=True)).ok

    rows = await _flash_rows(db, project_id)
    assert [r.entity_ids for r in rows] == [[str(part_id)], []]
    assert all(r.actor_id == user_id and r.domain == "code" for r in rows)
    assert rows[0].payload["device_ref"] == REF and "port" not in rows[0].payload
    assert await _flash_rows(db, other_project) == []


class _FlashModel:
    """Round 1: one ungated flash call. Round 2: prose."""

    def __init__(self, entity_id: str) -> None:
        self.entity_id = entity_id
        self.rounds = 0

    async def stream(self, model_name: str, query: str, **_: Any) -> Any:
        self.rounds += 1
        if self.rounds == 1:
            args = _stored(part_entity_id=self.entity_id)
            yield ToolUse(id="tu_1", name="code_arduino_upload", args=args)
            yield Usage(tokens_in=5, tokens_out=2)
            return
        yield "Flashed."
        yield Usage(tokens_in=5, tokens_out=2)


async def test_the_runners_post_dispatch_hook_records_an_ungated_flash(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    user_id = await _funded_user(maker)
    async with maker() as session:
        team = Team(name="T")
        session.add(team)
        await session.flush()
        project = Project(team_id=team.id, name="P", created_by=user_id)
        session.add(project)
        await session.flush()
        part = GraphEntity(project_id=project.id, kind="part", domain=Domain.ELECTRICAL, name="fw")
        session.add(part)
        await session.commit()
        project_id, part_id = project.id, part.id
    registry = await _flash_registry(gated=False)
    ctx = AgentRunContext(
        prompt="flash it",
        tools=tuple(registry.list()),
        dispatch=build_dispatch(registry, None),
        systems=FakeSolSystems(),
        project_id=project_id,
        user_id=user_id,
        sessionmaker=maker,
        secret_store=InMemorySecretStore(),
    )
    model = _FlashModel(str(part_id))
    adapters = {name: model for name in ("anthropic", "openai", "google")}
    events = [event async for event in LlmRunner(adapters=adapters).run(ctx)]
    assert any(e.type.value == "tool_result" for e in events)

    rows = await _flash_rows(db, project_id)
    assert [r.entity_ids for r in rows] == [[str(part_id)]]
    assert rows[0].actor_id == user_id and rows[0].payload["commit"] == "a1b2c3d4e5f6"
