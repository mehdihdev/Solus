"""`esptool` as a `FlashRunner` for ESP32-family chips (SOLUSDEV-326 P5): argument lists only,
the binary pinned at construction, never shell=True (CLAUDE.md §7).

Proven on fixtures only: no real board has been flashed with it, and nothing constructs it
outside its tests. It writes the application image and nothing else: never a whole-chip erase,
never the bootloader or the partition table, never `--force`.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Final

from livebench.deploy.flash import FlashError, FlashPhase
from livebench.plugins.arduino.arduino_flash import run_cli

TOOL: Final = "esptool"
#: The lowest offset an application may be written at: below it are the bootloader (0x1000) and
#: the partition table (0x8000) of the default layout.
MIN_APP_OFFSET: Final = 0x10000
_SECTOR: Final = 0x1000
_CHIP: Final = re.compile(r"esp32(?:[a-z][0-9])?")  # esp32, esp32s3, esp32c6: never `auto`
_OFFSET: Final = re.compile(r"0x[0-9a-f]{5,8}")
_KEEP: Final = ("--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep")


class EsptoolRunner:
    """One board's flash tool. Every value that reaches an argument list is checked here once."""

    def __init__(
        self,
        *,
        binary: str | None,
        port: str,
        chip: str = "esp32",
        baud: int = 460800,
        app_offset: str = "0x10000",
    ) -> None:
        if not binary or not Path(binary).is_absolute():
            raise FlashError(f"{TOOL} binary must be an absolute pinned path")
        if not Path(binary).is_file() or not os.access(binary, os.X_OK):
            raise FlashError(f"{TOOL} not found at its pinned path")
        if not isinstance(port, str) or not port.startswith("/"):
            raise FlashError("the port must be an absolute device path")
        if not isinstance(chip, str) or not _CHIP.fullmatch(chip):
            raise FlashError("unknown chip")
        if type(baud) is not int or baud <= 0:
            raise FlashError("the baud rate must be a positive integer")
        if (
            not isinstance(app_offset, str)
            or not _OFFSET.fullmatch(app_offset)
            or int(app_offset, 16) < MIN_APP_OFFSET
            or int(app_offset, 16) % _SECTOR
        ):
            raise FlashError("the application offset must be a sector at or above 0x10000")
        self._offset = app_offset
        self._prefix: Final = (
            binary,
            "--chip",
            chip,
            "--port",
            port,
            "--baud",
            str(baud),
            "--before",
            "default_reset",
            "--after",
            "hard_reset",
        )

    def chip_id_argv(self) -> list[str]:
        return [*self._prefix, "chip_id"]

    def write_argv(self, artifact: Path) -> list[str]:
        # Absolute, so a file name can never be read as an option.
        return [*self._prefix, "write_flash", *_KEEP, self._offset, str(artifact.absolute())]

    def verify_argv(self, artifact: Path) -> list[str]:
        return [*self._prefix, "verify_flash", self._offset, str(artifact.absolute())]

    def read_argv(self, out: Path, size: int) -> list[str]:
        """Read `size` bytes of the application region into `out`: the current firmware, saved
        before a write replaces it."""
        if not out.is_absolute() or type(size) is not int or size <= 0:
            raise FlashError("a read needs an absolute file and a positive size")
        return [*self._prefix, "read_flash", self._offset, str(size), str(out)]

    async def run(self, phase: FlashPhase, target: str, artifact: Path) -> None:
        # write_flash erases only the region it writes, so the erasing phase erases nothing. It
        # asks the chip for its id instead: a board that does not answer fails here, before any
        # write, and the orchestrator reports it unchanged.
        if phase is FlashPhase.ERASING:
            await run_cli(self.chip_id_argv(), tool=TOOL)
        elif phase is FlashPhase.WRITING:
            await run_cli(self.write_argv(artifact), tool=TOOL)
        elif phase is FlashPhase.VERIFYING:
            await run_cli(self.verify_argv(artifact), tool=TOOL)
