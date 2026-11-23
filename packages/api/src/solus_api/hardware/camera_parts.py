"""Cameras on this computer as parts with a video channel (SOLUSDEV-326 P7, Q12).

The local runner lists cameras from sysfs (`local.list_cameras`); nothing here opens a camera
node, starts a session or reads a frame. A camera is a `usb_video` identity, device ref
`uvc:<binding>` (its USB serial, else `port-<USB port path>`). `inspect_cameras` answers one
inspection of the group ref whose rows are every camera; `create_camera_parts` writes one part
per kept row with the five channels Live Bench reads, lone or under a robot, keyed by its device
ref (`external_ref`) so Live Bench finds it by its device key.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from solus_api.core.errors import APIError
from solus_api.hardware.config import (
    BrainIdentity,
    ConfigDraft,
    FieldProvenance,
    LifecycleState,
    PartConfig,
    PortableTransportBinding,
    ProvenanceRecord,
    TelemetryChannel,
    TransportKind,
)
from solus_api.hardware.detect import ProposalOut
from solus_api.hardware.inspections import Inspection, record_inspection

#: The group ref `hardware.inspect_device` takes: every camera on this computer in one inspection.
GROUP_REF: Final = "uvc:this-computer"
_PREFIX: Final = "uvc:"
#: A row's address is at most 64 characters (`ProposalRowOut`): a longer binding is left out.
_ADDRESS_MAX: Final = 64
#: (name, unit, display): the five channels Live Bench reads of a camera.
CAMERA_CHANNELS: Final = (
    ("frame", None, "video"),
    ("frame_rate", "Hz", "plot"),
    ("brightness", "%", "plot"),
    ("frame_signature", "id", "plot"),
    ("scene_change", "%", "plot"),
)
PORT_NOTE: Final = " It has no serial number, so it is tied to this USB port."


def is_camera_group(device_ref: object) -> bool:
    return device_ref == GROUP_REF


def is_camera_ref(device_ref: object) -> bool:
    return isinstance(device_ref, str) and device_ref.startswith(_PREFIX)


def _kept(cameras: Sequence[Any]) -> list[Any]:
    """Cameras whose binding fits a row address and never reads as the group ref."""
    return [c for c in cameras if len(c.binding) <= _ADDRESS_MAX and c.binding != GROUP_REF[4:]]


async def list_cameras(local: Any) -> list[Any]:
    """This computer's cameras (`[]` for a runner that cannot list them), off the loop."""
    lister: Callable[[], Sequence[Any]] | None = getattr(local, "list_cameras", None)
    return [] if lister is None else _kept(await asyncio.to_thread(lister))


def camera_devices(cameras: Sequence[Any]) -> list[dict[str, Any]]:
    """Cameras as `detect_devices` rows (`DetectedDeviceOut`), for `hardware.list_devices`."""
    return [
        {
            "transport": "usb_video",
            "device_ref": f"{_PREFIX}{c.binding}",
            "identity": {"kind": "usb_video", "binding": c.binding},
            "level": "transport",
            "board": None,
            "board_class": None,
            "mcu_known": False,
            "confidence": 0.5,
            "evidence": [],
            "ambiguous": False,
            "last_seen_path": None,
            "headline": c.name or "Camera",
            "identity_basis": "port_position" if c.identity_basis == "port" else "serial",
        }
        for c in cameras
    ]


def camera_proposal(cameras: Sequence[Any]) -> ProposalOut:
    """The group inspection: one row per camera (address = binding, model = its name)."""
    ported = any(c.identity_basis == "port" for c in cameras)
    count = len(cameras)
    return ProposalOut.model_validate(
        {
            "device_ref": GROUP_REF,
            "identity": None,
            "level": "transport",
            "summary": f"{count} camera{'' if count == 1 else 's'} on this computer"
            + ("; one has no serial number, so it is tied to its USB port" if ported else ""),
            "driver_id": None,
            "params": {},
            "rows": [
                {
                    "id": f"{_PREFIX}{c.binding}",
                    "subject": "camera",
                    "address": c.binding,
                    "model": c.name or None,
                    "proposed_function": None,
                    "confidence": None,
                    "evidence": [],
                    "provenance": "bus",
                }
                for c in cameras
            ],
            "disambiguation": None,
            "confidence": 0.5,
            "headline": "Cameras on this computer",
            "identity_basis": "port_position" if ported else "serial",
        }
    )


async def inspect_cameras(
    sessions: Any, local: Any, project_id: uuid.UUID, user_id: uuid.UUID
) -> Inspection:
    """Keep the group inspection for the member (the same store and event as any inspection)."""
    proposal = camera_proposal(await list_cameras(local))
    async with sessions() as session:
        found = await record_inspection(
            session, local, proposal, project_id=project_id, user_id=user_id
        )
        await session.commit()
    return found


def camera_names(rows: Sequence[Any], picked: Sequence[Mapping[str, Any]]) -> list[str]:
    """Each picked row's part name: the person's, else the camera's own, the repeats numbered."""
    by_id = {row.id: row for row in rows}
    names: list[str] = []
    for pick in picked:
        base = " ".join(str(pick.get("name") or by_id[pick["row_id"]].model or "Camera").split())
        name, number = base, 1
        while name in names:
            number += 1
            name = f"{base} {number}"
        names.append(name)
    return names


def check_camera_rows(
    proposal: ProposalOut, target: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], limit: int
) -> None:
    """What add_parts refuses for a camera inspection: a new robot (cameras join a robot that
    exists, or stand alone), or rows that are not distinct cameras of this inspection."""
    from solus_api.agent.tools.hardware_card_words import _refusal_of

    if target["kind"] == "new":
        raise _refusal_of("Cameras are added on their own (target none) or to an existing robot.")
    ids = [row["row_id"] for row in rows]
    unknown = set(ids) - {row.id for row in proposal.rows}
    if unknown or len(set(ids)) != len(ids) or not 1 <= len(ids) <= limit:
        raise _refusal_of(f"Name 1 to {limit} distinct cameras of this inspection.")


def camera_config(binding: str) -> ConfigDraft:
    """A camera part's config: its five live channels and the one brain that is the camera."""
    detected = ProvenanceRecord(by=FieldProvenance.DETECTED)
    return ConfigDraft(
        component=PartConfig(
            telemetry=[
                TelemetryChannel(name=name, unit=unit, display=display)  # type: ignore[arg-type]
                for name, unit, display in CAMERA_CHANNELS
            ],
            lifecycle=LifecycleState.LIVE,
        ),
        identity=[
            BrainIdentity(
                binding=PortableTransportBinding(kind=TransportKind.USB_VIDEO, binding=binding)
            )
        ],
        provenance={"component": detected, "identity": detected},
    )


async def refuse_held(
    session: Any, project_id: uuid.UUID, refs: Sequence[str], hides: Callable[[Any], bool]
) -> None:
    """409 when any part already holds a picked camera (as AddConnection does); a holder the
    member may not see is never named."""
    from solus_api.hardware.device_memory import device_context

    held = (
        await device_context(session, project_id, [{"device_ref": r} for r in refs], None)
    ).holders
    rows = [attrs for found in held.values() for _, attrs in found]
    if not rows:
        return
    if any(not hides(attrs) for attrs in rows):
        raise APIError(409, "conflict", "A camera you picked is already added. Nothing was added.")
    raise APIError(
        409,
        "conflict",
        "A camera you picked is already a teammate's hardware that isn't in the graph yet. "
        "Nothing was added.",
    )


async def create_camera_parts(
    session: Any,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    picks: Sequence[tuple[str, str]],
    robot_id: uuid.UUID | None,
    key: uuid.UUID,
) -> list[dict[str, Any]]:
    """One part per `(binding, name)`: out of the graph for `user_id`, or under `robot_id` (it
    takes the robot's visibility). Replayable on `key`. No session starts; no frame is read."""
    from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations

    created: list[dict[str, Any]] = []
    operations = ReviewedHardwareOperations(session, project_id, user_id)
    for binding, name in picks:
        body = HardwareEntityCreate(
            kind="part", name=name, parent_id=robot_id, config=camera_config(binding)
        )
        response, _ = await operations.create(
            uuid.uuid5(key, binding),
            body,
            in_graph=False,
            onboarded_by=user_id,
            external_ref=f"{_PREFIX}{binding}",
        )
        created.append(response["entity"])
    return created
