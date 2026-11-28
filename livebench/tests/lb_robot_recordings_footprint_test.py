"""What the robot's recorder writes under `~/.solus/recordings/<run id>/` (P10 review, round 1).

Through `record`, a cut and `record_stop` (and a crash's leftover), every name ever seen in the
run folder is one of `meta.json`, `.lock`, `done.json`, `NNNNNN.open` or `NNNNNN.mcap`: the
footprint the contract must list. A later edit that writes any other file here goes red.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from lb_stream_recorder_test import BIG_FREE, _rct_crash, _RctRig
from livebench.stream.robot import recorder

FOOTPRINT = re.compile(r"meta\.json|\.lock|done\.json|[0-9]{6}\.(open|mcap)")


@pytest.fixture
def rf_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _RctRig:
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    os.chmod(home / ".solus", 0o700)
    monkeypatch.setenv("HOME", str(home))
    free = SimpleNamespace(f_bavail=BIG_FREE // 4096, f_frsize=4096)
    monkeypatch.setattr(os, "statvfs", lambda _path: free)
    made = _RctRig(home)
    made.open()
    return made


def _rf_names(folder: Path) -> set[str]:
    return set(os.listdir(folder)) if folder.exists() else set()


def _rf_stray(names: set[str]) -> set[str]:
    return {name for name in names if not FOOTPRINT.fullmatch(name)}


def test_record_a_cut_and_record_stop_write_only_the_footprint(rf_rig: _RctRig) -> None:
    seen: set[str] = set()
    assert rf_rig.ask("record")["ok"]
    rf_rig.message()
    seen |= _rf_names(rf_rig.run_dir())
    assert {"meta.json", ".lock", "000000.open"} <= seen
    rf_rig.clock.now += recorder.SEGMENT_SECONDS
    rf_rig.part.counters()  # the cut: 000000.open becomes 000000.mcap
    rf_rig.message()
    seen |= _rf_names(rf_rig.run_dir())
    assert {"000000.mcap", "000001.open"} <= seen
    rf_rig.ask("record_stop")
    seen |= _rf_names(rf_rig.run_dir())
    assert "done.json" in seen
    assert _rf_stray(seen) == set()


def test_a_crash_leaves_only_the_footprint(rf_rig: _RctRig) -> None:
    rf_rig.ask("record")
    rf_rig.message()
    _rct_crash(rf_rig.run_dir())
    assert _rf_stray(_rf_names(rf_rig.run_dir())) == set()


def test_the_footprint_check_catches_a_stray_name() -> None:
    assert _rf_stray({"meta.json", "000001.mcap", "000001.mcap.tmp", "notes.txt"}) == {
        "000001.mcap.tmp",
        "notes.txt",
    }
