"""The serial-port busy error and what may hold a serial device (SOLUSDEV-326).

Lived in `livebench/sessions.py`, which re-exports both names; it has its own module since
the session manager outgrew the file-size cap (merge of the final hardware onboarding).
"""

from typing import Literal

#: What holds a serial device in the local runner (SOLUSDEV-326, livebench's serial owner).
SerialPurpose = Literal["session", "interrogation", "upload", "chip_read", "bus_operation"]
_HELD_BY: dict[str, str] = {
    "session": "a Live Bench session has it open",
    "interrogation": "Solus is listening to it",
    "upload": "firmware is being uploaded to it",
    "chip_read": "its chip is being read",
    "bus_operation": "a guided hardware step is using it",
}


_ANOTHER_PROGRAM = (
    "Another program is using this port. Close it (for example a serial monitor), then try again."
)
_PROGRAM_MAX_CHARS = 64


def _one_line(text: str | None) -> str | None:
    """Untrusted text as one printable line of at most 64 characters, or None when empty."""
    cleaned = " ".join("".join(c if c.isprintable() else " " for c in text or "").split())
    return cleaned[:_PROGRAM_MAX_CHARS].rstrip() or None


class DeviceBusyError(Exception):
    """Something else has the device open — busy is never silence (SOLUSDEV-326). `holder` names
    what, for the caller's own holder (the same member, in the same project); None for anyone
    else's — a teammate's, another project's, another program's — which is never named."""

    def __init__(
        self,
        device_ref: str,
        holder: SerialPurpose | None,
        program: str | None = None,
        *,
        another_program: bool = False,
    ) -> None:
        """`another_program`: a program outside Solus holds the port (not a teammate's holder,
        which stays unnamed); `program` names it when known — untrusted text, reduced to one
        printable line. Both only apply when `holder` is None."""
        self.program = _one_line(program) if holder is None else None
        if holder is not None:
            message = f"{device_ref} is busy: {_HELD_BY.get(holder, 'something else has it open')}."
        elif self.program:
            message = f"{self.program} is using this port. Close it, then try again."
        elif another_program:
            message = _ANOTHER_PROGRAM
        else:
            message = f"{device_ref} is busy: something else has it open."
        super().__init__(message)
        self.device_ref, self.holder = device_ref, holder

    def details(self) -> list[dict[str, str | None]]:
        return [{"device_ref": self.device_ref, "holder": self.holder, "program": self.program}]
