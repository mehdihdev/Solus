"""SOLUSDEV-331 - macOS App Nap throttled the backgrounded FreeCAD's event loop (live: 1.5-4 s per
call in the background, 0 s in front), so SOL's builds timed out. While the listener runs the
add-on holds a user-initiated activity, the documented App Nap opt-out."""

import sys

import pytest

from ..solus.addon.SolusFreeCAD import awake


def test_off_macos_nothing_is_held() -> None:
    assert awake.hold_activity(platform="linux") is None
    assert awake.hold_activity(platform="win32") is None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_on_macos_an_activity_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(awake, "_held", [])

    first = awake.hold_activity(platform="darwin")

    assert first is not None
    assert awake.hold_activity(platform="darwin") == first  # held once per process


def test_a_failing_bridge_is_never_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise OSError("no objc runtime")

    monkeypatch.setattr(awake, "_held", [])
    monkeypatch.setattr(awake, "_begin_activity", broken)

    assert awake.hold_activity(platform="darwin") is None


def test_the_options_disable_app_nap_but_allow_idle_system_sleep() -> None:
    user_initiated = 0x00FFFFFF
    idle_system_sleep_disabled = 1 << 20

    assert awake.ACTIVITY_OPTIONS == user_initiated & ~idle_system_sleep_disabled
