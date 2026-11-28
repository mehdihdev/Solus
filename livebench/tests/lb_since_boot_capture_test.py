"""SOLUSDEV-330 P3: the since-boot capture. A board that stamps its lines with `micros()` since it
booted (a 32-bit counter that wraps, then a restart), as a recording the replay transport plays
through the real lb06 driver; and its host-stamped twin, flat JSON lines the json-lines driver
stamps on the host when it reads them."""

import asyncio
import importlib.util
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from livebench.hardware.replay import load_recording, replay_opener
from livebench.plugins.jsonlines.jsonlines_driver import JsonLinesDriver
from livebench.plugins.lb06.lb06_driver import Lb06Driver
from livebench.plugins.lb06.lb06_lines import LineTransportParams
from solus_api.graph.codec import decode_json
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import HardwareConfig

FIXTURES = Path(__file__).resolve().parent / "fixtures"
COMMITTED = FIXTURES / "serial_lb06_since_boot.json"
DEVICE_ID = "usb:FAKE-ARM-0001"
HZ = 20
WRAPPED_START_US = 2**32 - 30_000_000
BEFORE_2001 = datetime(2001, 1, 1, tzinfo=UTC)


def _tsb_generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "make_since_boot_capture", FIXTURES / "make_since_boot_capture.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tsb_write(tmp_path: Path, *args: str) -> dict[str, Any]:
    """Run the generator into `tmp_path` and read back the one document it wrote."""
    assert _tsb_generator().main(["make_since_boot_capture.py", str(tmp_path), *args]) == 0
    (written,) = tmp_path.iterdir()
    document: dict[str, Any] = json.loads(written.read_text())
    return document


def _tsb_lines(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [json.loads(bytes.fromhex(frame["hex"])) for frame in document["frames"]]


def _tsb_first_at(document: dict[str, Any], seconds: float) -> dict[str, Any]:
    index = next(i for i, frame in enumerate(document["frames"]) if frame["t"] >= seconds)
    line: dict[str, Any] = json.loads(bytes.fromhex(document["frames"][index]["hex"]))
    return line


def _tsb_config(driver_id: str, binding: str) -> HardwareConfig:
    return HardwareConfig.model_validate(
        {
            "robot_entity_id": str(uuid.uuid4()),
            "identity": {"kind": "usb_serial", "binding": binding},
            "protocol": {"driver_id": driver_id, "params": {}},
            "provenance": {"identity": {"by": "detected"}, "protocol": {"by": "user"}},
        }
    )


async def _tsb_replay(path: Path, driver: Lb06Driver | JsonLinesDriver, count: int) -> list[Any]:
    """`count` packets out of the recording through the replay transport and `driver`, then
    proof that nothing more comes (the next read only waits)."""
    recording = load_recording(path)
    channel = replay_opener(recording)(recording.identity, {})
    config = _tsb_config(driver.driver_id, recording.identity.binding)
    source = driver.open(channel, LineTransportParams(), config)
    packets: list[TelemetryPacket] = []
    stream: AsyncIterator[TelemetryPacket] = source.__aiter__()
    try:
        while len(packets) < count:
            packets.append(await asyncio.wait_for(anext(stream), 5.0))
        if count == len(recording.frames):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(anext(stream), 0.3)
    finally:
        await source.aclose()
    return packets


def test_the_committed_capture_is_the_generators_default_output(tmp_path: Path) -> None:
    _tsb_write(tmp_path)
    assert (tmp_path / COMMITTED.name).read_bytes() == COMMITTED.read_bytes()
    assert COMMITTED.stat().st_size < 2_000_000


def test_the_capture_wraps_30_s_in_and_restarts_60_s_in() -> None:
    document = json.loads(COMMITTED.read_text())
    assert document["transport"] == "usb_serial" and document["binding"] == "FAKE-ARM-0001"
    lines = _tsb_lines(document)
    assert len(lines) == 90 * HZ
    assert (lines[0]["seq"], lines[0]["ts_us"]) == (0, WRAPPED_START_US)
    assert _tsb_first_at(document, 30.0)["ts_us"] == 0
    restart = _tsb_first_at(document, 60.0)
    assert (restart["seq"], restart["ts_us"]) == (0, 3_000_000)
    for before, after in zip(lines, lines[1:], strict=False):
        if after["seq"] != 0:
            assert after["seq"] == before["seq"] + 1
    assert [line["seq"] for line in lines].count(0) == 2  # one boot, one restart


def test_each_line_is_the_fake_arms_six_positions_on_a_slow_triangle() -> None:
    lines = _tsb_lines(json.loads(COMMITTED.read_text()))
    names = [f"servo{n}.position" for n in range(1, 7)]
    assert all(line["device_id"] == DEVICE_ID and line["schema_version"] == 1 for line in lines)
    assert all(sorted(line["values"]) == names for line in lines)
    assert lines[0]["units"] == dict.fromkeys(names, "deg")
    assert lines[0]["values"] == {name: 10.0 * n - 2.0 for n, name in enumerate(names, 1)}
    assert lines[HZ]["values"]["servo1.position"] == 10.0  # a quarter period: the rest point
    assert lines[2 * HZ]["values"]["servo6.position"] == 62.0  # half a period: the top


def test_every_line_decodes_with_a_time_before_2001() -> None:
    document = json.loads(COMMITTED.read_text())
    for frame in document["frames"]:
        packet = decode_json(bytes.fromhex(frame["hex"]))
        assert packet.device_id == DEVICE_ID and packet.timestamp < BEFORE_2001


async def test_the_capture_replays_through_the_lb06_driver() -> None:
    packets = await _tsb_replay(COMMITTED, Lb06Driver(), 90 * HZ)
    assert len(packets) == 1_800
    assert {packet.device_id for packet in packets} == {DEVICE_ID}
    assert packets[0].seq == 0 and packets[-1].seq == 30 * HZ - 1


async def test_the_host_stamped_twin_carries_only_values_and_is_stamped_on_read(
    tmp_path: Path,
) -> None:
    document = _tsb_write(tmp_path, "--host-stamped")
    assert document["binding"] == "FAKE-ARM-0001" and len(document["frames"]) == 120 * HZ
    names = sorted(f"servo{n}.position" for n in range(1, 7))
    assert all(sorted(line) == names for line in _tsb_lines(document))
    before = time.time_ns()
    packets = await _tsb_replay(tmp_path / "serial_json_host_stamped.json", JsonLinesDriver(), 3)
    after = time.time_ns()
    for packet in packets:
        stamped = packet.timestamp.timestamp() * 1e9
        assert before - 1e6 <= stamped <= after + 1e6
        assert packet.device_id == DEVICE_ID and packet.seq is None and packet.units == {}
    assert packets[0].values["servo1.position"] == 8.0


def test_the_binding_channels_and_unit_are_the_callers(tmp_path: Path) -> None:
    document = _tsb_write(tmp_path, "--binding", "X", "--channels", "a,b", "--unit", "")
    assert document["binding"] == "X"
    packet = decode_json(bytes.fromhex(document["frames"][0]["hex"]))
    assert packet.device_id == "usb:X"
    assert sorted(packet.values) == ["a", "b"] and packet.units == {}
    assert all("units" not in line for line in _tsb_lines(document))


def test_the_rate_is_the_callers(tmp_path: Path) -> None:
    document = _tsb_write(tmp_path, "--hz", "50")
    assert len(document["frames"]) == 90 * 50
    restart = _tsb_first_at(document, 60.0)
    assert (restart["seq"], restart["ts_us"]) == (0, 3_000_000)
    assert _tsb_lines(document)[1]["ts_us"] == WRAPPED_START_US + 20_000


@pytest.mark.parametrize("hz", ["0", "-5", "30", "1250", "2000"])
def test_a_rate_the_clock_cannot_honour_is_refused_and_writes_nothing(
    tmp_path: Path, hz: str
) -> None:
    """A rate must be a positive divisor of 1_000_000 and at most 1_000: anything else (none,
    a negative one, one whose tick truncates, one too fast) is a usage error."""
    with pytest.raises(SystemExit) as refused:
        _tsb_generator().main(["make_since_boot_capture.py", str(tmp_path), "--hz", hz])
    assert refused.value.code != 0
    assert list(tmp_path.iterdir()) == []


def test_a_divisor_rate_wraps_at_30_s_and_restarts_at_60_s(tmp_path: Path) -> None:
    document = _tsb_write(tmp_path, "--hz", "25")
    assert len(document["frames"]) == 90 * 25
    assert _tsb_first_at(document, 30.0)["ts_us"] == 0
    restart = _tsb_first_at(document, 60.0)
    assert (restart["seq"], restart["ts_us"]) == (0, 3_000_000)
