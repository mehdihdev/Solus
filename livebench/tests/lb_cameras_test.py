"""P7-T16: cameras on this computer, read from a fake sysfs tree; no device node is ever opened.

The tree is built in a temp directory per test rather than committed: real sysfs paths hold ':'
(`pci0000:00`, `3-1.2:1.0`) and `class/video4linux/*` are symlinks, and a committed copy breaks
every Windows checkout. Camera listing is Linux-only, so these tests skip on Windows.
"""

from __future__ import annotations

import builtins
import io
import os
from pathlib import Path
from typing import Any

import pytest
from livebench.hardware.cameras import CameraDevice, enumerate_cameras

from livebench import local

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="fake sysfs needs ':' in paths and symlinks; Linux-only feature"
)

_USB3 = "devices/pci0000:00/usb3"
HOSTILE_NAME = "Evil\x1b[31m Cam\nsecond line " + "x" * 200 + "\n"

# USB devices: port -> (serial or None, {node: (index, name)}).
_USB_CAMERAS: dict[str, tuple[str | None, dict[str, tuple[int, str]]]] = {
    "3-1.2": (
        "CAMSER01",
        {"video0": (0, "Desk Cam: Desk Cam"), "video1": (1, "Desk Cam: Desk Cam (metadata)")},
    ),
    "3-1.3": (None, {"video2": (0, "Bench Cam")}),
    "3-2.1": ("SAMESER", {"video3": (0, "Twin")}),
    "3-2.2": ("SAMESER", {"video4": (0, "Twin")}),
    "3-1.5": ("HOSTILE1", {"video6": (0, HOSTILE_NAME)}),
}


def _node(root: Path, device_dir: str, node: str, index: int, name: str) -> None:
    """`devices/.../video4linux/<node>/{index,name}` plus its `class/video4linux/<node>` link."""
    node_dir = root / device_dir / "video4linux" / node
    node_dir.mkdir(parents=True)
    (node_dir / "index").write_text(f"{index}\n")
    (node_dir / "name").write_text(name if name.endswith("\n") else f"{name}\n")
    (root / "class/video4linux" / node).symlink_to(Path("../..", device_dir, "video4linux", node))


def build_sysfs(root: Path) -> Path:
    """A fake `/sys` with five USB cameras (one with two nodes) and one non-USB node."""
    (root / "class/video4linux").mkdir(parents=True)
    for port, (serial, nodes) in _USB_CAMERAS.items():
        usb = root / _USB3 / port
        usb.mkdir(parents=True)
        (usb / "idVendor").write_text("1234\n")
        (usb / "idProduct").write_text("abcd\n")
        if serial is not None:
            (usb / "serial").write_text(f"{serial}\n")
        for node, (index, name) in nodes.items():
            _node(root, f"{_USB3}/{port}/{port}:1.0", node, index, name)
    _node(root, "devices/platform/vivid.0", "video9", 0, "Virtual Camera")
    return root


@pytest.fixture
def sys_root(tmp_path: Path) -> Path:
    return build_sysfs(tmp_path / "sys")


def _by_name(cameras: list[CameraDevice]) -> dict[str, list[CameraDevice]]:
    out: dict[str, list[CameraDevice]] = {}
    for cam in cameras:
        out.setdefault(cam.name, []).append(cam)
    return out


def test_serial_camera_groups_its_nodes_into_one(sys_root: Path) -> None:
    cams = _by_name(enumerate_cameras(sys_root))["Desk Cam: Desk Cam"]
    assert len(cams) == 1
    assert cams[0].binding == "CAMSER01"
    assert cams[0].identity_basis == "serial"
    assert cams[0].nodes == ("video0", "video1")
    assert cams[0].usb_path == "3-1.2"


def test_camera_without_serial_reports_port_position(sys_root: Path) -> None:
    (cam,) = _by_name(enumerate_cameras(sys_root))["Bench Cam"]
    assert (cam.binding, cam.identity_basis, cam.serial) == ("port-3-1.3", "port", None)


def test_identical_cameras_with_the_same_serial_are_told_apart_by_port(sys_root: Path) -> None:
    twins = _by_name(enumerate_cameras(sys_root))["Twin"]
    assert sorted(c.binding for c in twins) == ["port-3-2.1", "port-3-2.2"]
    assert {c.identity_basis for c in twins} == {"port"}
    assert {c.serial for c in twins} == {"SAMESER"}


def test_non_usb_node_is_skipped(sys_root: Path) -> None:
    assert "Virtual Camera" not in _by_name(enumerate_cameras(sys_root))


def test_hostile_name_is_one_short_clean_line(sys_root: Path) -> None:
    (cam,) = [c for c in enumerate_cameras(sys_root) if c.serial == "HOSTILE1"]
    assert cam.name == "Evil[31m Cam"
    assert len(cam.name) <= 64
    assert all(ch.isprintable() for ch in cam.name)


def test_result_is_ordered_and_stable(sys_root: Path) -> None:
    assert [c.binding for c in enumerate_cameras(sys_root)] == [
        "CAMSER01",
        "port-3-1.3",
        "port-3-2.1",
        "port-3-2.2",
        "HOSTILE1",
    ]


def test_no_video4linux_directory_is_no_cameras(tmp_path: Path) -> None:
    assert enumerate_cameras(tmp_path) == []


def test_untrusted_serial_never_mints_a_port_key_or_breaks_the_listing(sys_root: Path) -> None:
    (sys_root / _USB3 / "3-1.3" / "serial").write_text("port-3-9.9\n")
    cams = [c for c in enumerate_cameras(sys_root) if c.usb_path == "3-1.3"]
    assert [(c.binding, c.identity_basis, c.serial) for c in cams] == [("port-3-1.3", "port", None)]


def test_nothing_under_dev_is_opened(sys_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
    assert len(enumerate_cameras(sys_root)) == 5
    assert seen  # the guard was live: sysfs files were read through it


def test_local_facade_lists_cameras(sys_root: Path) -> None:
    assert local.list_cameras(sys_root) == enumerate_cameras(sys_root)
