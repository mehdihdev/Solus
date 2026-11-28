"""P10-07: launching, installing and probing the streamer over onboarding's SSH runner (1.5).

Every ssh here is a fake runner and every process a fake whose stdout and stderr are real pipes:
nothing connects anywhere. The launch is `/bin/sh -s` with ONE constant line built from a
validated digest and nonce, and nothing more is written until the hello was read; ssh's stderr is
drained (64 KiB kept) and never logged. The facade `livebench.stream` imports its modules only
when a name is used.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any

import pytest
from livebench.deploy.host_keys import HostError
from livebench.deploy.ssh import HostTarget
from livebench.remote.errors import RemoteHostError
from livebench.stream import build, spawn

BRAIN = "6f1c2a8e-3d4b-4c5a-9e7f-112233445566"
TARGET = {"brain_id": BRAIN, "host": "robot.local", "user": "ada", "port": 22}
PIN = "SHA256:pinnedfingerprint"
SHA = "a" * 64
NONCE = "0123456789abcdef0123456789abcdef"
MARKER = "SECRET-MARKER-FROM-SSH"
FACTS = {
    "v": 1,
    "py": [3, 12, 3],
    "cipher": "chacha20poly1305",
    "distros": ["jazzy"],
    "encoders": {"h264": "x264", "vp8": True, "jpeg": True},
    "cams": ["/dev/video0"],
    "can": ["can0"],
    "disk_free": 123456789,
}


class _SpStdin:
    """Records each write with the time it was made."""

    def __init__(self) -> None:
        self.writes: list[tuple[float, bytes]] = []
        self.closed = threading.Event()

    def write(self, data: bytes) -> int:
        self.writes.append((time.monotonic(), bytes(data)))
        return len(data)

    def flush(self) -> None: ...

    def close(self) -> None:
        self.closed.set()


class _SpProc:
    """An ssh process: real pipes for stdout and stderr, an exit once its stdin is closed (the
    streamer's end of input) or at once when `code` is given (ssh or python ended early)."""

    def __init__(self, code: int | None = None) -> None:
        out_r, self.out_w = os.pipe()
        err_r, self.err_w = os.pipe()
        self.stdout = os.fdopen(out_r, "rb", buffering=0)
        self.stderr = os.fdopen(err_r, "rb", buffering=0)
        self.stdin = _SpStdin()
        self.pid = -1  # never signalled: the fake ends before anyone would kill it
        self.code = code

    def say(self, data: bytes) -> None:
        os.write(self.out_w, data)

    def say_quietly(self, data: bytes) -> None:
        """From a writer thread: a reader that stopped early breaks the pipe, which is fine."""
        with contextlib.suppress(OSError):
            os.write(self.out_w, data)

    def end_output(self, err: bytes = b"") -> None:
        if err:
            os.write(self.err_w, err)
        for fd in (self.out_w, self.err_w):
            os.close(fd)

    def poll(self) -> int | None:
        if self.code is not None:
            return self.code
        return 0 if self.stdin.closed.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if self.code is not None:
            return self.code
        if not self.stdin.closed.wait(timeout):
            raise subprocess.TimeoutExpired("ssh", timeout or 0)
        return 0

    def close_all(self) -> None:
        for stream in (self.stdout, self.stderr):
            stream.close()


class _SpRunner:
    def __init__(self, proc: _SpProc | None = None, result: tuple[int, bytes] = (0, b"")) -> None:
        self.proc, self.result = proc, result
        self.spawned: list[tuple[HostTarget, list[str], str]] = []
        self.ran: list[tuple[HostTarget, list[str], str, bytes | None, float]] = []
        self.error: HostError | None = None

    def spawn(
        self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str
    ) -> _SpProc:
        self.spawned.append((target, list(remote_words), expected_fingerprint))
        assert self.proc is not None
        return self.proc

    def run(
        self,
        target: HostTarget,
        remote_words: Sequence[str],
        *,
        expected_fingerprint: str,
        stdin: bytes | None = None,
        timeout: float = 60.0,
    ) -> tuple[int, bytes]:
        self.ran.append((target, list(remote_words), expected_fingerprint, stdin, timeout))
        if self.error is not None:
            raise self.error
        return self.result


def _sp_hello(nonce: str, sha: str = SHA, mode: str = "link") -> bytes:
    body = {"v": 1, "sha": sha, "mode": mode, "py": [3, 12, 3], "time_ns": 1, "mono_ns": 2}
    return f"SOLUS-STREAM/1 {nonce} {json.dumps(body)}\n".encode()


@pytest.fixture
def proc() -> Any:
    made = _SpProc()
    yield made
    made.close_all()


def _sp_start(proc: _SpProc, mode: str = "link") -> tuple[spawn.StreamerProcess, _SpRunner]:
    runner = _SpRunner(proc)
    started = spawn.spawn_streamer(TARGET, PIN, SHA, mode, runner=runner)
    return started, runner


# --- the launch line ----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["link", "pull"])
def test_the_launch_line_is_the_one_constant_template(mode: str) -> None:
    line = spawn.launch_line(SHA, NONCE, mode)
    assert line == (
        f'exec /usr/bin/python3 -I -S -B "$HOME/.solus/stream/{SHA}.pyz" {NONCE} {mode}\n'
    ).encode("ascii")


@pytest.mark.parametrize(
    ("sha", "nonce", "mode"),
    [
        ("../" + "a" * 61, NONCE, "link"),
        ("A" * 64, NONCE, "link"),
        ("a" * 63, NONCE, "link"),
        ("a" * 65, NONCE, "link"),
        ("a" * 63 + "\n", NONCE, "link"),
        (SHA, NONCE.upper(), "link"),
        (SHA, NONCE[:-1], "link"),
        (SHA, NONCE[:-1] + ";", "link"),
        (SHA, NONCE, "shell"),
        (SHA, NONCE, "link\nrm"),
    ],
    ids=[f"refused{i}" for i in range(10)],
)
def test_the_launch_line_refuses_anything_off_its_grammar(sha: str, nonce: str, mode: str) -> None:
    with pytest.raises(ValueError):
        spawn.launch_line(sha, nonce, mode)


# --- the spawn and the hand-off -----------------------------------------------------------------


def test_the_launch_is_sh_dash_s_with_the_pinned_fingerprint_and_one_line(proc: _SpProc) -> None:
    started, runner = _sp_start(proc)
    ((target, words, pin),) = runner.spawned
    assert words == ["/bin/sh", "-s"] and pin == PIN
    assert target == HostTarget(brain_id=BRAIN, host="robot.local", user="ada", port=22)
    assert [data for _, data in proc.stdin.writes] == [
        spawn.launch_line(SHA, started.nonce, "link")
    ]
    assert len(started.nonce) == 32 and started.sha == SHA


def test_nothing_is_written_after_the_launch_line_until_the_hello_was_read(proc: _SpProc) -> None:
    started, _ = _sp_start(proc)
    with pytest.raises(spawn.StreamerStartError) as early:
        started.bye()
    assert early.value.outcome == "protocol"
    assert len(proc.stdin.writes) == 1  # the launch line only
    got: list[dict[str, Any]] = []
    reader = threading.Thread(target=lambda: got.append(started.read_hello(timeout=10.0)))
    reader.start()
    proc.say(b"Welcome to the robot\n" * 100)
    hello_at = time.monotonic()
    proc.say(_sp_hello(started.nonce))
    reader.join(10.0)
    assert not reader.is_alive() and got[0]["sha"] == SHA
    started.bye()
    started.end(grace=5.0)
    launch, bye = proc.stdin.writes
    assert launch[0] < hello_at < bye[0]
    assert bye[1] == b'J\x00\x00\x00\x0c{"op":"bye"}'
    assert proc.stdin.closed.is_set()


def test_a_hello_after_more_than_64_kib_of_noise_is_refused(proc: _SpProc) -> None:
    started, _ = _sp_start(proc)
    noise = b"x" * 1023 + b"\n" + (b"y" * 1023 + b"\n") * 64  # past the pipe's own buffer
    writer = threading.Thread(target=proc.say_quietly, args=(noise + _sp_hello(started.nonce),))
    writer.start()
    with pytest.raises(spawn.StreamerStartError) as refused:
        started.read_hello(timeout=10.0)
    proc.stdout.close()  # what the caller's end does: the writer's pipe breaks, it returns
    writer.join(10.0)
    assert refused.value.outcome == "protocol"
    assert len(proc.stdin.writes) == 1


@pytest.mark.parametrize(
    ("line", "outcome"),
    [
        (b"SOLUS-STREAM/1 " + b"f" * 32 + b' {"v":1}\n', "protocol"),
        (b"SOLUS-STREAM/1 NONCE {not json\n", "protocol"),
        (b"SOLUS-STREAM/1 NONCE []\n", "protocol"),
    ],
    ids=["other_nonce", "bad_json", "not_an_object"],
)
def test_a_hello_that_is_not_ours_is_refused(proc: _SpProc, line: bytes, outcome: str) -> None:
    started, _ = _sp_start(proc)
    proc.say(line.replace(b"NONCE", started.nonce.encode()))
    with pytest.raises(spawn.StreamerStartError) as refused:
        started.read_hello(timeout=10.0)
    assert refused.value.outcome == outcome


def test_a_hello_of_another_digest_is_a_mismatch(proc: _SpProc) -> None:
    started, _ = _sp_start(proc)
    proc.say(_sp_hello(started.nonce, sha="b" * 64))
    with pytest.raises(spawn.StreamerStartError) as refused:
        started.read_hello(timeout=10.0)
    assert refused.value.outcome == "streamer_mismatch"


def test_a_hello_of_another_mode_is_refused(proc: _SpProc) -> None:
    started, _ = _sp_start(proc, mode="pull")
    proc.say(_sp_hello(started.nonce, mode="link"))
    with pytest.raises(spawn.StreamerStartError) as refused:
        started.read_hello(timeout=10.0)
    assert refused.value.outcome == "protocol"


def test_no_hello_in_time_is_a_timeout(proc: _SpProc) -> None:
    started, _ = _sp_start(proc)
    with pytest.raises(spawn.StreamerStartError) as refused:
        started.read_hello(timeout=0.2)
    assert refused.value.outcome == "timeout"


def test_a_missing_streamer_file_answers_streamer_missing() -> None:
    proc = _SpProc(code=2)
    try:
        started, _ = _sp_start(proc)
        message = b"/usr/bin/python3: can't open file '/home/ada/.solus/stream/x.pyz': [Errno 2]\n"
        proc.end_output(err=message)
        with pytest.raises(spawn.StreamerStartError) as refused:
            started.read_hello(timeout=10.0)
        assert refused.value.outcome == "streamer_missing"
        assert "home" not in str(refused.value)
    finally:
        proc.close_all()


@pytest.mark.parametrize(
    ("code", "outcome"),
    [(3, "streamer_mismatch"), (5, "refused"), (4, "protocol"), (0, "protocol")],
)
def test_the_streamers_own_exits_before_its_hello(code: int, outcome: str) -> None:
    proc = _SpProc(code=code)
    try:
        started, _ = _sp_start(proc)
        proc.end_output()
        with pytest.raises(spawn.StreamerStartError) as refused:
            started.read_hello(timeout=10.0)
        assert refused.value.outcome == outcome
    finally:
        proc.close_all()


def test_an_ssh_failure_answers_onboardings_outcome() -> None:
    proc = _SpProc(code=255)
    try:
        started, _ = _sp_start(proc)
        proc.end_output(err=b"Host key verification failed.\n")
        with pytest.raises(RemoteHostError) as refused:
            started.read_hello(timeout=10.0)
        assert refused.value.outcome == "host_key_changed"
    finally:
        proc.close_all()


def test_sshs_stderr_is_drained_bounded_and_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    proc = _SpProc(code=2)
    try:
        started, _ = _sp_start(proc)
        noise = (MARKER + "\n").encode() * 8000  # far past 64 KiB, so a stuck pipe would block
        writer = threading.Thread(target=proc.end_output, args=(noise + b"can't open file\n",))
        writer.start()
        with pytest.raises(spawn.StreamerStartError) as refused:
            started.read_hello(timeout=10.0)
        writer.join(10.0)
        assert not writer.is_alive()  # every byte was read
        assert refused.value.outcome == "protocol"  # the words past 64 KiB were not kept
        assert MARKER not in caplog.text and "robot.local" not in caplog.text
    finally:
        proc.close_all()


def test_a_malformed_target_is_refused_before_any_ssh() -> None:
    runner = _SpRunner(_SpProc())
    with pytest.raises(RemoteHostError) as refused:
        spawn.spawn_streamer({**TARGET, "user": "a b"}, PIN, SHA, "link", runner=runner)
    assert refused.value.outcome == "refused" and runner.spawned == []
    with pytest.raises(ValueError):
        spawn.spawn_streamer(TARGET, PIN, SHA.upper(), "link", runner=runner)
    assert runner.spawned == []


def test_a_spawn_ssh_refusal_answers_onboardings_outcome() -> None:
    class _Refusing(_SpRunner):
        def spawn(
            self, target: HostTarget, remote_words: Sequence[str], *, expected_fingerprint: str
        ) -> _SpProc:
            raise HostError("not_pinned")

    with pytest.raises(RemoteHostError) as refused:
        spawn.spawn_streamer(TARGET, PIN, SHA, "link", runner=_Refusing())
    assert refused.value.outcome == "refused"


# --- the installer and the probe --------------------------------------------------------------


def test_the_install_sends_the_installer_on_python_stdin() -> None:
    runner = _SpRunner()
    built = build.build_streamer()
    assert spawn.install_streamer(TARGET, PIN, runner=runner) == {
        "sha256": built.sha256,
        "bytes": len(built.pyz),
    }
    ((target, words, pin, stdin, _),) = runner.ran
    assert words == ["/usr/bin/python3", "-I", "-S", "-"] and pin == PIN
    assert stdin == built.installer_stdin and target.user == "ada"


@pytest.mark.parametrize(
    ("code", "outcome"),
    [(10, "refused"), (11, "streamer_mismatch"), (12, "install_failed"), (1, "install_failed")],
)
def test_an_installer_refusal_is_one_word(code: int, outcome: str) -> None:
    with pytest.raises(spawn.StreamerStartError) as refused:
        spawn.install_streamer(TARGET, PIN, runner=_SpRunner(result=(code, b"")))
    assert refused.value.outcome == outcome


def test_an_ssh_failure_of_the_install_answers_onboardings_outcome() -> None:
    runner = _SpRunner()
    runner.error = HostError("auth_refused")
    with pytest.raises(RemoteHostError) as refused:
        spawn.install_streamer(TARGET, PIN, runner=runner)
    assert refused.value.outcome == "auth_refused"


def test_the_probe_sends_the_probe_script_and_answers_its_facts() -> None:
    line = json.dumps(FACTS).encode() + b"\n"
    runner = _SpRunner(result=(0, line))
    assert spawn.probe_streamer(TARGET, PIN, runner=runner) == FACTS
    ((_, words, pin, stdin, timeout),) = runner.ran
    assert words == ["/usr/bin/python3", "-I", "-S", "-"] and pin == PIN
    assert stdin == build.probe_stdin() and timeout <= 30.0


def test_an_older_python_answers_python_old() -> None:
    runner = _SpRunner(result=(6, b"python_old\n"))
    with pytest.raises(spawn.StreamerStartError) as refused:
        spawn.probe_streamer(TARGET, PIN, runner=runner)
    assert refused.value.outcome == "python_old"


@pytest.mark.parametrize(
    "facts",
    [
        {**FACTS, "extra": 1},
        {**FACTS, "cams": ["/dev/sda"]},
        {**FACTS, "can": ["eth0"]},
        {**FACTS, "cipher": "rot13"},
        {**FACTS, "distros": ["noetic"]},
        {**FACTS, "encoders": {"h264": "nvenc", "vp8": True, "jpeg": True}},
        {**FACTS, "disk_free": -1},
        {**FACTS, "py": [3, 12]},
        {**FACTS, "cams": [f"/dev/video{i}" for i in range(17)]},
    ],
    ids=[f"bad{i}" for i in range(9)],
)
def test_probe_facts_off_their_shape_are_a_protocol_error(facts: dict[str, Any]) -> None:
    runner = _SpRunner(result=(0, json.dumps(facts).encode() + b"\n"))
    with pytest.raises(spawn.StreamerStartError) as refused:
        spawn.probe_streamer(TARGET, PIN, runner=runner)
    assert refused.value.outcome == "protocol"


def test_probe_output_that_is_not_json_is_a_protocol_error() -> None:
    for result in ((0, b"{not json"), (1, b""), (0, b"x" * 70_000)):
        with pytest.raises(spawn.StreamerStartError) as refused:
            spawn.probe_streamer(TARGET, PIN, runner=_SpRunner(result=result))
        assert refused.value.outcome == "protocol"


# --- the facade and its accessor ---------------------------------------------------------------


def test_the_accessor_returns_the_facade_and_nothing_is_imported_before_use() -> None:
    script = (
        "import sys\n"
        "import livebench.local as local\n"
        "assert 'livebench.stream' not in sys.modules\n"
        "streams = local.robot_streams()\n"
        "assert streams.__name__ == 'livebench.stream'\n"
        "heavy = ('livebench.stream.spawn', 'livebench.stream.remote_bus', "
        "'livebench.stream.build')\n"
        "assert not any(name in sys.modules for name in heavy)\n"
        "assert callable(streams.spawn_streamer)\n"
        "assert 'livebench.stream.spawn' in sys.modules\n"
        "print(','.join(sorted(streams.__all__)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.decode().strip().split(",") == sorted(
        [
            "FrameFeed",
            "RemoteBusRefusedError",
            "SERVO_BUS_REFUSAL",
            "StreamerStartError",
            "build_streamer",
            "gated",
            "install_streamer",
            "listen_restarts_remote",
            "open_link_can",
            "open_relayed",
            "probe_streamer",
            "spawn_streamer",
        ]
    )
