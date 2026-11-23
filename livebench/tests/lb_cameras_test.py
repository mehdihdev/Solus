"""P7-T16: cameras on this computer, read from a fake sysfs tree; no device node is ever opened."""

from __future__ import annotations

import builtins
import io
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from livebench.hardware.cameras import CameraDevice, enumerate_cameras

from livebench import local

SYS = Path(__file__).parent / "fixtures" / "video4linux" / "sys"


def _by_name(cameras: list[CameraDevice]) -> dict[str, list[CameraDevice]]:
    out: dict[str, list[CameraDevice]] = {}
    for cam in cameras:
        out.setdefault(cam.name, []).append(cam)
    return out


def test_serial_camera_groups_its_nodes_into_one() -> None:
    cams = _by_name(enumerate_cameras(SYS))["Desk Cam: Desk Cam"]
    assert len(cams) == 1
    assert cams[0].binding == "CAMSER01"
    assert cams[0].identity_basis == "serial"
    assert cams[0].nodes == ("video0", "video1")
    assert cams[0].usb_path == "3-1.2"


def test_camera_without_serial_reports_port_position() -> None:
    (cam,) = _by_name(enumerate_cameras(SYS))["Bench Cam"]
    assert (cam.binding, cam.identity_basis, cam.serial) == ("port-3-1.3", "port", None)


def test_identical_cameras_with_the_same_serial_are_told_apart_by_port() -> None:
    twins = _by_name(enumerate_cameras(SYS))["Twin"]
    assert sorted(c.binding for c in twins) == ["port-3-2.1", "port-3-2.2"]
    assert {c.identity_basis for c in twins} == {"port"}
    assert {c.serial for c in twins} == {"SAMESER"}


def test_non_usb_node_is_skipped() -> None:
    assert "Virtual Camera" not in _by_name(enumerate_cameras(SYS))


def test_hostile_name_is_one_short_clean_line() -> None:
    (cam,) = [c for c in enumerate_cameras(SYS) if c.serial == "HOSTILE1"]
    assert cam.name == "Evil[31m Cam"
    assert len(cam.name) <= 64
    assert all(ch.isprintable() for ch in cam.name)


def test_result_is_ordered_and_stable() -> None:
    assert [c.binding for c in enumerate_cameras(SYS)] == [
        "CAMSER01",
        "port-3-1.3",
        "port-3-2.1",
        "port-3-2.2",
        "HOSTILE1",
    ]


def test_no_video4linux_directory_is_no_cameras(tmp_path: Path) -> None:
    assert enumerate_cameras(tmp_path) == []


def test_untrusted_serial_never_mints_a_port_key_or_breaks_the_listing(tmp_path: Path) -> None:
    root = tmp_path / "sys"
    shutil.copytree(SYS, root, symlinks=True)
    usb = root / "devices/pci0000:00/usb3/3-1.3"
    (usb / "serial").write_text("port-3-9.9\n")
    cams = [c for c in enumerate_cameras(root) if c.usb_path == "3-1.3"]
    assert [(c.binding, c.identity_basis, c.serial) for c in cams] == [("port-3-1.3", "port", None)]


def test_nothing_under_dev_is_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    real_open, real_io, real_os = builtins.open, io.open, os.open
    seen: list[str] = []

    def guard(real: Any) -> Any:
        def wrapped(path: Any, *a: Any, **k: Any) -> Any:
            seen.append(str(path))
            if str(path).startswith("/dev/"):
                raise AssertionError(f"opened {path}")
            return real(path, *a, **k)

        return wrapped

    monkeypatch.setattr(builtins, "open", guard(real_open))
    monkeypatch.setattr(io, "open", guard(real_io))
    monkeypatch.setattr(os, "open", guard(real_os))
    assert len(enumerate_cameras(SYS)) == 5
    assert seen  # the guard was live: sysfs files were read through it


def test_local_facade_lists_cameras() -> None:
    assert local.list_cameras(SYS) == enumerate_cameras(SYS)
