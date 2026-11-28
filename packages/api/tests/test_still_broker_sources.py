"""SOLUSDEV-330 P10-27S: the still broker takes any `StillSource` (P10 spec 1.11a; API plan
bench-sessions section 15.3).

A robot computer's camera port answers only the look billed to its user (the session's owner); a
teammate's ask answers () and logs the refusal with ids only. P7's `StillPort` still registers
and answers as before beside it (its own tests, `test_still_broker*.py`, are unchanged).
"""

from __future__ import annotations

import io
import logging
import uuid
from typing import Any

import pytest
from PIL import Image
from solus_api.livebench.looks.look_types import LOOK_STILL_MAX_HEIGHT, LOOK_STILL_MAX_WIDTH
from solus_api.livebench.looks.still_broker import StillBroker, StillSource
from solus_api.livebench.looks.still_port import RawStill, StillPort
from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
from solus_api.livebench.robot_link.link_stills import RobotStillPort

OWNER, MATE = uuid.UUID(int=0x0A), uuid.UUID(int=0x0B)
PROJECT, SESSION = uuid.UUID(int=0x1A), uuid.UUID(int=0x1B)
ROBOT_CAM, APP_CAM = uuid.UUID(int=0xA3), uuid.UUID(int=0xA4)
NOW_US = 1_790_000_000_000_000
LOOK = {"max_width": LOOK_STILL_MAX_WIDTH, "max_height": LOOK_STILL_MAX_HEIGHT}


def _tsbs_robot_port() -> RobotStillPort:
    port = RobotStillPort(
        user_id=OWNER, project_id=PROJECT, session_id=SESSION, part_id=ROBOT_CAM,
        offset_us=lambda: 0, wall_us=lambda: NOW_US,
    )  # fmt: skip
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (9, 9, 9)).save(out, format="JPEG")
    port.take(LinkStreamUnit(uuid.UUID(int=1), "still", False, NOW_US, out.getvalue()))
    assert port.kept == 1
    return port


class _TsbsAppPort(StillPort):
    """P7's port with a request that answers one still (the app side is P7's tests')."""

    async def request(self, **fields: Any) -> tuple[RawStill, ...]:
        return (RawStill(at_us=NOW_US, jpeg=b"\xff\xd8\xff\xd9", index=0),)


async def _tsbs_ask(broker: StillBroker, user: uuid.UUID, part: uuid.UUID) -> tuple[RawStill, ...]:
    return await broker.ask(
        billed_user=user, project_id=PROJECT, session_id=SESSION, part_id=part, mode="ring",
        at_us=NOW_US, count=3, **LOOK,
    )  # fmt: skip


async def test_a_robot_port_answers_only_the_look_billed_to_its_user(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broker, port = StillBroker(), _tsbs_robot_port()
    source: StillSource = port
    broker.register(source)
    assert broker.has_port(PROJECT, SESSION, ROBOT_CAM)
    got = await _tsbs_ask(broker, OWNER, ROBOT_CAM)
    assert [s.at_us for s in got] == [NOW_US]
    with caplog.at_level(logging.INFO):
        assert await _tsbs_ask(broker, MATE, ROBOT_CAM) == ()
    [line] = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert line == (
        f"still ask refused: session={SESSION} part={ROBOT_CAM} reason=not the socket's user"
    )
    broker.unregister(source)
    assert not broker.has_port(PROJECT, SESSION, ROBOT_CAM)
    assert await _tsbs_ask(broker, OWNER, ROBOT_CAM) == ()


async def test_an_app_port_and_a_robot_port_share_the_broker() -> None:
    broker, robot = StillBroker(), _tsbs_robot_port()
    app = _TsbsAppPort(
        user_id=OWNER, project_id=PROJECT, session_id=SESSION, part_id=APP_CAM,
        send=lambda message: _tsbs_never(), close=lambda code, reason: None,
    )  # fmt: skip
    source: StillSource = app
    broker.register(source)
    broker.register(robot)
    assert [s.jpeg for s in await _tsbs_ask(broker, OWNER, APP_CAM)] == [b"\xff\xd8\xff\xd9"]
    assert len(await _tsbs_ask(broker, OWNER, ROBOT_CAM)) == 1
    broker.unregister(robot)
    assert broker.has_port(PROJECT, SESSION, APP_CAM)
    assert not broker.has_port(PROJECT, SESSION, ROBOT_CAM)


async def test_a_stale_robot_port_does_not_unregister_a_newer_one() -> None:
    broker, old, new = StillBroker(), _tsbs_robot_port(), _tsbs_robot_port()
    broker.register(old)
    broker.register(new)
    broker.unregister(old)
    assert broker.has_port(PROJECT, SESSION, ROBOT_CAM)
    broker.unregister(new)
    assert not broker.has_port(PROJECT, SESSION, ROBOT_CAM)


async def _tsbs_never() -> None:
    raise AssertionError("the broker never sends")
