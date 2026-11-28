"""SOLUSDEV-330 P6-29: the API process (and the ARQ worker) non-dumpable at startup.

A real non-dumpable flag is only ever applied in a helper process this file starts and ends: the
pytest process stays inspectable (a fake libc stands in for the in-process cases).
"""

import ctypes
import errno
import json
import logging
import os
import select
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from solus_api.core import process_guard
from solus_api.core.config import Settings
from solus_api.core.logging import _ConsoleFormatter

_TPG_PR_GET_DUMPABLE = 3
_TPG_WAIT_SECONDS = 20.0
_TPG_WORKER_WAIT_SECONDS = 5.0
_TPG_ENV_NAME = "SOLUS_API_PROCESS_INSPECTABLE"

_TPG_HELPER = """
import asyncio, ctypes, json, os, signal, sys
from solus_api.core.process_guard import guard_process

_GET = 3
_CHILD = (
    "import ctypes, sys;"
    "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), flush=True); sys.stdin.read()"
)


def dumpable() -> int:
    return int(ctypes.CDLL(None, use_errno=True).prctl(_GET, 0, 0, 0, 0))


async def main() -> None:
    result = guard_process(inspectable=sys.argv[1] == "1")
    report = {"returned": result, "dumpable": dumpable()}
    child = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-c", _CHILD,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert child.stdout is not None
    report["child_dumpable"] = int((await asyncio.wait_for(child.stdout.readline(), 10)).decode())
    with open(f"/proc/{child.pid}/stat", "rb") as handle:
        session = handle.read().rsplit(b")", 1)[1].split()[3]
    report["child_session_is_own"] = session == str(child.pid).encode()
    pidfd = os.pidfd_open(child.pid)
    try:
        signal.pidfd_send_signal(pidfd, signal.SIGTERM)
    finally:
        os.close(pidfd)
    await asyncio.wait_for(child.wait(), 10)
    print(json.dumps({**report, "pid": os.getpid()}), flush=True)
    sys.stdin.read()


asyncio.run(main())
"""

# Obviously fake values for the one required setting and the two addresses nothing listens on.
_TPG_FAKE_WORKER_ENV = {
    "SOLUS_SUPABASE_JWT_SECRET": "dummy",
    "SOLUS_DATABASE_URL": "postgresql+asyncpg://dummy:dummy@127.0.0.1:1/dummy",
    "SOLUS_REDIS_URL": "redis://127.0.0.1:1/0",
}
_TPG_WORKER_PROBE = (
    "import ctypes, solus_api.worker_main;"
    "print(ctypes.CDLL(None, use_errno=True).prctl(3, 0, 0, 0, 0))"
)


def _tpg_dumpable() -> int:
    return int(ctypes.CDLL(None, use_errno=True).prctl(_TPG_PR_GET_DUMPABLE, 0, 0, 0, 0))


@pytest.fixture(autouse=True)
def _tpg_pytest_stays_dumpable() -> Iterator[None]:
    yield
    assert _tpg_dumpable() == 1


def _tpg_linux_user_only() -> None:
    if sys.platform != "linux":
        pytest.skip("the dumpable flag is a Linux feature")
    if os.geteuid() == 0:
        pytest.skip("root reads every /proc entry")


def _tpg_run_helper(inspectable: str) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", _TPG_HELPER, inspectable],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
    )
    assert proc.stdout is not None
    try:
        ready, _, _ = select.select([proc.stdout], [], [], _TPG_WAIT_SECONDS)
        assert ready, "the helper did not report in time"
        return proc, json.loads(proc.stdout.readline())
    except BaseException:
        proc.kill()
        proc.wait(timeout=_TPG_WAIT_SECONDS)
        raise


def _tpg_end_helper(proc: subprocess.Popen[str]) -> None:
    assert proc.stdin is not None
    try:
        proc.stdin.close()
        proc.wait(timeout=_TPG_WAIT_SECONDS)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=_TPG_WAIT_SECONDS)
        if proc.stdout is not None:
            proc.stdout.close()


def _tpg_open_errno(path: str) -> int:
    try:
        os.close(os.open(path, os.O_RDONLY))
    except OSError as err:
        return int(err.errno or 0)
    return 0


def _tpg_list_errno(path: str) -> int:
    try:
        os.listdir(path)
    except OSError as err:
        return int(err.errno or 0)
    return 0


def test_guarded_helper_is_closed_to_its_sibling_and_its_child_stays_dumpable() -> None:
    _tpg_linux_user_only()
    proc, report = _tpg_run_helper("0")
    try:
        assert report["returned"] is True
        assert report["dumpable"] == 0
        assert report["child_dumpable"] == 1
        assert report["child_session_is_own"] is True
        assert _tpg_open_errno(f"/proc/{report['pid']}/environ") == errno.EACCES
        assert _tpg_list_errno(f"/proc/{report['pid']}/fd") == errno.EACCES
    finally:
        _tpg_end_helper(proc)


def test_inspectable_helper_stays_open_to_its_sibling() -> None:
    _tpg_linux_user_only()
    proc, report = _tpg_run_helper("1")
    try:
        assert report["returned"] is False
        assert report["dumpable"] == 1
        assert _tpg_open_errno(f"/proc/{report['pid']}/environ") == 0
        assert _tpg_list_errno(f"/proc/{report['pid']}/fd") == 0
    finally:
        _tpg_end_helper(proc)


class _TpgFakeLibc:
    """Stands in for libc: records each prctl call and answers with a fixed result."""

    def __init__(self, result: int, err: int = 0) -> None:
        self.calls: list[tuple[int, ...]] = []
        self._result = result
        self._err = err

    def prctl(self, *args: int) -> int:
        self.calls.append(args)
        ctypes.set_errno(self._err)
        return self._result


def _tpg_use_fake_libc(monkeypatch: pytest.MonkeyPatch, fake: _TpgFakeLibc) -> None:
    monkeypatch.setattr(process_guard, "_pg_libc", lambda: fake)


def _tpg_guard_records(
    caplog: pytest.LogCaptureFixture, *, inspectable: bool
) -> tuple[bool, list[logging.LogRecord]]:
    with caplog.at_level(logging.DEBUG, logger=process_guard.logger.name):
        result = process_guard.guard_process(inspectable=inspectable)
    return result, [r for r in caplog.records if r.name == process_guard.logger.name]


def test_guard_sets_the_flag_off_and_logs_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _tpg_linux_user_only()
    fake = _TpgFakeLibc(0)
    _tpg_use_fake_libc(monkeypatch, fake)
    result, records = _tpg_guard_records(caplog, inspectable=False)
    assert result is True
    assert fake.calls == [(4, 0, 0, 0, 0)]
    assert [r.getMessage() for r in records] == ["api process not dumpable"]


def test_a_failing_prctl_warns_once_with_the_errno_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _tpg_linux_user_only()
    _tpg_use_fake_libc(monkeypatch, _TpgFakeLibc(-1, errno.EPERM))
    result, records = _tpg_guard_records(caplog, inspectable=False)
    assert result is False
    # L1b: the app's one console sink prints the errno (it drops `extra` fields)
    assert f"errno={errno.EPERM}" in _ConsoleFormatter().format(records[0])
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, f"api process dumpable: errno={errno.EPERM}")
    ]


def test_inspectable_makes_no_call_and_warns_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake = _TpgFakeLibc(0)
    _tpg_use_fake_libc(monkeypatch, fake)
    result, records = _tpg_guard_records(caplog, inspectable=True)
    assert result is False
    assert fake.calls == []
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, "api process inspectable")
    ]


def test_off_linux_makes_no_call_and_says_so_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake = _TpgFakeLibc(0)
    _tpg_use_fake_libc(monkeypatch, fake)
    monkeypatch.setattr(sys, "platform", "darwin")
    result, records = _tpg_guard_records(caplog, inspectable=False)
    assert result is False
    assert fake.calls == []
    assert [r.getMessage() for r in records] == ["api process not guarded: platform=darwin"]


def test_an_unloadable_libc_warns_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _tpg_linux_user_only()

    def broken() -> object:
        raise OSError("no libc")

    monkeypatch.setattr(process_guard, "_pg_libc", broken)
    result, records = _tpg_guard_records(caplog, inspectable=False)
    assert result is False
    assert [r.getMessage() for r in records] == ["api process dumpable: errno=-1"]


def test_no_guard_line_passes_extra_fields(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """L1b: every context the guard logs is in its message (the console sink drops `extra`)."""
    _tpg_use_fake_libc(monkeypatch, _TpgFakeLibc(-1, errno.EPERM))
    plain = {*vars(logging.makeLogRecord({})), "message", "asctime"}
    for platform in ("linux", "darwin"):
        monkeypatch.setattr(sys, "platform", platform)
        _, records = _tpg_guard_records(caplog, inspectable=False)
        assert records and all(set(vars(r)) <= plain for r in records)


def _tpg_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, supabase_jwt_secret="dummy", database_url="sqlite+aiosqlite://"
    )


def test_setting_defaults_to_protected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_TPG_ENV_NAME, raising=False)
    assert _tpg_settings().api_process_inspectable is False


def test_setting_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(_TPG_ENV_NAME, "1")
    assert _tpg_settings().api_process_inspectable is True


def test_the_test_session_keeps_pytest_inspectable() -> None:
    assert os.environ[_TPG_ENV_NAME] == "1"
    assert _tpg_settings().api_process_inspectable is True
    assert _tpg_dumpable() == 1


def _tpg_worker_probe(extra: dict[str, str]) -> str:
    done = subprocess.run(
        [sys.executable, "-I", "-c", _TPG_WORKER_PROBE],
        env={"PATH": os.environ.get("PATH", ""), **_TPG_FAKE_WORKER_ENV, **extra},
        capture_output=True,
        text=True,
        timeout=_TPG_WORKER_WAIT_SECONDS,
        check=False,
        cwd=Path(__file__).parent,
    )
    assert done.returncode == 0, done.stderr[-500:]
    return done.stdout.strip().splitlines()[-1]


def test_worker_entry_module_guards_its_process_at_import() -> None:
    _tpg_linux_user_only()
    assert _tpg_worker_probe({}) == "0"


def test_worker_entry_module_stays_inspectable_when_asked() -> None:
    _tpg_linux_user_only()
    assert _tpg_worker_probe({_TPG_ENV_NAME: "1"}) == "1"


# C2 (findings 8, 12): arq imports the settings module before it configures any logging, so the
# guard's lines went to Python's last-resort handler (INFO dropped, WARNING a bare message).
# `refused` stands for a kernel that refuses the prctl (EPERM), in the probe process only.
_TPG_WORKER_LOG_PROBE = """
import ctypes, sys
from solus_api.core import process_guard as pg
class Refusing:
    def prctl(self, *_args):
        ctypes.set_errno(1)
        return -1
if sys.argv[1] == "refused":
    pg._pg_libc = Refusing
import solus_api.worker_main
"""


def _tpg_worker_log_lines(how: str) -> list[dict[str, Any]]:
    done = subprocess.run(
        [sys.executable, "-I", "-c", _TPG_WORKER_LOG_PROBE, how],
        env={"PATH": os.environ.get("PATH", ""), **_TPG_FAKE_WORKER_ENV},
        capture_output=True,
        text=True,
        timeout=_TPG_WORKER_WAIT_SECONDS,
        check=False,
        cwd=Path(__file__).parent,
    )
    assert done.returncode == 0, done.stderr[-500:]
    lines = [line for line in done.stderr.splitlines() if "api process" in line]
    return [json.loads(line) for line in lines]


@pytest.mark.parametrize(
    ("how", "level", "message"),
    [
        ("guarded", "INFO", "api process not dumpable"),
        ("refused", "WARNING", "api process dumpable: errno=1"),
    ],
)
def test_the_worker_s_guard_line_reaches_its_log_with_its_fields(
    how: str, level: str, message: str
) -> None:
    _tpg_linux_user_only()
    line = {"level": level, "logger": "solus.core.process_guard", "message": message}
    assert _tpg_worker_log_lines(how) == [line]
