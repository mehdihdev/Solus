"""The streamer's entry point (P10-03; spec 1.5): root, argv and digest checks before anything.

`stream_main(argv)` refuses root (exit 5), anything but `<file> <32 lowercase hex> link|pull`
(exit 2), and a file whose name is not the SHA-256 of its bytes or that is reached through a
symlink (exit 3). Only good input reaches `serve_stream`, once.
"""

from __future__ import annotations

import hashlib
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from livebench.stream.robot import entry, streamer

NONCE = "0123456789abcdef0123456789abcdef"
ZIPAPP_BYTES = b"PK\x03\x04 a stand-in for the streamer's zipapp"


@pytest.fixture
def pyz(tmp_path: Path) -> tuple[Path, str]:
    sha = hashlib.sha256(ZIPAPP_BYTES).hexdigest()
    path = tmp_path / f"{sha}.pyz"
    path.write_bytes(ZIPAPP_BYTES)
    return path, sha


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def fake_serve(*args: Any) -> int:
        calls.append(args)
        return 0

    monkeypatch.setattr(streamer, "serve_stream", fake_serve)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    return calls


def test_root_is_refused_before_anything(
    pyz: tuple[Path, str], served: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert entry.stream_main([str(pyz[0]), NONCE, "link"], 0, 7) == 5
    assert served == []


@pytest.mark.parametrize(
    "args",
    [
        [],
        [NONCE],
        [NONCE, "push"],
        [NONCE, "LINK"],
        [NONCE, "link", "extra"],
        ["0" * 31, "link"],
        ["0" * 33, "link"],
        [NONCE.upper(), "link"],
        [NONCE[:-1] + "g", "pull"],
        ["", "link"],
    ],
    ids=["none", "no_mode", "other_mode", "upper_mode", "extra", "nonce31", "nonce33",
         "upper_nonce", "non_hex", "empty_nonce"],
)  # fmt: skip
def test_bad_argv_is_refused(
    pyz: tuple[Path, str], served: list[tuple[Any, ...]], args: list[str]
) -> None:
    assert entry.stream_main([str(pyz[0]), *args], 0, 7) == 2
    assert served == []


def test_a_file_whose_name_is_not_its_digest_is_refused(
    tmp_path: Path, served: list[tuple[Any, ...]]
) -> None:
    other = tmp_path / ("ab" * 32 + ".pyz")
    other.write_bytes(ZIPAPP_BYTES)
    assert entry.stream_main([str(other), NONCE, "link"], 0, 7) == 3
    assert served == []


def test_a_file_with_the_right_digest_but_another_suffix_is_refused(
    pyz: tuple[Path, str], served: list[tuple[Any, ...]]
) -> None:
    renamed = pyz[0].with_suffix(".zip")
    pyz[0].rename(renamed)
    assert entry.stream_main([str(renamed), NONCE, "link"], 0, 7) == 3
    assert served == []


def test_a_missing_file_is_refused(tmp_path: Path, served: list[tuple[Any, ...]]) -> None:
    assert entry.stream_main([str(tmp_path / ("cd" * 32 + ".pyz")), NONCE, "pull"], 0, 7) == 3
    assert served == []


def test_a_symlinked_file_is_refused(
    pyz: tuple[Path, str], tmp_path: Path, served: list[tuple[Any, ...]]
) -> None:
    real, sha = pyz
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = elsewhere / f"{sha}.pyz"
    link.symlink_to(real)
    assert entry.stream_main([str(link), NONCE, "link"], 0, 7) == 3
    assert served == []


@pytest.mark.parametrize("mode", ["link", "pull"])
def test_good_input_serves_once(
    pyz: tuple[Path, str], served: list[tuple[Any, ...]], mode: str
) -> None:
    path, sha = pyz
    assert entry.stream_main([str(path), NONCE, mode], 0, 7) == 0
    assert served == [(NONCE, mode, sha, 0, 7)]


def test_the_real_entry_writes_its_hello_on_stdout_and_ends_at_end_of_input(
    pyz: tuple[Path, str], tmp_path: Path
) -> None:
    """A real process: stdout carries the hello (fd 1 is moved to stderr), stdin's end ends it."""
    path, sha = pyz
    home = tmp_path / "home"
    (home / ".solus" / "stream").mkdir(parents=True, mode=0o700)
    # `python -c` puts "-c" in argv[0]: the file goes first, as the zipapp's own argv[0]
    code = (  # the encoder trial is stubbed: no real encoder runs in a default test
        "import sys; from livebench.stream.robot import encoders, entry; "
        "encoders.trial_encoder = lambda c, d: True; "
        "sys.exit(entry.stream_main(sys.argv[1:]))"
    )
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    proc = subprocess.Popen(
        [sys.executable, "-c", code, str(path), NONCE, "link"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )  # fmt: skip
    try:
        assert proc.stdout is not None and proc.stdin is not None
        first = _ent_read_line(proc.stdout.fileno(), 10.0)
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
    assert first.startswith(f"SOLUS-STREAM/1 {NONCE} ".encode())
    assert f'"sha":"{sha}"'.encode() in first


def _ent_read_line(fd: int, seconds: float) -> bytes:
    buf = b""
    end = time.monotonic() + seconds
    while b"\n" not in buf:
        left = end - time.monotonic()
        assert left > 0, "no hello line"
        if select.select([fd], [], [], left)[0]:
            chunk = os.read(fd, 65536)
            assert chunk, "stdout closed before the hello"
            buf += chunk
    return buf.split(b"\n", 1)[0]
