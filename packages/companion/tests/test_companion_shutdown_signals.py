"""SOLUSDEV-326: the companion's SIGINT/SIGTERM shutdown hook.

Windows' asyncio loop has no add_signal_handler (NotImplementedError), which
crashed the companion at startup there; it falls back to signal.signal,
handing the cancel back to the loop thread-safely.
"""

import asyncio
import signal
from collections.abc import Callable
from typing import Any

import pytest
from solus_companion.__main__ import install_shutdown_handlers


class _UnixLoop:
    def __init__(self) -> None:
        self.added: list[tuple[int, Callable[[], object]]] = []

    def add_signal_handler(self, sig: int, callback: Callable[[], object]) -> None:
        self.added.append((sig, callback))


class _WindowsLoop:
    def __init__(self) -> None:
        self.soon: list[Callable[[], object]] = []

    def add_signal_handler(self, sig: int, callback: Callable[[], object]) -> None:
        raise NotImplementedError

    def call_soon_threadsafe(self, callback: Callable[[], object]) -> None:
        self.soon.append(callback)


def test_uses_the_loop_signal_handlers_where_supported() -> None:
    loop = _UnixLoop()
    cancel = lambda: None  # noqa: E731
    install_shutdown_handlers(loop, cancel)  # type: ignore[arg-type]
    assert loop.added == [(signal.SIGINT, cancel), (signal.SIGTERM, cancel)]


def test_falls_back_to_signal_signal_when_the_loop_has_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed: dict[int, Any] = {}
    monkeypatch.setattr(signal, "signal", lambda sig, handler: installed.setdefault(sig, handler))
    loop = _WindowsLoop()
    cancelled: list[bool] = []
    install_shutdown_handlers(loop, lambda: cancelled.append(True))  # type: ignore[arg-type]
    assert set(installed) == {signal.SIGINT, signal.SIGTERM}
    installed[signal.SIGINT](signal.SIGINT, None)
    assert cancelled == []  # never cancels from the signal frame itself
    loop.soon[0]()
    assert cancelled == [True]


def test_starts_on_the_real_running_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    # Recorded, not installed: pytest's own SIGINT handler must survive the test.
    monkeypatch.setattr(signal, "signal", lambda sig, handler: None)

    async def run() -> None:
        install_shutdown_handlers(asyncio.get_running_loop(), lambda: None)

    asyncio.run(run())  # raised NotImplementedError on Windows before the fix
