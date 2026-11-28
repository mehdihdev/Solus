"""SOLUSDEV-330 P10-11 (P10 spec 1.11): the live decoder's parent, with the child faked and real.

A fake child is a short script run as `python -I -c <script> <pid file>`: it writes its pid (and a
grandchild's, where it makes one) to the file, so the test can see each process end. No sleep on
the test's side but a bounded wait for a process to be gone; every decoder is closed by its test."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mcap.reader import make_reader
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.recordings.ros2 import open_bag
from solus_api.livebench.robot_link import link_decoder as ld
from solus_api.livebench.robot_link import link_types as lt

_TLD_BAG = Path(__file__).parent / "fixtures" / "recordings" / "bench_mcap_plain.mcap"
_TLD_WAIT_S = 30.0
_TLD_AT = 1_700_000_000_000_000
_TLD_FAKE_PRELUDE = """
import json, os, select, struct, subprocess, sys, time
HEAD = struct.Struct('>BI')
def tld_read(n):
    data = b''
    while len(data) < n:
        part = os.read(0, n - len(data))
        if not part:
            sys.exit(0)
        data += part
    return data
def tld_answer(kind, body):
    os.write(1, HEAD.pack(kind, len(body)) + body)
def tld_readings(c, at, devices):
    tld_answer(1, json.dumps({'c': c, 'at_us': at, 'devices': devices}).encode())
pids = [os.getpid()]
if sys.argv[2] == 'group':
    pids.append(subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)']).pid)
with open(sys.argv[1], 'a') as f:
    f.write(''.join(f'{p}\\n' for p in pids))
if sys.argv[2] == 'exit4':
    sys.exit(4)
while True:
    kind, length = HEAD.unpack(tld_read(5))
    body = tld_read(length)
    if kind == 1:
        tld_readings(json.loads(body)['c'], 0, [])
        continue
    c, at = struct.unpack('>Hq', body[:10])
"""
_TLD_FAKE_ENDINGS = {
    "echo": (
        "    waiting = 1.0 if select.select([0], [], [], 0.3)[0] else 0.0\n"
        "    tld_readings(c, at, [{'device_id': '/fake', 'values': {'waiting': waiting},"
        " 'units': {'waiting': 'n'}}])\n"
    ),
    "group": "    time.sleep(120)\n",
    "hang": "    time.sleep(120)\n",
    "bad_id": "    tld_readings(c, at, [{'device_id': 'bad id', 'values': {'x': 1.0},"
    " 'units': {}}])\n",
    "nan": '    tld_answer(1, b\'{"c": %d, "at_us": %d, "devices": [{"device_id": "/f",'
    ' "values": {"x": NaN}, "units": {}}]}\' % (c, at))\n',
    "wrong_c": "    tld_readings(c + 1, at, [])\n",
    "kind_9": "    tld_answer(9, b'')\n",
    "signals": "    tld_readings(c, at, [{'device_id': '/f', 'values': {f's{i}': 1.0 for i in"
    " range(257)}, 'units': {}}])\n",
    "exit4": "",
}


def _tld_command(tmp_path: Path, variant: str) -> tuple[str, ...]:
    script = _TLD_FAKE_PRELUDE + _TLD_FAKE_ENDINGS[variant]
    return (sys.executable, "-I", "-c", script, str(tmp_path / "pids"), variant)


def _tld_pids(tmp_path: Path) -> list[int]:
    path = tmp_path / "pids"
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def _tld_alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] != "Z"
    except (OSError, IndexError):
        return False


async def _tld_gone(pid: int) -> bool:
    """Whether `pid` is gone (or a zombie) within the wait; a bounded poll."""
    for _ in range(200):
        if not _tld_alive(pid):
            return True
        await asyncio.sleep(0.025)
    return False


def _tld_state(decoder: ld.LinkDecoder) -> ld.DecoderState:
    """The decoder's state, read afresh: a type checker would carry an `== "running"` narrowing
    of the attribute past the close that changes it."""
    return decoder.stats.state


@contextlib.asynccontextmanager
async def _tld_decoder(
    tmp_path: Path,
    variant: str | None,
    *,
    deadline_s: float = lt.DECODE_DEADLINE_S,
    queue_bytes: int = lt.DECODER_QUEUE_BYTES,
) -> AsyncIterator[tuple[ld.LinkDecoder, list[ld.DecodedOutput]]]:
    outputs: list[ld.DecodedOutput] = []
    command = ld.DECODER_COMMAND if variant is None else _tld_command(tmp_path, variant)
    decoder = ld.LinkDecoder(
        outputs.append,
        link_id="link-1",
        command=command,
        deadline_s=deadline_s,
        queue_bytes=queue_bytes,
    )
    try:
        yield decoder, outputs
    finally:
        await asyncio.wait_for(decoder.aclose(), _TLD_WAIT_S)
        for pid in _tld_pids(tmp_path):  # whatever a failed test left
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


async def _tld_settled(decoder: ld.LinkDecoder) -> None:
    await asyncio.wait_for(decoder.settled(), _TLD_WAIT_S)


def _tld_define(decoder: ld.LinkDecoder, c: int = 1) -> bool:
    return decoder.define(c, "/fake", "pkg/msg/Fake", "numbers", "float64 x\n")


async def test_one_record_is_in_flight_at_a_time(tmp_path: Path) -> None:
    async with _tld_decoder(tmp_path, "echo") as (decoder, outputs):
        assert _tld_define(decoder)
        assert all(decoder.message(1, _TLD_AT + i, bytes(12)) for i in range(3))
        await _tld_settled(decoder)
    assert [type(output) for output in outputs] == [ld.DecodedReadings] * 3
    for i, output in enumerate(outputs):
        assert isinstance(output, ld.DecodedReadings)
        (packet,) = output.packets
        assert packet.device_id == "/fake"
        assert packet.values == {"waiting": 0.0}  # nothing more was written before the answer
        assert packet.units == {"waiting": "n"}
        assert packet.timestamp == datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            microseconds=_TLD_AT + i
        )


async def test_past_the_deadline_the_group_is_killed_restarted_once_then_stopped(
    tmp_path: Path,
) -> None:
    async with _tld_decoder(tmp_path, "group", deadline_s=0.5) as (decoder, outputs):
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        assert decoder.message(1, _TLD_AT + 1, bytes(12))
        await _tld_settled(decoder)
        stats = decoder.stats
        assert (stats.state, stats.reason, stats.restarts) == ("stopped", "decoder_stopped", 1)
        assert not decoder.message(1, _TLD_AT + 2, bytes(12))
        pids = _tld_pids(tmp_path)
        assert len(pids) == 4  # two children, each with a grandchild in its group
        assert all([await _tld_gone(pid) for pid in pids])
    assert outputs == []


async def test_one_deadline_restarts_the_child_with_its_definitions(tmp_path: Path) -> None:
    async with _tld_decoder(tmp_path, "hang", deadline_s=0.5) as (decoder, _):
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        await _tld_settled(decoder)
        stats = decoder.stats
        assert (stats.state, stats.reason, stats.restarts) == ("running", "decoder_deadline", 1)


_TLD_PROTOCOL = ("bad_id", "nan", "wrong_c", "kind_9", "signals")


@pytest.mark.parametrize("variant", _TLD_PROTOCOL)
async def test_an_answer_that_fails_the_parents_models_ends_the_child(
    tmp_path: Path, variant: str
) -> None:
    async with _tld_decoder(tmp_path, variant) as (decoder, outputs):
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        await _tld_settled(decoder)
        assert (decoder.stats.reason, decoder.stats.restarts) == ("decoder_protocol", 1)
        first = _tld_pids(tmp_path)[0]
        assert await _tld_gone(first)
        assert decoder.message(1, _TLD_AT + 1, bytes(12))
        await _tld_settled(decoder)
        assert (decoder.stats.state, decoder.stats.reason) == ("stopped", "decoder_stopped")
    assert outputs == []


async def test_the_queue_drops_new_records_past_its_bytes_and_counts_them(tmp_path: Path) -> None:
    record = len(ld.decoder_unit_record(ld.DECODER_IN_MESSAGE, 1, _TLD_AT, bytes(12)))
    async with _tld_decoder(tmp_path, "hang", queue_bytes=3 * record) as (decoder, _):
        taken = [decoder.message(1, _TLD_AT + i, bytes(12)) for i in range(5)]
        assert taken == [True, True, True, False, False]
        assert decoder.stats.dropped == 2


async def test_aclose_ends_the_child(tmp_path: Path) -> None:
    async with _tld_decoder(tmp_path, "echo") as (decoder, _):
        assert _tld_define(decoder)
        await _tld_settled(decoder)
        (pid,) = _tld_pids(tmp_path)
        assert _tld_alive(pid)
        await asyncio.wait_for(decoder.aclose(), _TLD_WAIT_S)
        assert await _tld_gone(pid)
        assert decoder.stats.state == "closed"
        assert not _tld_define(decoder)


async def test_a_cage_refusal_is_unconfined_and_nothing_is_decoded(tmp_path: Path) -> None:
    async with _tld_decoder(tmp_path, "exit4") as (decoder, outputs):
        assert decoder.message(1, _TLD_AT, bytes(12))
        await _tld_settled(decoder)
        stats = decoder.stats
        assert (stats.state, stats.reason, stats.restarts) == (
            "unconfined",
            "decoder_unconfined",
            0,
        )
        assert not decoder.message(1, _TLD_AT + 1, bytes(12))
    assert outputs == []
    assert len(_tld_pids(tmp_path)) == 1


def _tld_joint_state() -> tuple[str, str, bytes]:
    with _TLD_BAG.open("rb") as stream:
        summary = make_reader(stream).get_summary()
    texts = {schema.name: schema.data.decode() for schema in summary.schemas.values()}
    channels, items = open_bag(_TLD_BAG, "mcap")
    channel = next(ch for ch in channels if ch.topic == "/joint_states")
    data = next(item.data for item in items if item.channel == channel.index)
    return channel.type, texts[channel.type], data


async def test_the_real_child_decodes_and_refuses_through_the_parent(tmp_path: Path) -> None:
    type_name, text, data = _tld_joint_state()
    async with _tld_decoder(tmp_path, None) as (decoder, outputs):
        assert decoder.define(1, "/joint_states", type_name, "numbers", text)
        assert decoder.define(2, "/odd", "pkg/msg/Odd", "numbers", None)
        assert decoder.message(1, _TLD_AT, data)
        await _tld_settled(decoder)
        assert decoder.stats.state == "running"
        assert decoder.stats.refused == 1
    assert _tld_state(decoder) == "closed"
    refusal, readings = outputs
    assert refusal == ld.DecodedRefusal(c=2, reason="definition")
    assert isinstance(readings, ld.DecodedReadings)
    names = sorted(packet.device_id for packet in readings.packets)
    joints = ("arm", "wheel_left_joint", "wheel_right_joint")
    assert names == [f"/joint_states/{joint}" for joint in joints]


async def test_a_record_the_parent_refuses_to_build_is_not_queued(tmp_path: Path) -> None:
    deliver: Callable[[ld.DecodedOutput], None] = lambda _: None  # noqa: E731
    decoder = ld.LinkDecoder(deliver, link_id="link-1", command=_tld_command(tmp_path, "echo"))
    try:
        assert not decoder.message(ld.DECODER_CHANNEL_MAX + 1, _TLD_AT, b"")
        assert not decoder.define(1, "/fake", "pkg/msg/Fake", "numbers", "x" * (70 * 1024))
        assert decoder.stats.state == "idle"
    finally:
        await asyncio.wait_for(decoder.aclose(), _TLD_WAIT_S)


# --- the log lines carry their context in their message -----------------------------------------

_TLD_FACTS = r"link=link-1 state=\w+ reason=\w+ restarts=\d+ dropped=\d+ refused=\d+"


def _tld_said(caplog: pytest.LogCaptureFixture, words: str) -> list[str]:
    """The messages of the lines of `words`, as the app's one console sink writes them."""
    sink = _ConsoleFormatter()
    lines = [r for r in caplog.records if r.getMessage().partition(":")[0] == words]
    return [str(json.loads(sink.format(r))["message"]) for r in lines]


async def test_a_restart_names_the_link_and_its_counts_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ld.__name__)
    async with _tld_decoder(tmp_path, "hang", deadline_s=0.5) as (decoder, _):
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        await _tld_settled(decoder)
    (started,) = _tld_said(caplog, "live decoder child started")  # the next record restarts it
    assert re.fullmatch(f"live decoder child started: {_TLD_FACTS}", started)
    assert " reason=None restarts=0 " in started
    (restarts,) = _tld_said(caplog, "live decoder child restarts")
    assert re.fullmatch(f"live decoder child restarts: {_TLD_FACTS}", restarts)
    assert " reason=decoder_deadline restarts=1 " in restarts


async def test_a_stop_names_the_link_and_its_reason_through_the_sink(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ld.__name__)
    async with _tld_decoder(tmp_path, "group", deadline_s=0.5) as (decoder, _):
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        assert decoder.message(1, _TLD_AT + 1, bytes(12))
        await _tld_settled(decoder)
    (stopped,) = _tld_said(caplog, "live decoder stopped")
    assert re.fullmatch(f"live decoder stopped: {_TLD_FACTS}", stopped)
    assert " state=stopped reason=decoder_stopped restarts=1 " in stopped


async def test_an_output_not_taken_names_its_error_type_never_its_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=ld.__name__)

    def refuse(_: ld.DecodedOutput) -> None:
        raise RuntimeError("a taker's secret-text")

    decoder = ld.LinkDecoder(refuse, link_id="link-1", command=_tld_command(tmp_path, "echo"))
    try:
        assert _tld_define(decoder)
        assert decoder.message(1, _TLD_AT, bytes(12))
        await _tld_settled(decoder)
    finally:
        await asyncio.wait_for(decoder.aclose(), _TLD_WAIT_S)
    (taken,) = _tld_said(caplog, "live decoder output not taken")
    assert re.fullmatch(f"live decoder output not taken: {_TLD_FACTS} error=RuntimeError", taken)
    assert "secret-text" not in caplog.text


def test_the_unconfined_warning_names_the_platform_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=ld.__name__)
    ld._ld_warn_unconfined.__wrapped__()
    said = _tld_said(caplog, "live decoder child runs unconfined")
    assert said == [f"live decoder child runs unconfined: platform={sys.platform}"]
