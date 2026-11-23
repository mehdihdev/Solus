"""Cameras on this computer (SOLUSDEV-326 P7, Q12): read from sysfs only.

Walks `/sys/class/video4linux/video*`: name, index and the USB device above each node. Nodes of
one USB device are one camera. Never opens a `/dev/video*` node and never reads formats or
frames. The binding is the USB serial, else `port-<USB port path>` (the `usb_serial` rule);
serials are device text and untrusted, and a serial two cameras share cannot tell them apart,
so those cameras fall back to their port.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from livebench.recognition.passive import PORT_BINDING_PREFIX

NAME_MAX: Final = 64
_BINDING: Final = re.compile(r"[^/\s]{1,128}")
_NODE: Final = re.compile(r"video(\d{1,4})")


@dataclass(frozen=True)
class CameraDevice:
    binding: str
    name: str
    nodes: tuple[str, ...]
    usb_path: str
    serial: str | None
    identity_basis: Literal["serial", "port"]


def _video_attr(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _clean_name(raw: str) -> str:
    """One line, control characters dropped, at most NAME_MAX characters."""
    line = raw.split("\n", 1)[0]
    return "".join(ch for ch in line if ch.isprintable())[:NAME_MAX].strip()


def _usb_device(node: Path, sys_root: Path) -> Path | None:
    """The USB device directory above a node (the nearest ancestor holding `idVendor`)."""
    for parent in node.parents:
        if parent == sys_root or parent == parent.parent:
            return None
        if (parent / "idVendor").is_file():
            return parent
    return None


def _serial_of(usb: Path) -> str | None:
    raw = _video_attr(usb / "serial").strip()
    ok = _BINDING.fullmatch(raw) and not raw.startswith(PORT_BINDING_PREFIX)
    return raw if ok else None


def enumerate_cameras(sys_root: Path = Path("/sys")) -> list[CameraDevice]:
    """USB cameras, one per USB device, ordered by their lowest node. [] with no video4linux
    directory (macOS and Windows camera listing is out of scope)."""
    class_dir = sys_root / "class" / "video4linux"
    if not class_dir.is_dir():
        return []
    root = sys_root.resolve()
    groups: dict[Path, list[tuple[int, str, str]]] = {}
    for link in sorted(class_dir.iterdir()):
        match = _NODE.fullmatch(link.name)
        usb = _usb_device(link.resolve(), root) if match else None
        if match is None or usb is None:
            continue  # not a video node, or not on USB
        name = _clean_name(_video_attr(link / "name"))
        groups.setdefault(usb, []).append((int(match.group(1)), link.name, name))
    serials = {usb: _serial_of(usb) for usb in groups}
    shared = {s for s, n in Counter(serials.values()).items() if s and n > 1}
    cameras: list[CameraDevice] = []
    for usb, nodes in sorted(groups.items(), key=lambda kv: min(kv[1])[0]):
        nodes.sort()
        serial = serials[usb]
        by_serial = serial is not None and serial not in shared
        binding = serial if by_serial and serial else f"{PORT_BINDING_PREFIX}{usb.name}"
        if not _BINDING.fullmatch(binding):
            continue
        cameras.append(
            CameraDevice(
                binding=binding,
                name=nodes[0][2],
                nodes=tuple(n[1] for n in nodes),
                usb_path=usb.name,
                serial=serial,
                identity_basis="serial" if by_serial else "port",
            )
        )
    return cameras
