"""The laptop's partial files of a pull (P10-18; spec 1.12 "The laptop's partial files").

A `.part` and its side file live in `<spool>/robot/<run id>/` (0700 folders, 0600 files). They
are removed when their segment is filed and when the pull stops `digest`, `failed`,
`converter_failed` or `project_cap`, and when the run is deleted; a cancelled pull keeps them for
a later Pull. The sweep removes what was untouched for `PULL_PART_TTL_S`, nothing younger, and the
held bytes count against the project cap.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import stat
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from robot_link_peer import PEER_RUN
from solus_api.livebench.robot_link import pull_client
from solus_api.livebench.robot_link.link_types import REC_READ_MAX
from solus_api.livebench.robot_link.pull_client import (
    PulledSegment,
    PullResult,
    RobotPull,
    drop_pull_parts,
    pull_held_bytes,
    sweep_pull_parts,
)
from test_pull_client import (
    SEGMENTS,
    WAIT_S,
    _pct_files,
    _pct_one_segment,
    _pct_pull,
    _pct_quota,
    _pct_run,
    _pct_run_dir,
    _pct_said,
    _PctFiler,
    _PctRig,
)

OTHER_RUN = UUID("0ddba11c-0000-4000-8000-00000000beef")
PEER_END_S = 5.0  # a closed control ends the peer within a few loop turns


class _TpcdGate:
    """A worker-thread call held where it starts until the test releases it."""

    def __init__(self) -> None:
        self.entered, self.release = threading.Event(), threading.Event()

    def hold(self) -> None:
        self.entered.set()
        assert self.release.wait(WAIT_S)


def _tpcd_open_under(root: Path) -> list[str]:
    """The files under `root` this process holds a descriptor on (`/proc/self/fd`)."""
    held: list[str] = []
    for fd in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):
            if (target := os.readlink(f"/proc/self/fd/{fd}")).startswith(str(root.resolve())):
                held.append(target)
    return sorted(held)


async def _tpcd_cancel_held(
    rig: _PctRig, gate: _TpcdGate, spool: Path
) -> tuple[list[str], asyncio.Task[PullResult]]:
    """Run the pull, cancel it while `gate` holds its thread; what it held then, and the task."""
    task = asyncio.create_task(rig.pull.run())
    try:
        assert await asyncio.to_thread(gate.entered.wait, WAIT_S)
        task.cancel()
        for _ in range(50):  # loop turns, never time: an unshielded part is closed by now
            await asyncio.sleep(0)
        return _tpcd_open_under(spool), task
    finally:
        gate.release.set()
        await asyncio.wait({task}, timeout=WAIT_S)
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=WAIT_S)


def _pcd_mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


class _PcdModes(_PctFiler):
    """Notes the modes of the run's folders and files while a segment is being filed."""

    def __init__(self) -> None:
        super().__init__()
        self.modes: list[tuple[int, int, int]] = []

    async def __call__(self, segment: PulledSegment, filed: Callable[[], Awaitable[None]]) -> None:
        run_dir = segment.path.parent
        modes = (_pcd_mode(run_dir.parent), _pcd_mode(run_dir), _pcd_mode(segment.path))
        self.modes.append(modes)
        await super().__call__(segment, filed)


async def _pcd_interrupted(spool: Path) -> int:
    """A pull cut inside its first segment: the `.part` and its side file stay. Answers `cut`."""
    cut = random.randrange(1, len(SEGMENTS[0].data))
    async with _pct_pull(spool, cut_rec_at=cut) as rig:
        assert (await _pct_run(rig)).end == "interrupted"
    assert (_pct_run_dir(spool) / "000000.mcap.part").stat().st_size == cut
    return cut


# --- filed, and the modes -----------------------------------------------------------------
async def test_a_filed_segment_leaves_no_part_and_no_side_file(tmp_path: Path) -> None:
    filer = _PcdModes()
    async with _pct_pull(tmp_path, filer=filer) as rig:
        assert (await _pct_run(rig)).end == "done"
    assert filer.side_files == [True, True, True]  # kept until the segment is filed
    assert filer.modes == [(0o700, 0o700, 0o600)] * 3
    assert _pct_files(tmp_path) == []
    assert not _pct_run_dir(tmp_path).exists()


# --- the ends that remove ----------------------------------------------------------------------
async def test_a_digest_stop_removes_the_part(tmp_path: Path) -> None:
    async with _pct_pull(tmp_path, hostile_rec="digest_lies") as rig:
        assert (await _pct_run(rig)).end == "digest"
    assert _pct_files(tmp_path) == []


async def test_a_converter_failure_removes_the_segment_and_its_side_file(tmp_path: Path) -> None:
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        assert (await _pct_run(rig)).end == "converter_failed"
    assert len(rig.filer.filed) == 1
    assert _pct_files(tmp_path) == []


async def test_a_project_cap_stop_removes_the_held_part(tmp_path: Path) -> None:
    await _pcd_interrupted(tmp_path)
    quota = _pct_quota(held=lambda: pull_held_bytes(tmp_path, [PEER_RUN]), cap=1)
    async with _pct_pull(tmp_path, quota=quota) as rig:
        assert (await _pct_run(rig)).end == "project_cap"
    assert _pct_files(tmp_path) == []


async def test_a_failed_pull_removes_the_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _pcd_interrupted(tmp_path)

    def broken(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(pull_client._PcPart, "finish", broken)
    async with _pct_pull(tmp_path) as rig:
        assert (await _pct_run(rig)).end == "failed"
    assert _pct_files(tmp_path) == []


async def test_a_deleted_run_drops_its_parts(tmp_path: Path) -> None:
    await _pcd_interrupted(tmp_path)
    drop_pull_parts(tmp_path, PEER_RUN)
    assert _pct_files(tmp_path) == [] and not _pct_run_dir(tmp_path).exists()
    drop_pull_parts(tmp_path, OTHER_RUN)  # a run with no parts: nothing to do


# --- the end that keeps -------------------------------------------------------------------
async def test_a_cancelled_pull_keeps_its_part_for_a_later_pull(tmp_path: Path) -> None:
    holder: list[RobotPull] = []
    seen = [0]

    def cancel_on_second(line: dict[str, Any]) -> dict[str, Any]:
        if line["op"] == "rec_data":
            seen[0] += 1
            if seen[0] == 2:
                holder[0].cancel()
        return line

    script = _pct_one_segment(REC_READ_MAX * 3)
    async with _pct_pull(tmp_path, tamper=cancel_on_second, **script) as rig:
        holder.append(rig.pull)
        assert (await _pct_run(rig)).end == "cancelled"
    run_dir = _pct_run_dir(tmp_path)
    assert (run_dir / "000000.mcap.part").stat().st_size == REC_READ_MAX
    assert (run_dir / "000000.mcap.ranges").read_text() == f"{REC_READ_MAX}\n"


# --- the sweep ----------------------------------------------------------------------------
async def test_the_sweep_removes_only_parts_untouched_for_the_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pull_client, "PULL_PART_TTL_S", 60.0)
    old_dir, young_dir = tmp_path / "robot" / str(PEER_RUN), tmp_path / "robot" / str(OTHER_RUN)
    for folder in (old_dir, young_dir):
        folder.mkdir(parents=True, mode=0o700)
        (folder / "000000.mcap.part").write_bytes(b"x" * 10)
        (folder / "000000.mcap.ranges").write_text("10\n")
    past = time.time() - 120
    for name in ("000000.mcap.part", "000000.mcap.ranges"):
        os.utime(old_dir / name, (past, past))
    assert sweep_pull_parts(tmp_path) == 2
    assert not old_dir.exists()
    assert sorted(p.name for p in young_dir.iterdir()) == ["000000.mcap.part", "000000.mcap.ranges"]
    assert sweep_pull_parts(tmp_path / "nowhere") == 0


async def test_the_sweep_never_follows_a_link_out_of_the_spool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pull_client, "PULL_PART_TTL_S", 60.0)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.part").write_bytes(b"keep")
    past = time.time() - 120
    os.utime(outside / "keep.part", (past, past))
    spool = tmp_path / "spool"
    (spool / "robot").mkdir(parents=True)
    (spool / "robot" / str(PEER_RUN)).symlink_to(outside)
    sweep_pull_parts(spool)
    assert (outside / "keep.part").read_bytes() == b"keep"


async def test_the_sweep_keeps_a_live_pulls_just_emptied_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pull_client, "PULL_PART_TTL_S", 60.0)
    live, stale = tmp_path / "robot" / str(PEER_RUN), tmp_path / "robot" / str(OTHER_RUN)
    for folder in (live, stale):
        folder.mkdir(parents=True, mode=0o700)  # empty: a pull between its segments
    past = time.time() - 120
    os.utime(stale, (past, past))
    assert sweep_pull_parts(tmp_path) == 0
    assert live.is_dir() and not stale.exists()


class _TpcdVanishing:
    """A folder's listing whose `.part` is renamed away by a pull before the sweep stats it."""

    def __init__(self, entries: Any) -> None:
        self._entries = entries

    def __enter__(self) -> _TpcdVanishing:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._entries.close()

    def __iter__(self) -> Iterator[os.DirEntry[str]]:
        for entry in self._entries:
            if entry.name.endswith(".part"):
                os.unlink(entry.path)
            yield entry


async def test_the_sweep_skips_an_entry_that_vanishes_and_sweeps_the_other_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pull_client, "PULL_PART_TTL_S", 60.0)
    racing, other = tmp_path / "robot" / str(PEER_RUN), tmp_path / "robot" / str(OTHER_RUN)
    past = time.time() - 120
    for folder in (racing, other):
        folder.mkdir(parents=True, mode=0o700)
        for name in ("000000.mcap.part", "000000.mcap.ranges"):
            (folder / name).write_bytes(b"x")
            os.utime(folder / name, (past, past))
    real = os.scandir

    def scandir(path: Any) -> Any:
        return _TpcdVanishing(real(path)) if Path(path) == racing else real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert sweep_pull_parts(tmp_path) == 3  # the vanished `.part` is skipped, not counted
    assert not racing.exists() and not other.exists()


async def test_a_run_folder_removed_between_segments_is_made_again(tmp_path: Path) -> None:
    calls = [0]

    async def filed_then_swept() -> int:
        calls[0] += 1
        if calls[0] == 2:  # segment 0 filed, its files gone: the folder is empty
            _pct_run_dir(tmp_path).rmdir()
        return 0

    async with _pct_pull(tmp_path, quota=_pct_quota(filed=filed_then_swept)) as rig:
        assert (await _pct_run(rig)).end == "done"
    assert len(rig.filer.filed) == 3 and _pct_files(tmp_path) == []


# --- every descriptor closed once, never under a running thread; the control always closed ---
async def test_a_cancel_during_a_disk_write_closes_the_part_only_after_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, real = _TpcdGate(), pull_client._PcPart.append

    def held_append(part: Any, data: bytes) -> None:
        gate.hold()
        real(part, data)

    monkeypatch.setattr(pull_client._PcPart, "append", held_append)
    async with _pct_pull(tmp_path) as rig:
        during, task = await _tpcd_cancel_held(rig, gate, tmp_path)
    run_dir = _pct_run_dir(tmp_path).resolve()
    assert during == [str(run_dir / "000000.mcap.part"), str(run_dir / "000000.mcap.ranges")]
    assert task.cancelled() and _tpcd_open_under(tmp_path) == []
    assert (run_dir / "000000.mcap.ranges").read_text() == f"{len(SEGMENTS[0].data)}\n"


async def test_a_cancel_while_a_part_is_opened_closes_what_the_thread_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, made = _TpcdGate(), []

    class HeldPart(pull_client._PcPart):
        def __init__(self, folder: Path, name: str) -> None:
            super().__init__(folder, name)
            made.append(self)
            gate.hold()

    monkeypatch.setattr(pull_client, "_PcPart", HeldPart)
    try:
        async with _pct_pull(tmp_path) as rig:
            _, task = await _tpcd_cancel_held(rig, gate, tmp_path)
        after = _tpcd_open_under(tmp_path)
    finally:
        for part in made:
            part.close()
    assert task.cancelled() and len(made) == 1 and after == []


async def test_a_drop_that_cannot_remove_a_file_logs_its_count_and_answers_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """K34(c): a real refused unlink (no double of the drop), counted, logged, the file kept."""
    caplog.set_level(logging.INFO, logger=pull_client.__name__)
    real = Path.unlink

    def refused(path: Path, missing_ok: bool = False) -> None:
        if path.name == "000000.mcap":
            raise PermissionError("a disk's secret-text")
        real(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", refused)
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        result = await _pct_run(rig)
        await rig.peer.wait_ended(PEER_END_S)
    assert result.end == "converter_failed"
    said = [line for line in _pct_said(caplog) if line.startswith("robot_link.pull_")]
    assert f"robot_link.pull_drop_failed: run={PEER_RUN} files=1" in said
    assert said[-1].startswith(f"robot_link.pull_end: run={PEER_RUN} end=converter_failed ")
    assert _pct_files(tmp_path) == [_pct_run_dir(tmp_path) / "000000.mcap"]
    assert "secret-text" not in caplog.text


async def test_a_drop_that_removes_everything_logs_no_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=pull_client.__name__)
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        assert (await _pct_run(rig)).end == "converter_failed"
    assert not any("pull_drop_failed" in line for line in _pct_said(caplog))
    assert _pct_files(tmp_path) == [] and not _pct_run_dir(tmp_path).exists()


def test_the_drop_counts_each_file_it_could_not_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "robot" / str(OTHER_RUN)
    run_dir.mkdir(parents=True, mode=0o700)
    for name in ("000000.mcap.part", "000000.mcap.ranges", "000001.mcap"):
        (run_dir / name).write_bytes(b"x")
    real = Path.unlink

    def refused(path: Path, missing_ok: bool = False) -> None:
        if path.name != "000001.mcap":
            raise PermissionError("refused")
        real(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", refused)
    assert drop_pull_parts(tmp_path, OTHER_RUN) == 2
    assert sorted(p.name for p in run_dir.iterdir()) == ["000000.mcap.part", "000000.mcap.ranges"]
    monkeypatch.setattr(Path, "unlink", real)
    assert drop_pull_parts(tmp_path, OTHER_RUN) == 0 and not run_dir.exists()
    assert drop_pull_parts(tmp_path, OTHER_RUN) == 0  # gone already: nothing failed


def _pct_unlistable(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """`os.scandir` of `folder` refused (EACCES or EIO), every other listing real."""
    real = os.scandir

    def scandir(path: Any = ".") -> Any:
        if Path(path) == folder:
            raise PermissionError("a disk's secret-text")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def test_a_drop_that_cannot_list_the_run_s_folder_counts_it_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling (c) of the third review: what a drop could not list stays, so it is counted."""
    run_dir = tmp_path / "robot" / str(OTHER_RUN)
    run_dir.mkdir(parents=True, mode=0o700)
    (run_dir / "000000.mcap.part").write_bytes(b"x")
    _pct_unlistable(monkeypatch, run_dir)

    assert drop_pull_parts(tmp_path, OTHER_RUN) == 1
    assert sweep_pull_parts(tmp_path) == 0  # the hourly sweep goes on past it
    assert (run_dir / "000000.mcap.part").exists()


def test_a_drop_whose_folder_cannot_be_removed_counts_it_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "robot" / str(OTHER_RUN)
    run_dir.mkdir(parents=True, mode=0o700)
    (run_dir / "000000.mcap").write_bytes(b"x")

    def refused(path: Path) -> None:
        raise PermissionError("refused")

    monkeypatch.setattr(Path, "rmdir", refused)
    assert drop_pull_parts(tmp_path, OTHER_RUN) == 1
    assert run_dir.exists() and not (run_dir / "000000.mcap").exists()


async def test_a_pull_s_drop_that_cannot_list_its_folder_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=pull_client.__name__)
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        _pct_unlistable(monkeypatch, _pct_run_dir(tmp_path))
        result = await _pct_run(rig)
        await rig.peer.wait_ended(PEER_END_S)
    assert result.end == "converter_failed"
    said = [line for line in _pct_said(caplog) if line.startswith("robot_link.pull_")]
    assert f"robot_link.pull_drop_failed: run={PEER_RUN} files=1" in said
    assert "secret-text" not in caplog.text


@pytest.mark.parametrize("held", ["unlink", "held_bytes"])
async def test_a_cancel_during_a_pull_s_other_disk_calls_waits_for_the_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """K34(c): `_file`'s removals and the cap's disk reads run through `_pc_off_loop` too."""
    gate, ended, real = _TpcdGate(), list[str](), pull_client._pc_unlink

    def held_unlink(path: Path) -> int:
        gate.hold()
        ended.append(path.name)
        return real(path)

    def held_bytes() -> int:
        gate.hold()
        ended.append("held")
        return 0

    if held == "unlink":
        monkeypatch.setattr(pull_client, "_pc_unlink", held_unlink)
    quota = _pct_quota(held=held_bytes if held == "held_bytes" else lambda: 0)
    async with _pct_pull(tmp_path, quota=quota) as rig:
        task = asyncio.create_task(rig.pull.run())
        try:
            assert await asyncio.to_thread(gate.entered.wait, WAIT_S)
            task.cancel()
            for _ in range(50):  # loop turns, never time
                await asyncio.sleep(0)
            waited = not task.done()
        finally:
            gate.release.set()
            await asyncio.wait({task}, timeout=WAIT_S)
    assert waited and task.cancelled()
    assert ended == (["000000.mcap"] if held == "unlink" else ["held"])


async def test_a_cancel_during_the_drop_ends_the_drop_then_closes_the_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate, real = _TpcdGate(), pull_client.drop_pull_parts

    def held_drop(spool: Path, run_id: UUID) -> None:
        gate.hold()
        real(spool, run_id)

    monkeypatch.setattr(pull_client, "drop_pull_parts", held_drop)
    async with _pct_pull(tmp_path, filer=_PctFiler(fail=True)) as rig:
        _, task = await _tpcd_cancel_held(rig, gate, tmp_path)
        await rig.peer.wait_ended(PEER_END_S)
    assert task.cancelled() and _pct_files(tmp_path) == []


# --- the held bytes and the project cap ---------------------------------------------------
async def test_held_parts_count_against_the_project_cap_before_writing(tmp_path: Path) -> None:
    other = tmp_path / "robot" / str(OTHER_RUN)
    other.mkdir(parents=True, mode=0o700)
    (other / "000000.mcap.part").write_bytes(b"h" * 1000)
    assert pull_held_bytes(tmp_path, [PEER_RUN, OTHER_RUN]) == 1000
    held = lambda: pull_held_bytes(tmp_path, [PEER_RUN, OTHER_RUN])  # noqa: E731
    quota = _pct_quota(held=held, cap=len(SEGMENTS[0].data) + 999)
    async with _pct_pull(tmp_path, quota=quota) as rig:
        result = await _pct_run(rig)
        reads = [line for line in rig.peer.received if line.op == "rec_read"]
    assert result.end == "project_cap" and reads == []
    assert _pct_files(tmp_path) == [other / "000000.mcap.part"]
