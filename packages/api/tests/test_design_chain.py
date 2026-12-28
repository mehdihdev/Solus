"""Several edits to one KiCad file in one reply (SOLUSDEV-341)."""

from typing import Any

import pytest
from solus_api.agent.design_chain import DesignChain
from solus_api.agent.tools.shapes import ToolCall, ToolError, ToolErrorCode, ToolResult

SHEET = "b/b.kicad_sch"


def edit(expected: str, path: str = SHEET, tool: str = "kicad.add_symbol") -> ToolCall:
    return ToolCall(tool=tool, args={"schematic_path": path, "expected_fingerprint": expected})


def wrote(call: ToolCall, after: str, **value: Any) -> ToolResult:
    return ToolResult.success(call.call_id, {"dry_run": False, "after_fingerprint": after, **value})


def expected(call: ToolCall) -> str:
    return str(call.args["expected_fingerprint"])


def test_edits_sent_together_follow_each_other() -> None:
    chain = DesignChain()
    for n in range(3):
        call = chain.carry(edit("read"))
        assert expected(call) == ("read" if n == 0 else f"after{n - 1}")
        chain.note(call, wrote(call, f"after{n}"))
    assert expected(chain.carry(edit("after1"))) == "after2"


def test_the_models_own_call_is_never_changed_in_place() -> None:
    chain, first = DesignChain(), edit("read")
    chain.note(first, wrote(first, "next"))
    asked = edit("read")
    carried = chain.carry(asked)
    assert expected(asked) == "read" and expected(carried) == "next"
    assert carried.call_id == asked.call_id


def test_a_fingerprint_this_turn_did_not_write_is_left_for_kicad_to_refuse() -> None:
    chain, call = DesignChain(), edit("read")
    chain.note(call, wrote(call, "next"))
    assert expected(chain.carry(edit("somebody else's"))) == "somebody else's"
    assert expected(chain.carry(edit("read", path="other.kicad_sch"))) == "read"


@pytest.mark.parametrize("case", ["failed", "preview", "unchanged", "malformed"])
def test_only_a_write_that_ran_moves_the_file_on(case: str) -> None:
    chain, call = DesignChain(), edit("read")
    results = {
        "failed": ToolResult.failure(
            call.call_id, ToolError(code=ToolErrorCode.UNAVAILABLE, message="x", retryable=False)
        ),
        "preview": wrote(call, "next", dry_run=True),
        "unchanged": wrote(call, "read"),
        "malformed": ToolResult.success(call.call_id, {"dry_run": False, "after_fingerprint": 7}),
    }
    chain.note(call, results[case])
    assert expected(chain.carry(edit("read"))) == "read"


def test_a_board_write_follows_the_board_not_the_schematic_it_reads() -> None:
    chain = DesignChain()

    def sync(want: str) -> ToolCall:
        return ToolCall(
            tool="kicad.sync_board_from_schematic",
            args={
                "board_path": "b.kicad_pcb",
                "schematic_path": SHEET,
                "expected_fingerprint": want,
            },
        )

    call = sync("none yet")
    chain.note(call, wrote(call, "made"))
    outline = ToolCall(
        tool="kicad.set_board_outline",
        args={"board_path": "b.kicad_pcb", "expected_fingerprint": "none yet"},
    )
    assert expected(chain.carry(outline)) == "made"
    assert expected(chain.carry(edit("none yet"))) == "none yet"


@pytest.mark.parametrize("tool", ["kicad.simulate_circuit", "machine.write_file", "freecad.x"])
def test_nothing_but_a_reviewed_kicad_write_is_carried(tool: str) -> None:
    chain, call = DesignChain(), edit("read", tool=tool)
    chain.note(call, wrote(call, "next"))
    assert chain.carry(edit("read", tool=tool)).args == call.args
    assert expected(chain.carry(edit("read"))) == "read"


def test_a_file_put_back_to_an_earlier_state_cannot_loop() -> None:
    chain = DesignChain()
    one = edit("a")
    chain.note(one, wrote(one, "b"))
    two = edit("b")
    chain.note(two, wrote(two, "a"))
    assert expected(chain.carry(edit("a"))) == "a"
    assert expected(chain.carry(edit("b"))) == "a"
