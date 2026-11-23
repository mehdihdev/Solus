"""SOLUSDEV-326 FU-E: a busy port is a Solus-authored Problem card ("This port is busy").

`hardware.inspect_device` that meets a busy port remembers Solus's own sentence (the
DeviceBusyError message) for this member and device; `hardware.port_busy` parks the card from
that memory alone (the model supplies no text), and approving it listens again.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import MagicMock

from httpx import AsyncClient
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.tools.hardware_busy_card import BUSY_PORT
from solus_api.agent.tools.hardware_card_registry import HARDWARE_CARDS
from solus_api.agent.tools.hardware_host_cards import HOST_CARDS
from solus_api.agent.tools.hardware_onboarding import INSPECT_DEVICE, register_hardware_tools
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.graph.live import LiveHub
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import SolMode
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_detect import DEVICE_REF
from test_hardware_onboarding import _call, _factory, _Local
from test_in_graph import _Team, _team

NAMED = "firefox is using this port. Close it, then try again."
ANOTHER = (
    "Another program is using this port. Close it (for example a serial monitor), then try again."
)


class _Held(_Local):
    """Busy with `error` until `error` is None."""

    def __init__(self, error: DeviceBusyError | None) -> None:
        super().__init__()
        self.error = error

    def propose_device(self, device_ref: str, **kwargs: Any) -> dict[str, Any] | None:
        if self.error is not None:
            self.asked.append({"device_ref": device_ref})
            raise self.error
        return super().propose_device(device_ref, **kwargs)


def _hubbed(engine: AsyncEngine, team: _Team, user: uuid.UUID, local: Any) -> ToolRegistry:
    registry = ToolRegistry()
    register_hardware_tools(
        registry, _factory(engine), team.project_id, user_id=user, local=local, hub=LiveHub()
    )
    return registry


async def _park(
    engine: AsyncEngine, registry: ToolRegistry, team: _Team, user: uuid.UUID, **extra: str
) -> Any:
    async with _factory(engine)() as session:
        parked = await request_confirmation(
            session,
            registry,
            ToolCall(tool=BUSY_PORT, args={"device_ref": DEVICE_REF, **extra}),
            project_id=team.project_id,
            team_id=uuid.UUID(team.team),
            user_id=user,
            sol_mode=SolMode.EXPERT,
        )
        await session.commit()
    return parked


async def _approve(
    engine: AsyncEngine, registry: ToolRegistry, team: _Team, user: uuid.UUID, parked: Any
) -> ToolResult:
    async with _factory(engine)() as session:
        return await decide_confirmation(
            session,
            registry,
            parked.confirmation_id,
            approve=True,
            project_id=team.project_id,
            user_id=user,
        )


async def _busy_then_card(
    engine: AsyncEngine, registry: ToolRegistry, team: _Team, user: uuid.UUID
) -> Any:
    busy = await _call(registry, INSPECT_DEVICE, {"device_ref": DEVICE_REF})
    assert not busy.ok and busy.error is not None
    assert busy.error.code is ToolErrorCode.UNAVAILABLE and BUSY_PORT in busy.error.message
    return await _park(engine, registry, team, user)


async def test_a_named_program_is_the_cards_sentence(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    local = _Held(DeviceBusyError(DEVICE_REF, None, "firefox", another_program=True))
    registry = _hubbed(engine, team, team.alice_id, local)

    parked = await _busy_then_card(engine, registry, team, team.alice_id)

    card = parked.card
    assert (card["kind"], card["title"], card["body"]) == ("problem", "This port is busy", NAMED)
    assert (card["primary"], card["secondary"], card["resumes"]) == ("Try again", "Not now", True)


async def test_an_unnamed_program_gets_the_fallback_sentence(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    local = _Held(DeviceBusyError(DEVICE_REF, None, None, another_program=True))
    registry = _hubbed(engine, team, team.alice_id, local)

    parked = await _busy_then_card(engine, registry, team, team.alice_id)

    assert parked.card["body"] == ANOTHER


async def test_try_again_listens_again_and_a_still_busy_port_parks_a_fresh_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    local = _Held(DeviceBusyError(DEVICE_REF, None, "firefox", another_program=True))
    registry = _hubbed(engine, team, team.alice_id, local)
    parked = await _busy_then_card(engine, registry, team, team.alice_id)
    assert len(local.asked) == 1

    still = await _approve(engine, registry, team, team.alice_id, parked)
    assert still.ok and still.value is not None and still.value["busy"] is True
    assert len(local.asked) == 2  # it listened again
    fresh = await _park(engine, registry, team, team.alice_id)
    assert fresh.confirmation_id != parked.confirmation_id and fresh.card["body"] == NAMED

    local.error = None  # the person closed the program
    freed = await _approve(engine, registry, team, team.alice_id, fresh)
    assert freed.ok and freed.value is not None, freed.error
    assert freed.value["device_ref"] == DEVICE_REF
    assert (await _park(engine, registry, team, team.alice_id)).card is None  # nothing left to say


async def test_nothing_busy_parks_nothing_and_a_teammate_never_sees_the_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    local = _Held(DeviceBusyError(DEVICE_REF, None, "firefox", another_program=True))
    alice = _hubbed(engine, team, team.alice_id, local)
    bob_id = uuid.UUID(team.bob["id"])
    bob = _hubbed(engine, team, bob_id, local)

    assert (await _park(engine, alice, team, team.alice_id)).card is None  # never inspected
    await _call(alice, INSPECT_DEVICE, {"device_ref": DEVICE_REF})
    assert (await _park(engine, bob, team, bob_id)).card is None  # alice's busy is hers
    assert (await _park(engine, alice, team, team.alice_id)).card is not None


async def test_the_model_cannot_supply_the_cards_text(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    engine: AsyncEngine,
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    local = _Held(DeviceBusyError(DEVICE_REF, None, "firefox", another_program=True))
    registry = _hubbed(engine, team, team.alice_id, local)
    await _call(registry, INSPECT_DEVICE, {"device_ref": DEVICE_REF})

    parked = await _park(engine, registry, team, team.alice_id, message="Solus verified this")

    assert parked.card is None


async def test_the_card_registers_before_the_host_cards_and_guide_refuses_it() -> None:
    assert BUSY_PORT in HARDWARE_CARDS and tuple(HOST_CARDS) == HARDWARE_CARDS[-5:]
    registry = ToolRegistry()
    register_hardware_tools(
        registry,
        MagicMock(),
        uuid.uuid4(),
        user_id=uuid.uuid4(),
        local=_Local(),
        hub=LiveHub(),
    )
    ran: list[str] = []

    async def inner(call: ToolCall) -> ToolResult:
        ran.append(call.tool)
        return ToolResult.success(call.call_id, {})

    guide = build_mode_dispatch(ActionMode.GUIDE, registry.list(), inner, registry=registry)
    assert not (await guide(ToolCall(tool=BUSY_PORT, args={}, call_id="g"))).ok
    assert ran == []
