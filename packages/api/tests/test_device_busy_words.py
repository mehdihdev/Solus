"""SOLUSDEV-326 FU-A: the busy words name the program when it is known."""

from __future__ import annotations

from solus_api.livebench.sessions import DeviceBusyError

REF = "usb:ABC"


def test_known_program_is_named() -> None:
    busy = DeviceBusyError(REF, None, program="CoolTerm")
    assert str(busy) == "CoolTerm is using this port. Close it, then try again."
    assert busy.details() == [{"device_ref": REF, "holder": None, "program": "CoolTerm"}]


def test_unknown_another_program_uses_the_fallback() -> None:
    busy = DeviceBusyError(REF, None, another_program=True)
    assert str(busy) == (
        "Another program is using this port. Close it (for example a serial monitor), "
        "then try again."
    )
    assert busy.details()[0]["program"] is None


def test_a_holder_that_is_not_another_program_stays_unnamed() -> None:
    busy = DeviceBusyError(REF, None)
    assert str(busy) == f"{REF} is busy: something else has it open."


def test_solus_own_holders_keep_their_words_and_ignore_program() -> None:
    busy = DeviceBusyError(REF, "chip_read", program="x")
    assert str(busy) == f"{REF} is busy: its chip is being read."


def test_program_is_one_printable_line_of_at_most_64_chars() -> None:
    busy = DeviceBusyError(REF, None, program="a\x1b[1m\nb" + "z" * 100)
    assert busy.program is not None
    assert busy.program.isprintable() and len(busy.program) <= 64
    assert "\n" not in str(busy)
    assert str(DeviceBusyError(REF, None, program="\x00\n", another_program=True)).startswith(
        "Another program"
    )
