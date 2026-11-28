"""SOLUSDEV-330 P3 — writes `serial_lb06_since_boot.json`: a board on its own clock, as a recording.

The fake arm of `packages/api/tests/fixtures/fake_arm.py` (`usb:FAKE-ARM-0001`, its six position
channels), but stamped the way a small board stamps: `ts_us` is `micros()` since it booted, a
32-bit counter. No vendor and no product: every name and number is made up. There is no
randomness and no libm: the same run writes the same bytes (a test regenerates and compares).

    python make_since_boot_capture.py [out_dir] [--binding B] [--channels a,b,...] [--unit U]
                                      [--hz N] [--host-stamped]

Defaults: `out_dir` beside this file, binding `FAKE-ARM-0001`, channels `servo1.position` to
`servo6.position`, unit `deg` (an empty `--unit` writes no units), 20 Hz. `--hz` is a positive
divisor of 1_000_000 and at most 1_000 (anything else is a usage error, nothing written). Frame k
is at t = k / hz; one tick is 1_000_000 / hz µs.

Since boot (`serial_lb06_since_boot.json`, 90 s), one LB-06 line a frame:

     0 s   the board has been up 71.6 min: `ts_us` starts 30 s short of 2^32
    30 s   `micros()` wraps: `ts_us` is 0 again, `seq` runs on
    60 s   the board restarts: `seq` is 0 again and `ts_us` runs from 3 s since boot

Host-stamped (`--host-stamped`: `serial_json_host_stamped.json`, 120 s): each line holds only
`{channel: value}` (no `device_id`, `ts_us`, `seq` or `units`), the same values; the json-lines
driver stamps it on the host when it reads it.

Values: channel i (from 0) rests at 10 (i + 1) plus a triangle of ±2 with a 4 s period, in
integer thousandths.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Final

BINDING: Final = "FAKE-ARM-0001"
CHANNELS: Final = tuple(f"servo{n}.position" for n in range(1, 7))
UNIT: Final = "deg"
HZ: Final = 20
#: A rate is a divisor of one second in µs (the tick is exact, so the wrap and the restart fall
#: on their frames) and at most this many frames a second (the file stays bounded).
US_PER_S: Final = 1_000_000
MAX_HZ: Final = 1_000
SINCE_BOOT_FILE: Final = "serial_lb06_since_boot.json"
HOST_STAMPED_FILE: Final = "serial_json_host_stamped.json"
SINCE_BOOT_SECONDS: Final = 90
HOST_STAMPED_SECONDS: Final = 120

#: The board's clock: a 32-bit `micros()`, 30 s short of wrapping when the capture starts.
MODULUS_US: Final = 2**32
WRAP_IN_US: Final = 30_000_000
#: The restart: `seq` back to 0 and `ts_us` from this far since the new boot.
RESTART_AT_SECONDS: Final = 60
BOOTED_US: Final = 3_000_000

#: The triangle, in thousandths: ±2 around a rest of 10 (i + 1), one period every 4 s.
REST_STEP_MILLI: Final = 10_000
TRIANGLE_MILLI: Final = 2_000
TRIANGLE_PERIOD_SECONDS: Final = 4


def _sbc_triangle_milli(k: int, hz: int) -> int:
    """A triangle in [-TRIANGLE_MILLI, TRIANGLE_MILLI], rising from the bottom at frame 0."""
    period = TRIANGLE_PERIOD_SECONDS * hz
    phase = k % period
    span = 4 * TRIANGLE_MILLI
    if 2 * phase < period:
        return -TRIANGLE_MILLI + span * phase // period
    return 3 * TRIANGLE_MILLI - span * phase // period


def _sbc_values(channels: tuple[str, ...], k: int, hz: int) -> dict[str, float]:
    wave = _sbc_triangle_milli(k, hz)
    return {name: (REST_STEP_MILLI * (i + 1) + wave) / 1000 for i, name in enumerate(channels)}


def _sbc_clock(k: int, hz: int) -> tuple[int, int]:
    """Frame k's (seq, ts_us): since boot, wrapping at 2^32, restarted 60 s in."""
    tick = 1_000_000 // hz
    restart = RESTART_AT_SECONDS * hz
    if k < restart:
        return k, (MODULUS_US - WRAP_IN_US + k * tick) % MODULUS_US
    return k - restart, BOOTED_US + (k - restart) * tick


def _sbc_line(payload: dict[str, object]) -> bytes:
    return (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _sbc_since_boot_line(
    binding: str, channels: tuple[str, ...], unit: str, hz: int, k: int
) -> bytes:
    seq, ts_us = _sbc_clock(k, hz)
    payload: dict[str, object] = {
        "device_id": f"usb:{binding}",
        "schema_version": 1,
        "seq": seq,
        "ts_us": ts_us,
        "values": _sbc_values(channels, k, hz),
    }
    if unit:
        payload["units"] = dict.fromkeys(channels, unit)
    return _sbc_line(payload)


def _sbc_document(binding: str, lines: list[bytes], hz: int) -> str:
    frames = [{"t": round(k / hz, 3), "hex": line.hex()} for k, line in enumerate(lines)]
    document = {"transport": "usb_serial", "binding": binding, "frames": frames}
    return json.dumps(document, indent=1) + "\n"


def _sbc_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=Path(argv[0]).name if argv else None)
    parser.add_argument("out_dir", nargs="?", default=str(Path(__file__).resolve().parent))
    parser.add_argument("--binding", default=BINDING)
    parser.add_argument("--channels", default=",".join(CHANNELS))
    parser.add_argument("--unit", default=UNIT)
    parser.add_argument("--hz", type=int, default=HZ)
    parser.add_argument("--host-stamped", action="store_true")
    args = parser.parse_args(argv[1:])
    if not 0 < args.hz <= MAX_HZ or US_PER_S % args.hz:
        parser.error(f"--hz must be a positive divisor of {US_PER_S} and at most {MAX_HZ}")
    return args


def main(argv: list[str]) -> int:
    args = _sbc_arguments(argv)
    channels = tuple(name for name in args.channels.split(",") if name)
    hz: int = args.hz
    if args.host_stamped:
        lines = [
            _sbc_line(dict(_sbc_values(channels, k, hz))) for k in range(HOST_STAMPED_SECONDS * hz)
        ]
        name = HOST_STAMPED_FILE
    else:
        lines = [
            _sbc_since_boot_line(args.binding, channels, args.unit, hz, k)
            for k in range(SINCE_BOOT_SECONDS * hz)
        ]
        name = SINCE_BOOT_FILE
    (Path(args.out_dir) / name).write_text(_sbc_document(args.binding, lines, hz))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
