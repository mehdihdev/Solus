"""SOLUSDEV-326 — the chip read's avrdude in the real sandbox (docs/api/code-arduino-development.md,
Chip read): the pinned, sealed avrdude reads a scripted bootloader on a pseudo-terminal and
sends no write. No serial device is involved."""

import os
import threading
import time
from pathlib import Path

import pytest

from code_paths import overlay_module  # isort: skip

chip = overlay_module("arduino_chip")
process = overlay_module("arduino_process")

NANO = "arduino:avr:nano:cpu=atmega328"

# STK500v1 as the avrdude `arduino` programmer speaks it: command byte -> request length.
_STK_READS = {0x30: 2, 0x41: 3, 0x42: 22, 0x45: 7, 0x50: 2, 0x51: 2, 0x55: 4, 0x74: 5, 0x75: 2}
_CHIP = bytes(range(256)) * 4 + b"\xff" * (32 * 1024 - 1536) + b"B" * 512


def _scripted_bootloader(master: int, seen: list[int], answers: bool) -> None:
    """A bootloader on the pseudo-terminal's master end. It serves reads only: a command
    outside `_STK_READS` (a page write, an erase, a fuse) is recorded and never answered."""
    pending, address = b"", 0
    while True:
        try:
            chunk = os.read(master, 256)
        except OSError:
            return
        if not chunk:
            return
        pending += chunk
        while pending and len(pending) >= _STK_READS.get(pending[0], 1):
            size = _STK_READS.get(pending[0])
            if size is None:
                seen.append(pending[0])
                return
            command, pending = pending[:size], pending[size:]
            seen.append(command[0])
            reply = b""
            if command[0] == 0x41:  # the programmer's version parameters
                reply = bytes([{0x80: 2, 0x81: 4, 0x82: 18}.get(command[1], 3)])
            elif command[0] == 0x55:  # load a word address
                address = (command[1] | command[2] << 8) * 2
            elif command[0] == 0x74:  # read a page
                reply = _CHIP[address : address + (command[1] << 8 | command[2])]
            elif command[0] == 0x75:
                reply = b"\x1e\x95\x0f"
            os.write(master, b"\x14" + reply + b"\x10" if answers else b"\x00\x00")


@pytest.mark.parametrize("answers", [True, False])
def test_real_bubblewrap_avrdude_reads_a_scripted_bootloader_and_sends_no_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """The pinned avrdude, sealed, in the real sandbox. The held node is a pseudo-terminal
    whose other end is this test; no serial device is involved."""
    import platform

    install = overlay_module("arduino_install")
    pins = overlay_module("arduino_manifest")
    runtime = chip.ArduinoRuntime()
    if platform.system() != "Linux" or platform.machine() not in {"aarch64", "arm64"}:
        pytest.skip("reviewed sandbox is Linux ARM64")
    if not process.BWRAP.is_file() or process.BWRAP.stat().st_uid != 0:
        pytest.skip("requires the actual host-owned Bubblewrap executable")
    packages = runtime.root / "data/packages"
    if not (packages / pins.AVRDUDE_PATH).is_file() or not runtime.cli_path.is_file():
        pytest.skip("the Arduino runtime is not installed here")
    images: dict[str, int] = {}
    monkeypatch.setattr(process, "_CLI_IMAGES", images)  # the cap of four is per process
    job = tmp_path / "job"
    for part in ("data/packages", "output", "home", "tmp"):
        (job / part).mkdir(parents=True)
    master, slave = os.openpty()
    seen: list[int] = []
    threading.Thread(target=_scripted_bootloader, args=(master, seen, answers), daemon=True).start()
    descriptors = [install.open_directory(job), install.open_directory(packages)]
    descriptors.append(os.open(os.ttyname(slave), os.O_PATH | os.O_NOFOLLOW))
    try:
        argv = chip.avrdude_argv(
            runtime,
            job,
            NANO,
            115200,
            job_fd=descriptors[0],
            packages_fd=descriptors[1],
            device_fd=descriptors[2],
            image=process.sealed_image(packages / pins.AVRDUDE_PATH, pins.AVRDUDE_SHA256),
        )
        run = process.run_bounded(
            argv, cwd=job, env=process.closed_environment(job), deadline=time.monotonic() + 60
        )
    finally:
        for descriptor in (*descriptors, slave, master, *images.values()):
            os.close(descriptor)
    assert seen and set(seen) <= set(_STK_READS), [hex(command) for command in seen]
    if not answers:  # what a board at another speed looks like: no sync, nothing read
        assert not run["ok"] and run["exit_code"] and not list((job / "output").iterdir())
        assert set(seen) == {0x30}
        return
    assert run["ok"], run["stderr_tail"]
    assert chip.parse_signature((job / "output/signature.hex").read_bytes()) == "1e950f"
    assert (job / "output/flash.bin").read_bytes() == _CHIP
    assert {0x74, 0x75} <= set(seen)
