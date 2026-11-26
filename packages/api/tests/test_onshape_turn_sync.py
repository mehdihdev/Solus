"""Turn bookkeeping cannot authorize writes and releases only its own holds."""

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from solus_api.agent.execution_policy import BuildExecutionPolicy
from solus_api.agent.modes import ActionMode, build_mode_dispatch
from solus_api.agent.runtime import build_dispatch
from solus_api.agent.tools.shapes import ToolCall, ToolResult
from test_build_execution_policy import tool_fixture as _tool_fixture

# The helper lives in another (untouched) test module and is unannotated.
tool_fixture: Any = _tool_fixture


@pytest.mark.parametrize(
    "mode,trusted,expected",
    [(ActionMode.GUIDE, True, 0), (ActionMode.DO, False, 0), (ActionMode.DO, True, 1)],
)
async def test_start_bookkeeping_only_after_real_policy_admission(
    mode: ActionMode, trusted: bool, expected: int
) -> None:
    _, registry, handler, preview = tool_fixture(trusted=trusted)

    async def started(call: ToolCall) -> None:
        assert preview.await_count == 2
        assert handler.await_count == 0

    start = AsyncMock(side_effect=started)
    policy = BuildExecutionPolicy(registry, mode)
    dispatch = build_mode_dispatch(
        mode,
        registry.list(),
        build_dispatch(registry, None, routine_policy=policy, routine_start=start),
    )
    await dispatch(ToolCall(tool="onshape.create_circle_sketch", args={"n": 1}))
    assert start.await_count == expected
    assert handler.await_count == expected


async def test_failed_hold_does_not_invoke_or_claim_execution() -> None:
    _, registry, handler, _ = tool_fixture()
    policy = BuildExecutionPolicy(registry, ActionMode.DO)
    dispatch = build_dispatch(
        registry,
        None,
        routine_policy=policy,
        routine_start=AsyncMock(side_effect=RuntimeError("private")),
    )
    result = await dispatch(ToolCall(tool="onshape.create_circle_sketch", args={"n": 1}))
    assert result.error is not None
    assert not result.ok and not result.error.retryable
    assert "private" not in result.error.message
    assert handler.await_count == 0 and not policy.executed_calls


async def test_cancelled_hold_never_invokes_or_claims_execution() -> None:
    import asyncio

    _, registry, handler, _ = tool_fixture()
    policy = BuildExecutionPolicy(registry, ActionMode.DO)
    dispatch = build_dispatch(
        registry,
        None,
        routine_policy=policy,
        routine_start=AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await dispatch(ToolCall(tool="onshape.create_circle_sketch", args={"n": 1}))
    assert handler.await_count == 0 and not policy.executed_calls


async def test_two_writes_share_turn_owner_and_release_source_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from solus_api.agent.onshape_turn_sync import OnshapeTurnSync

    source = uuid.uuid4()
    hold = AsyncMock(return_value=source)
    release = AsyncMock(return_value={"status": "queued"})
    monkeypatch.setattr("solus_api.services.onshape_write_sync.hold_onshape_write_sync", hold)
    monkeypatch.setattr("solus_api.services.onshape_write_sync.release_onshape_write_sync", release)
    coordinator = OnshapeTurnSync(
        None, project_id=uuid.uuid4(), team_id=uuid.uuid4(), store=None, enqueue=AsyncMock()
    )
    first = ToolCall(tool="onshape.create_circle_sketch", args={}, call_id="first")
    second = ToolCall(tool="onshape.create_circle_sketch", args={}, call_id="second")
    await coordinator.start(first)
    await coordinator.start(second)
    result = coordinator.outcome(first, ToolResult.success("first", {"changed": True}))
    assert result.value is not None
    assert result.value["graph_sync"]["status"] == "deferred"
    assert hold.call_args_list[0].kwargs["turn_id"] == hold.call_args_list[1].kwargs["turn_id"]
    assert (
        hold.call_args_list[0].kwargs["turn_deadline"]
        == hold.call_args_list[1].kwargs["turn_deadline"]
    )
    await coordinator.flush()
    await coordinator.flush()
    assert release.await_count == 1


@pytest.mark.parametrize("ending", ["normal", "error", "timeout", "cancel", "close"])
async def test_stream_termination_flushes_once_after_closing_runner(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    import asyncio
    from types import SimpleNamespace

    from solus_api.agent.stream import AgentEvent
    from solus_api.routers.sol import _run_and_persist

    events: list[str] = []

    class Runner:
        async def run(self, ctx: Any) -> AsyncIterator[Any]:
            try:
                yield AgentEvent.message("observed")
                if ending == "error":
                    raise RuntimeError("fixture")
                if ending == "timeout":
                    raise TimeoutError
                if ending == "cancel":
                    raise asyncio.CancelledError
            finally:
                events.append("closed")

    async def flush() -> None:
        events.append("flushed")

    monkeypatch.setattr("solus_api.routers.sol._persist_turn", AsyncMock(return_value=uuid.uuid4()))
    stream = _run_and_persist(
        runner=cast(Any, Runner()),
        ctx=cast(Any, SimpleNamespace(action_mode=ActionMode.DO)),
        sessionmaker=cast(Any, None),
        conversation_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        sol_mode="guide",
        action_mode="do",
        parked=[],
        turn_sync=cast(Any, SimpleNamespace(flush=flush)),
    )
    await anext(stream)
    if ending == "close":
        await cast(Any, stream).aclose()
    elif ending == "cancel":
        with pytest.raises(asyncio.CancelledError):
            _ = [item async for item in stream]
    else:
        _ = [item async for item in stream]
    assert events == ["closed", "flushed"]
