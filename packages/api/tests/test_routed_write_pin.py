"""SOLUSDEV-326 P7-T12: a turn's composed file is pinned by path and sha256 (routed_writes),
and `machine.write_file` refuses other text for that path, says on its card that the text is what
Solus composed, and always parks (never runs under Build)."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from solus_api.agent import routed_writes
from solus_api.agent.execution_policy import BuildExecutionPolicy, register_owned_routine
from solus_api.agent.firmware_recipe import note_routed
from solus_api.agent.modes import ActionMode
from solus_api.agent.tools import ToolCall, ToolRegistry
from solus_api.agent.tools.machine_writes import build_machine_write_tool
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.turn_context import bind_turn_id
from test_machine_writes import Telling

PATH = "calibration/robots/so101/arm.json"
TEXT = '{\n    "shoulder_pan": {}\n}'


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def test_the_composed_text_parks_with_a_row_saying_so(tmp_path: Path) -> None:
    writer = build_machine_write_tool(Telling(tmp_path))
    turn = uuid.uuid4()
    routed_writes.pin_content(turn, PATH, _sha(TEXT))
    args = {"path": PATH, "content": TEXT, "create_dirs": True}
    with bind_turn_id(turn):
        rows = await writer.preview(args)
        assert rows[-1]["label"] == "Composed by Solus"
        assert (await writer.invoke(args))["verified"] is True
    assert (tmp_path / PATH).read_text() == TEXT


async def test_changed_text_is_refused_before_it_parks(tmp_path: Path) -> None:
    writer = build_machine_write_tool(Telling(tmp_path))
    turn = uuid.uuid4()
    routed_writes.pin_content(turn, PATH, _sha(TEXT))
    with bind_turn_id(turn), pytest.raises(ToolException) as refused:
        await writer.preview({"path": PATH, "content": TEXT + " ", "create_dirs": True})
    assert "not the calibration Solus composed" in str(refused.value)
    assert not (tmp_path / "calibration").exists()


async def test_another_path_or_another_turn_is_unaffected(tmp_path: Path) -> None:
    writer = build_machine_write_tool(Telling(tmp_path))
    turn = uuid.uuid4()
    routed_writes.pin_content(turn, PATH, _sha(TEXT))
    with bind_turn_id(turn):
        rows = await writer.preview({"path": "other.txt", "content": "x"})
    with bind_turn_id(uuid.uuid4()):
        elsewhere = await writer.preview({"path": PATH, "content": "x", "create_dirs": True})
    assert all(r["label"] != "Composed by Solus" for r in (*rows, *elsewhere))
    assert routed_writes.pinned_sha256(PATH) is None  # outside any turn


async def test_a_routed_turns_write_always_parks_its_card(tmp_path: Path) -> None:
    writer = build_machine_write_tool(Telling(tmp_path))
    register_owned_routine(writer, family="machine")
    registry = ToolRegistry()
    registry.register(writer)
    call = ToolCall(tool="machine.write_file", args={"path": PATH, "content": TEXT})
    turn = uuid.uuid4()
    with bind_turn_id(turn):
        note_routed(turn)
        routed = await BuildExecutionPolicy(registry, ActionMode.DO).prepare(call)
    assert routed is False  # not run on its own


def test_pins_are_bounded() -> None:
    turn = uuid.uuid4()
    for i in range(routed_writes.MAX_PATHS_PER_TURN + 3):
        routed_writes.pin_content(turn, f"p{i}", "0" * 64)
    with bind_turn_id(turn):
        assert routed_writes.pinned_sha256("p0") is None
        assert routed_writes.pinned_sha256(f"p{routed_writes.MAX_PATHS_PER_TURN + 2}") == "0" * 64


async def test_a_dotted_or_unnormalised_path_does_not_sidestep_the_pin(tmp_path: Path) -> None:
    writer = build_machine_write_tool(Telling(tmp_path))
    turn = uuid.uuid4()
    routed_writes.pin_content(turn, "./calibration/robots/../robots/so101/arm.json", _sha(TEXT))
    for spelling in (PATH, f"./{PATH}", "calibration//robots/so101/./arm.json"):
        with bind_turn_id(turn):
            assert routed_writes.pinned_sha256(spelling) == _sha(TEXT)
            with pytest.raises(ToolException):
                await writer.preview({"path": spelling, "content": "x", "create_dirs": True})
