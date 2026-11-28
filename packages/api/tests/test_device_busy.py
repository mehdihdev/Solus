"""The serial-port busy error, in its own module since the merge of SOLUSDEV-326's final
onboarding (the session manager re-exports it, so every importer keeps working).

Busy is never silence: the caller's own holder is named by its purpose; anyone else's is never
named; a program outside Solus is named only by untrusted text reduced to one printable line.
"""

from __future__ import annotations

import pytest
from solus_api.livebench import device_busy, sessions
from solus_api.livebench.device_busy import DeviceBusyError


def test_the_session_manager_re_exports_the_same_names() -> None:
    assert sessions.DeviceBusyError is device_busy.DeviceBusyError
    assert sessions.SerialPurpose is device_busy.SerialPurpose


@pytest.mark.parametrize(
    ("holder", "words"),
    [
        ("session", "a Live Bench session has it open"),
        ("interrogation", "Solus is listening to it"),
        ("upload", "firmware is being uploaded to it"),
        ("chip_read", "its chip is being read"),
        ("bus_operation", "a guided hardware step is using it"),
    ],
)
def test_the_callers_own_holder_is_named_by_its_purpose(holder: str, words: str) -> None:
    error = DeviceBusyError("usb:1a86:7523", holder)  # type: ignore[arg-type]

    assert str(error) == f"usb:1a86:7523 is busy: {words}."
    assert error.details() == [{"device_ref": "usb:1a86:7523", "holder": holder, "program": None}]


def test_a_named_holder_never_carries_a_program_name() -> None:
    error = DeviceBusyError("usb:1", "session", "minicom", another_program=True)

    assert error.program is None
    assert "minicom" not in str(error)


def test_an_unnamed_holder_says_only_that_something_else_has_it() -> None:
    error = DeviceBusyError("usb:1", None)

    assert str(error) == "usb:1 is busy: something else has it open."
    assert error.details() == [{"device_ref": "usb:1", "holder": None, "program": None}]


def test_another_program_is_said_without_a_name_when_none_is_known() -> None:
    error = DeviceBusyError("usb:1", None, another_program=True)

    assert str(error) == (
        "Another program is using this port. Close it (for example a serial monitor), "
        "then try again."
    )


def test_a_known_program_is_named_in_the_words_and_the_details() -> None:
    error = DeviceBusyError("usb:1", None, "Arduino IDE", another_program=True)

    assert str(error) == "Arduino IDE is using this port. Close it, then try again."
    assert error.details() == [{"device_ref": "usb:1", "holder": None, "program": "Arduino IDE"}]


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("  mini\ncom\t\x00 ", "mini com"),
        ("a" * 200, "a" * 64),
        ("x" * 63 + " tail", "x" * 63),
        ("\x1b[31m\n\r", "[31m"),
    ],
)
def test_a_program_name_is_untrusted_text_reduced_to_one_printable_line(
    raw: str, shown: str
) -> None:
    error = DeviceBusyError("usb:1", None, raw)

    assert error.program == shown
    assert "\n" not in str(error) and "\x00" not in str(error)


@pytest.mark.parametrize("raw", ["", "   ", "\n\t", "\x00\x01"])
def test_an_empty_program_name_is_no_name(raw: str) -> None:
    error = DeviceBusyError("usb:1", None, raw, another_program=True)

    assert error.program is None
    assert str(error).startswith("Another program is using this port.")
