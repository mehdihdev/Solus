"""SOLUSDEV-326 FU-F: a busy port the runner could attribute reaches the person with the program's
name (propose / confirm / re-interrogation all go through `propose_via_local`); without one, the
fallback words."""

from __future__ import annotations

from typing import Any

import pytest
from solus_api.core.errors import APIError
from solus_api.hardware.detect import propose_via_local
from solus_api.livebench.sessions import DeviceBusyError


class _Local:
    def __init__(self, error: DeviceBusyError) -> None:
        self._error = error

    def propose_device(self, device_ref: str, **_options: Any) -> Any:
        raise self._error


@pytest.mark.parametrize(
    ("program", "words"),
    [
        ("screen", "screen is using this port. Close it, then try again."),
        (
            None,
            "Another program is using this port. Close it (for example a serial monitor), "
            "then try again.",
        ),
    ],
)
async def test_the_409_carries_the_program_or_the_fallback(program: str | None, words: str) -> None:
    busy = DeviceBusyError("usb:S1", None, program, another_program=True)
    with pytest.raises(APIError) as raised:
        await propose_via_local(_Local(busy), "usb:S1", repo_root=None, budget_s=0.1)
    assert raised.value.status_code == 409 and raised.value.code == "device_busy"
    assert raised.value.message == words
    assert raised.value.details == [{"device_ref": "usb:S1", "holder": None, "program": program}]
