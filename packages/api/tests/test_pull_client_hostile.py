"""A hostile robot computer against the pull client (P10-18; spec 1.12, 1.7, 1.2).

What a robot computer sends is untrusted: a listed name, a size, an offset, a length and a digest
are each checked before a byte is written, and nothing is ever written outside the run's own
folder `<spool>/robot/<run id>/` (here nothing is left at all: a refused pull drops its parts).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from robot_link_peer import PEER_NONCE, PEER_RUN, PEER_SHA
from solus_api.livebench.robot_link.link_control import LinkControl
from solus_api.livebench.robot_link.link_types import (
    CONTROL_LINE_MAX,
    LINK_PROTO,
    ROBOT_SEGMENT_MAX,
    ROBOT_SEGMENTS,
)
from solus_api.livebench.robot_link.link_wire import RecordKind, pack_record
from solus_api.livebench.robot_link.pull_client import PULL_SIDE_MAX, RobotPull
from solus_api.livebench.runs.recording_budget import RecordingBudget
from test_pull_client import (
    SEGMENTS,
    WAIT_S,
    _pct_files,
    _pct_pull,
    _pct_quota,
    _pct_reads,
    _pct_run,
    _pct_run_dir,
    _PctFiler,
    _PctTime,
)

Tamper = Callable[[dict[str, Any]], dict[str, Any]]
OTHER_RUN = UUID("0ddba11c-0000-4000-8000-00000000beef")


def _pch_on(op: str, edit: Callable[[dict[str, Any]], dict[str, Any]]) -> Tamper:
    return lambda line: edit(line) if line["op"] == op else line


def _pch_first_name(name: str) -> Tamper:
    def edit(line: dict[str, Any]) -> dict[str, Any]:
        first, *rest = line["segments"]
        return {**line, "segments": [{**first, "name": name}, *rest]}

    return _pch_on("rec_list", edit)


def _pch_segments(count: int, size: int) -> Tamper:
    listed = [{"name": f"{i:06d}.mcap", "size": size, "sha256": "0" * 64} for i in range(count)]
    return _pch_on("rec_list", lambda line: {**line, "segments": listed})


def _pch_one_byte(line: dict[str, Any]) -> dict[str, Any]:
    data = base64.b64decode(line["data"])[:1]
    sha = hashlib.sha256(data).hexdigest()
    return {**line, "data": base64.b64encode(data).decode(), "sha256": sha}


async def _pch_refused(tmp_path: Path, word: str, **script: Any) -> list[Any]:
    """Run one pull against `script`; it ends `word`, reads nothing it refused, leaves nothing."""
    spool = tmp_path / "spool"
    async with _pct_pull(spool, **script) as rig:
        result = await _pct_run(rig)
        reads = _pct_reads(rig.peer)
    assert result.end == word
    assert rig.filer.filed == []
    assert [p for p in tmp_path.rglob("*") if not p.is_dir()] == []
    return reads


# --- the list -------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["../x", "/etc/passwd", "000001.MCAP", "000001.mcap\n", ""])
async def test_a_listed_name_off_the_grammar_is_refused(tmp_path: Path, name: str) -> None:
    assert await _pch_refused(tmp_path, "refused", tamper=_pch_first_name(name)) == []


async def test_a_listed_parent_name_from_the_peer_is_refused(tmp_path: Path) -> None:
    assert await _pch_refused(tmp_path, "refused", hostile_rec="parent_name") == []


async def test_a_listed_size_over_the_segment_bound_is_refused(tmp_path: Path) -> None:
    edit = _pch_segments(1, ROBOT_SEGMENT_MAX + 1)
    assert await _pch_refused(tmp_path, "refused", tamper=edit) == []


async def test_sizes_summing_past_the_run_cap_are_refused(tmp_path: Path) -> None:
    edit = _pch_segments(31, ROBOT_SEGMENT_MAX)  # 527 MiB
    assert await _pch_refused(tmp_path, "refused", tamper=edit) == []


async def test_more_than_the_segment_count_is_refused(tmp_path: Path) -> None:
    edit = _pch_segments(ROBOT_SEGMENTS + 1, 1)
    assert await _pch_refused(tmp_path, "refused", tamper=edit) == []


async def test_a_list_of_another_run_or_twice_the_same_name_is_refused(tmp_path: Path) -> None:
    other = _pch_on("rec_list", lambda line: {**line, "run": str(OTHER_RUN)})
    assert await _pch_refused(tmp_path / "a", "refused", tamper=other) == []
    twice = _pch_first_name("000001.mcap")
    assert await _pch_refused(tmp_path / "b", "refused", tamper=twice) == []


# --- the ranges -------------------------------------------------------------------------------
async def test_a_rec_data_at_another_offset_is_refused(tmp_path: Path) -> None:
    edit = _pch_on("rec_data", lambda line: {**line, "offset": line["offset"] + 1})
    assert len(await _pch_refused(tmp_path, "refused", tamper=edit)) == 1


async def test_a_rec_data_longer_than_asked_is_refused(tmp_path: Path) -> None:
    assert len(await _pch_refused(tmp_path, "refused", hostile_rec="data_longer")) == 1


@pytest.mark.parametrize("data", ["abc", "a===", "QQ=Q"])
async def test_a_rec_data_whose_base64_is_invalid_is_refused(tmp_path: Path, data: str) -> None:
    edit = _pch_on("rec_data", lambda line: {**line, "data": data})
    assert len(await _pch_refused(tmp_path, "refused", tamper=edit)) <= 1


async def test_an_empty_rec_data_before_the_end_is_refused(tmp_path: Path) -> None:
    empty = hashlib.sha256(b"").hexdigest()
    edit = _pch_on("rec_data", lambda line: {**line, "data": "", "sha256": empty})
    assert len(await _pch_refused(tmp_path, "refused", tamper=edit)) == 1


async def test_a_rec_data_whose_digest_is_not_of_its_bytes_writes_nothing(tmp_path: Path) -> None:
    reads = await _pch_refused(tmp_path, "digest", hostile_rec="data_digest_lies")
    assert [r.offset for r in reads] == [0, 0, 0]


@pytest.mark.parametrize("key", ["run", "name"])
async def test_a_rec_data_for_another_run_or_name_is_refused(tmp_path: Path, key: str) -> None:
    value = str(OTHER_RUN) if key == "run" else "000002.mcap"
    edit = _pch_on("rec_data", lambda line: {**line, key: value})
    assert len(await _pch_refused(tmp_path, "refused", tamper=edit)) == 1


async def test_a_listed_size_the_robot_cannot_serve_is_refused(tmp_path: Path) -> None:
    reads = await _pch_refused(tmp_path, "refused", hostile_rec="size_lies")
    assert [r.offset for r in reads] == [0, len(SEGMENTS[0].data)]


# --- the disk ---------------------------------------------------------------------------------
async def test_a_planted_symlink_at_the_part_path_is_never_followed(tmp_path: Path) -> None:
    spool, outside = tmp_path / "spool", tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    run_dir = _pct_run_dir(spool)
    run_dir.mkdir(parents=True, mode=0o700)
    (run_dir / "000000.mcap.part").symlink_to(outside)
    async with _pct_pull(spool) as rig:
        result = await _pct_run(rig)
    assert result.end == "failed" and rig.filer.filed == []
    assert outside.read_bytes() == b"keep"
    assert _pct_files(spool) == []


async def test_a_planted_hard_link_at_the_part_path_is_never_written(tmp_path: Path) -> None:
    spool, outside = tmp_path / "spool", tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    run_dir = _pct_run_dir(spool)
    run_dir.mkdir(parents=True, mode=0o700)
    os.link(outside, run_dir / "000000.mcap.part")
    async with _pct_pull(spool) as rig:
        assert (await _pct_run(rig)).end == "failed"
    assert outside.read_bytes() == b"keep"


async def test_a_side_file_that_would_pass_its_entries_is_refused(tmp_path: Path) -> None:
    fake = _PctTime()
    spool = tmp_path / "spool"
    async with _pct_pull(spool, fake=fake, tamper=_pch_on("rec_data", _pch_one_byte)) as rig:
        result = await asyncio.wait_for(rig.pull.run(), WAIT_S)
        reads = _pct_reads(rig.peer)
    assert result.end == "refused" and len(reads) == PULL_SIDE_MAX + 1 == 1025
    assert [p for p in tmp_path.rglob("*") if not p.is_dir()] == []


# --- the control budget -----------------------------------------------------------------------
class _PchPipeRobot:
    """A robot of two OS pipes: the test writes exactly what it says; nothing reads the laptop."""

    def __init__(self) -> None:
        self._transports: list[asyncio.BaseTransport] = []
        self._fds: list[int] = []
        self.exited = asyncio.Event()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        out_r, out_w = os.pipe()
        in_r, in_w = os.pipe()
        self._fds = [in_r]
        self.stdout = asyncio.StreamReader(limit=CONTROL_LINE_MAX + 64)
        reader = self.stdout
        rt, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), open(out_r, "rb", buffering=0)
        )
        self.stdin = await self._writer(in_w)
        self.out = await self._writer(out_w)
        self._transports.append(rt)

    async def _writer(self, fd: int) -> asyncio.StreamWriter:
        loop = asyncio.get_running_loop()
        protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader())
        transport, _ = await loop.connect_write_pipe(lambda: protocol, open(fd, "wb", buffering=0))
        self._transports.append(transport)
        return asyncio.StreamWriter(transport, protocol, None, loop)

    async def say(self, data: bytes) -> None:
        self.out.write(data)
        await asyncio.wait_for(self.out.drain(), WAIT_S)

    async def wait(self) -> object:
        return await self.exited.wait()

    def kill_group(self) -> None:
        self.exited.set()

    async def aclose(self) -> None:
        for transport in self._transports:
            if not isinstance(transport, asyncio.WriteTransport):
                transport.close()
            elif transport.get_write_buffer_size() or not transport.is_closing():
                transport.abort()  # a closing transport with data left would wait forever
        for fd in self._fds:
            os.close(fd)
        await asyncio.sleep(0)


def _pch_hello() -> bytes:
    body = {
        "v": 1, "sha": PEER_SHA, "mode": "pull", "py": [3, 12, 3], "time_ns": time.time_ns(),
        "mono_ns": time.monotonic_ns(), "cipher": "chacha20poly1305", "distros": [],
        "encoders": {"h264": None, "vp8": False, "jpeg": False}, "cams": [], "can": [],
        "disk_free": 0, "rec_used": 0, "leftovers": [],
    }  # fmt: skip
    return f"{LINK_PROTO} {PEER_NONCE} {json.dumps(body)}\n".encode()


def _pch_big_counters() -> bytes:
    """A VALID counters line of exactly `CONTROL_LINE_MAX` bytes (JSON whitespace pads it)."""
    counters = {
        "op": "counters", "sent": 0, "sent_udp": 0, "sent_ssh": 0,
        "drops": {"queue": 0, "budget": 0, "reader": 0},
        "rec": {"state": "off", "run": None, "bytes": 0, "reason": None}, "enc": [],
    }  # fmt: skip
    body = json.dumps(counters).encode()
    return pack_record(RecordKind.JSON, body[:-1] + b" " * (CONTROL_LINE_MAX - len(body)) + b"}")


async def test_two_hundred_records_of_one_mib_in_a_second_end_the_pull_over_budget(
    tmp_path: Path,
) -> None:
    fake, robot = _PctTime(), _PchPipeRobot()
    await robot.start()
    control = LinkControl(
        robot, nonce=PEER_NONCE, sha=PEER_SHA, mode="pull", grace_s=0.2,
        clock=fake.clock, sleep=fake.sleep,
    )  # fmt: skip
    pull = RobotPull(
        control, run_id=PEER_RUN, spool=tmp_path / "spool", budget=RecordingBudget(),
        quota=_pct_quota(), filer=_PctFiler(), clock=fake.clock, sleep=fake.sleep,
    )  # fmt: skip
    record = _pch_big_counters()

    async def flood() -> None:
        await robot.say(_pch_hello())
        for _ in range(200):
            await robot.say(record)

    flooding = asyncio.create_task(flood())
    try:
        result = await asyncio.wait_for(pull.run(), WAIT_S)
    finally:
        flooding.cancel()
        await asyncio.gather(flooding, return_exceptions=True)
        await control.aclose()
        await robot.aclose()
    assert result.end == "over_budget"
    assert [p for p in tmp_path.rglob("*") if not p.is_dir()] == []
