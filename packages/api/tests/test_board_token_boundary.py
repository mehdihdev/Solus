"""SOLUSDEV-326 P5 F4: the upload's ownership token is never model-facing.

The fork replaces a device's registered token with the newest one (P5-T2b), so only the API's
approved invoke may register one. These pin that for both Solus-owned board tools
(agent/tools/board_flash.py): no schema the model or the gate reads admits a token, a proposal
carrying one is refused with the fork uncalled, and a token first exists after the pause of an
approved call. The chip read never has one. The fakes are test_board_flash's: no bridge, no
device, no port is ever opened.
"""
# mypy: disable-error-code="no-untyped-def,no-untyped-call,method-assign"

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from solus_api.agent.confirmations import decide_confirmation, request_confirmation
from solus_api.agent.tools.board_flash import BoardFlashTool, ChipReadTool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.livebench.sessions import DeviceBusyError
from solus_api.models import ToolConfirmation
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_board_flash import ARGS, _Bench
from test_chip_read import CHIP_ARGS
from test_in_graph import _team

FIELD = "ownership_token"
SENT = "0" * 32  # a placeholder in the fork's own shape (32 hex), as a model would send it
_Wrapper = type[BoardFlashTool] | type[ChipReadTool]
BOTH = pytest.mark.parametrize(
    ("wrapper", "args"), [(BoardFlashTool, ARGS), (ChipReadTool, CHIP_ARGS)], ids=["flash", "read"]
)


def _traced(wrapper: _Wrapper, sessions: Any = None, user_id: uuid.UUID | None = None) -> _Bench:
    """A bench whose log also says `token` before each raw call that carries one."""
    bench = _Bench(sessions, user_id, wrapper)
    send = bench.raw.invoke

    async def invoke(args: dict[str, Any]) -> Any:
        if FIELD in args:
            bench.log.append("token")
        return await send(args)

    bench.raw.invoke = invoke
    return bench


def _flow(wrapper: _Wrapper, device_ref: str) -> list[str]:
    """An approved call's log: the flash registers and spends its token; the read has none."""
    token = ["token"] if wrapper is BoardFlashTool else []
    paused = f"pause:{wrapper._purpose}:{device_ref}"
    return [paused, *token, "dry_run", *token, "execute", "resume"]


@BOTH
def test_no_schema_of_a_board_tool_admits_a_token(wrapper: _Wrapper, args: dict[str, Any]) -> None:
    tool = _Bench(wrapper=wrapper).tool
    offered = tool.descriptor.params  # what the model is sent
    assert offered["additionalProperties"] is False
    assert set(offered["properties"]) == set(args) == set(offered["required"])
    assert FIELD not in json.dumps(tool.descriptor.model_dump(mode="json"))
    # The parked call's schema: a stored argument is not a way in either.
    stored = json.dumps(tool.stored_params)
    assert tool.stored_params["additionalProperties"] is False
    assert FIELD not in stored and '"additionalProperties": true' not in stored


@BOTH
async def test_a_proposal_carrying_a_token_is_refused_with_the_fork_uncalled(
    wrapper: _Wrapper, args: dict[str, Any]
) -> None:
    bench = _traced(wrapper)
    registry = ToolRegistry()
    registry.register(bench.tool)
    proposed = {**args, FIELD: SENT}
    for dispatch in (registry.invoke, registry.invoke_stored):
        result = await dispatch(ToolCall(tool=wrapper.raw_name, args=proposed))
        assert result.error is not None and result.error.code is ToolErrorCode.INVALID_ARGS
    # The tool's own entry points, reached past the registry's schema check.
    for entry in (bench.tool.stored_args, bench.tool.preview, bench.tool.invoke):
        with pytest.raises(ToolException, match="^Invalid .* arguments\\.$"):
            await entry(dict(proposed))
    # A real ticket does not carry a token in: the stored call with one is another call.
    stored = await bench.carded(args)
    with pytest.raises(ToolException):
        await bench.tool.invoke({**stored, FIELD: SENT})
    assert bench.raw.calls == [{**args, "dry_run": True}] * 2  # carded's own two dry runs
    assert bench.log == [] and bench.timers == []  # no pause, nothing to resume


@BOTH
async def test_a_token_first_exists_after_the_pause_of_an_approved_call(
    wrapper: _Wrapper, args: dict[str, Any]
) -> None:
    bench = _traced(wrapper)
    stored = await bench.tool.stored_args(dict(args))  # the park's dry run
    for _ in range(3):  # decide's re-preview, however often
        await bench.tool.preview(stored)
    assert bench.log == ["dry_run"] * 4
    # A busy port: the approved call ends before its token is minted.
    bench.local.busy = DeviceBusyError(args["device_ref"], "interrogation")
    with pytest.raises(ToolException):
        await bench.tool.invoke(stored)
    bench.local.busy = None
    assert bench.log == ["dry_run"] * 4
    with pytest.raises(ToolException):  # that attempt spent the ticket
        await bench.tool.invoke(stored)
    assert bench.log == ["dry_run"] * 4
    await bench.tool.preview(stored)
    bench.log.clear()
    await bench.tool.invoke(stored)
    assert bench.log == _flow(wrapper, args["device_ref"])
    sent = [call[FIELD] for call in bench.raw.calls if FIELD in call]
    # One value, sent twice (registered, then spent) by the flash; never by the read.
    assert len(sent) == len(set(sent)) * 2 == (2 if wrapper is BoardFlashTool else 0)


@BOTH
async def test_the_gate_parks_no_token_proposal_and_its_previews_send_none(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    engine: AsyncEngine,
    wrapper: _Wrapper,
    args: dict[str, Any],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    bench = _traced(wrapper, sessions, team.alice_id)
    bench.tool._project_id = team.project_id
    registry = ToolRegistry()
    registry.register(bench.tool)
    scope: Any = {"project_id": team.project_id, "user_id": team.alice_id}

    async def propose(proposed: dict[str, Any]) -> Any:
        async with sessions() as session:
            parked = await request_confirmation(
                session,
                registry,
                ToolCall(tool=wrapper.raw_name, args=proposed),
                team_id=uuid.UUID(team.team),
                **scope,
            )
            await session.commit()
        assert parked is not None
        return parked

    refused = await propose({**args, FIELD: SENT})
    assert refused.confirmation_id is None and refused.result.error is not None
    assert refused.result.error.code is ToolErrorCode.INVALID_ARGS
    assert SENT not in json.dumps(refused.result.model_dump(mode="json"))
    assert await db.scalar(select(func.count()).select_from(ToolConfirmation)) == 0
    assert bench.raw.calls == [] and bench.log == []

    parked = await propose(dict(args))
    assert parked.confirmation_id is not None, parked
    assert set(bench.log) == {"dry_run"}  # the park's dry runs: no pause, no token
    bench.log.clear()
    async with sessions() as session:
        result = await decide_confirmation(
            session, registry, parked.confirmation_id, approve=True, **scope
        )
        await session.commit()
    assert result.ok is True, result
    # Decide's re-preview, then the approved invoke: the only place a token is sent.
    assert bench.log == ["dry_run", *_flow(wrapper, args["device_ref"])]
    row = await db.get(ToolConfirmation, parked.confirmation_id)
    assert row is not None
    assert "token" not in json.dumps([row.args, row.preview, row.card]).lower()
