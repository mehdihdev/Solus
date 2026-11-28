"""P10-07: the streamer's reproducible build (spec 1.5, 1.18, 1.20).

The zipapp is a pure function of the streamer's sources: the two-line `__main__.py`, every
`livebench/stream/robot/*.py` the streamer runs (`install.py` and `probe.py` are stdin scripts,
never packed) and the definitions module `stream_encoders.py`, each stored with fixed metadata.
The relay agent's build is not touched by it.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import zipfile
from io import BytesIO
from pathlib import Path

from livebench.remote.build import build_agent
from livebench.stream import build

import livebench

ROBOT_DIR = Path(livebench.__file__).resolve().parent / "stream" / "robot"
DEFINITIONS = Path(livebench.__file__).resolve().parent / "definitions" / "stream_encoders.py"
RELAY_DIR = Path(livebench.__file__).resolve().parent / "remote" / "relay"
STDIN_SCRIPTS = {"install.py", "probe.py"}
NONCE = "0123456789abcdef0123456789abcdef"


def _bt_members(pyz: bytes) -> dict[str, zipfile.ZipInfo]:
    with zipfile.ZipFile(BytesIO(pyz)) as zf:
        return {info.filename: info for info in zf.infolist()}


def _bt_read(pyz: bytes, name: str) -> bytes:
    with zipfile.ZipFile(BytesIO(pyz)) as zf:
        return zf.read(name)


def test_two_builds_are_byte_identical_and_named_by_their_digest() -> None:
    first, second = build.build_streamer(), build.build_streamer()
    assert first.pyz == second.pyz
    assert first.sha256 == second.sha256 == hashlib.sha256(first.pyz).hexdigest()


def test_the_build_packs_the_streamer_modules_the_definitions_and_main_only() -> None:
    names = set(_bt_members(build.build_streamer().pyz))
    robot = {p.name for p in ROBOT_DIR.glob("*.py")} - STDIN_SCRIPTS
    expected = {"__main__.py", "solus_stream/stream_encoders.py"}
    expected |= {f"solus_stream/{name}" for name in robot}
    assert names == expected
    assert {"solus_stream/recorder.py", "solus_stream/recordings.py"} <= names
    assert not {"solus_stream/install.py", "solus_stream/probe.py"} & names


def test_each_member_is_its_source_byte_for_byte() -> None:
    pyz = build.build_streamer().pyz
    for name in _bt_members(pyz):
        if name == "__main__.py":
            continue
        short = name.removeprefix("solus_stream/")
        source = DEFINITIONS if short == "stream_encoders.py" else ROBOT_DIR / short
        assert _bt_read(pyz, name) == source.read_bytes(), name


def test_main_is_two_lines_that_start_the_entry() -> None:
    main = _bt_read(build.build_streamer().pyz, "__main__.py").decode("ascii")
    assert main.count("\n") == 2 and main.endswith("\n")
    assert "solus_stream.entry" in main and "stream_main(sys.argv)" in main


def test_every_member_has_fixed_metadata_and_is_stored() -> None:
    for info in _bt_members(build.build_streamer().pyz).values():
        assert info.date_time == (1980, 1, 1, 0, 0, 0)
        assert info.compress_type == zipfile.ZIP_STORED
        assert info.external_attr == 0o100644 << 16
        assert info.create_system == 3


def test_a_touched_source_does_not_change_the_bytes() -> None:
    first = build.build_streamer()
    source = ROBOT_DIR / "wire.py"
    old = os.stat(source)
    try:
        os.utime(source, (1_000_000_000, 1_000_000_000))
        second = build.build_streamer()
    finally:
        os.utime(source, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert second.pyz == first.pyz


def test_a_scratch_definitions_file_gives_another_digest(tmp_path: Path) -> None:
    copy = tmp_path / "stream_encoders.py"
    copy.write_bytes(DEFINITIONS.read_bytes().replace(b'("x264", "gst", "x264enc"),\n', b""))
    scratch = build.build_streamer(definitions=copy)
    assert _bt_read(scratch.pyz, "solus_stream/stream_encoders.py") == copy.read_bytes()
    assert scratch.sha256 != build.build_streamer().sha256


def test_the_installer_stdin_is_the_script_and_one_install_line() -> None:
    built = build.build_streamer()
    script = (ROBOT_DIR / "install.py").read_bytes().rstrip()
    assert built.installer_stdin.startswith(script)
    tail = built.installer_stdin[len(script) :].decode("ascii")
    last = tail.strip().splitlines()[-1]
    assert last.startswith("install_main(") and last.endswith(f", {built.sha256!r})")
    assert built.installer_stdin.endswith(b"\n")


def test_the_probe_stdin_is_the_script_the_definitions_and_one_probe_line() -> None:
    stdin = build.probe_stdin()
    assert stdin.startswith((ROBOT_DIR / "probe.py").read_bytes().rstrip())
    assert DEFINITIONS.read_bytes().rstrip() in stdin
    assert stdin.endswith(b"\nprobe_main()\n")


def test_the_relay_agent_build_is_untouched_by_the_streamer_build() -> None:
    relay_files = {p.name: p.read_bytes() for p in RELAY_DIR.glob("*.py")}
    before = build_agent()
    build.build_streamer()
    build.probe_stdin()
    after = build_agent()
    assert (before.pyz, before.sha256) == (after.pyz, after.sha256)
    assert {p.name: p.read_bytes() for p in RELAY_DIR.glob("*.py")} == relay_files
    assert "solus_stream/relay.py" not in _bt_members(build.build_streamer().pyz)


def test_the_packed_streamer_imports_from_the_zip_alone_and_checks_its_name(
    tmp_path: Path,
) -> None:
    wrong = tmp_path / "streamer.pyz"
    wrong.write_bytes(build.build_streamer().pyz)
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(wrong), NONCE, "pull"],
        capture_output=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=30,
    )
    assert done.returncode == 3, done.stderr[-2000:]  # the digest check: its name is not its sha


def test_the_packed_streamer_says_hello_in_pull_mode_and_ends_at_end_of_input(
    tmp_path: Path,
) -> None:
    built = build.build_streamer()
    named = tmp_path / f"{built.sha256}.pyz"
    named.write_bytes(built.pyz)
    done = subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(named), NONCE, "pull"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        check=False,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.startswith(f"SOLUS-STREAM/1 {NONCE} ".encode())
    assert f'"sha":"{built.sha256}"'.encode() in done.stdout.split(b"\n", 1)[0]
