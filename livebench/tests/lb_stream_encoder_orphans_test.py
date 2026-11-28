"""After a `kill -9` of the streamer, the next start ends its orphaned encoders (P10 review, r1).

A camera encoder never reads its stdin, so a stalled camera's child never sees its parent die:
it would keep `/dev/videoN` busy. At its start (the hello's `facts`) the encoders part ends every
process of this user whose WHOLE environment is an encoder child's for a run folder under this
home that no live streamer holds (its `.lock` is free, or the folder is gone). The stand-ins here
are `sleep` processes this test starts in their own sessions; each is ended and awaited.
"""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from livebench.stream.robot import encoders

SLEEP = "/bin/sleep"


def _eo_folder(home: Path, link_hex: str, lock: bool = True) -> Path:
    folder = home / ".solus" / "stream" / "run" / link_hex
    folder.mkdir(parents=True, mode=0o700)
    if lock:
        (folder / ".lock").write_bytes(b"")
    return folder


class _EoChildren:
    def __init__(self) -> None:
        self.made: list[subprocess.Popen[bytes]] = []

    def start(self, env: dict[str, str]) -> subprocess.Popen[bytes]:
        proc = subprocess.Popen(  # noqa: S603 - a stand-in encoder that reads nothing
            [SLEEP, "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, env=env,
        )  # fmt: skip
        self.made.append(proc)
        return proc

    def end(self) -> None:
        for proc in self.made:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)


@pytest.fixture
def eo_children() -> Iterator[_EoChildren]:
    made = _EoChildren()
    yield made
    made.end()


def _eo_gone(proc: subprocess.Popen[bytes]) -> bool:
    try:
        return proc.wait(timeout=5) == -signal.SIGKILL
    except subprocess.TimeoutExpired:
        return False


def test_an_orphaned_encoder_of_a_dead_streamer_is_ended_at_the_next_start(
    tmp_path: Path, eo_children: _EoChildren
) -> None:
    home = tmp_path / "home"
    folder = _eo_folder(home, "00112233445566aa")
    orphan = eo_children.start(encoders.encoder_env(str(folder)))
    gone_folder = home / ".solus" / "stream" / "run" / "00112233445566bb"  # swept already
    swept = eo_children.start(encoders.encoder_env(str(gone_folder)))
    assert encoders.sweep_orphans(str(home)) == 2
    assert _eo_gone(orphan) and _eo_gone(swept)


def test_a_live_streamers_encoder_and_other_processes_are_left_alone(
    tmp_path: Path, eo_children: _EoChildren
) -> None:
    home = tmp_path / "home"
    live = _eo_folder(home, "00112233445566cc")
    held = os.open(live / ".lock", os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        kept = eo_children.start(encoders.encoder_env(str(live)))
        dead = _eo_folder(home, "00112233445566dd")
        other = eo_children.start({**encoders.encoder_env(str(dead)), "EXTRA": "1"})
        elsewhere = eo_children.start(encoders.encoder_env(str(tmp_path / "x" / "run")))
        assert encoders.sweep_orphans(str(home)) == 0
        assert all(p.poll() is None for p in (kept, other, elsewhere))
    finally:
        os.close(held)


def test_the_hello_sweeps_before_it_probes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []

    def sweep(home: str) -> int:
        order.append(home)
        return 0

    def probe() -> tuple[None, dict[str, object]]:
        order.append("probe")
        return None, {"h264": None, "vp8": False, "jpeg": False}

    monkeypatch.setattr(encoders, "sweep_orphans", sweep)
    monkeypatch.setattr(encoders, "probe_encoders", probe)
    monkeypatch.setattr(encoders, "video_nodes", lambda _dev: [])
    part = encoders.EncodersPart(SimpleNamespace(home=str(tmp_path), parts=[]))
    part.facts()
    assert order == [str(tmp_path), "probe"]
