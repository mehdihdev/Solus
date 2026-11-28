"""SOLUSDEV-330 P7-03 (P7 spec 1.6): the process's still ports, by project, session and camera.
The broker asks a port only for the person the look is billed to, the port's own user (the
session's owner): a teammate's look never reaches the owner's app. No database, no socket."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

from solus_api.livebench.looks.still_broker import StillBroker, still_broker_of
from solus_api.livebench.looks.still_port import RawStill, StillPort

_TSB_OWNER = uuid.UUID(int=0x7041)
_TSB_TEAMMATE = uuid.UUID(int=0x7042)
_TSB_PROJECT = uuid.UUID(int=0x7043)
_TSB_SESSION = uuid.UUID(int=0x7044)
_TSB_CAMERA = uuid.UUID(int=0x7045)
_TSB_STILL = RawStill(at_us=1_000, jpeg=b"\xff\xd8\xff\xd9", index=0)


class _TsbPort(StillPort):
    """A port whose request answers one still and remembers who asked what."""

    def __init__(self, **ids: Any) -> None:
        super().__init__(**ids, send=self._tsb_send, close=lambda code, reason: None)
        self.asked: list[dict[str, Any]] = []

    async def _tsb_send(self, payload: dict[str, Any]) -> None:
        raise AssertionError("a fake port never sends")

    async def request(self, **fields: Any) -> tuple[RawStill, ...]:
        self.asked.append(fields)
        return (_TSB_STILL,)


class _TsbRaisingPort(_TsbPort):
    async def request(self, **fields: Any) -> tuple[RawStill, ...]:
        raise RuntimeError("never past the broker")


def _tsb_port(cls: type[_TsbPort] = _TsbPort, **ids: uuid.UUID) -> _TsbPort:
    base = {
        "user_id": _TSB_OWNER,
        "project_id": _TSB_PROJECT,
        "session_id": _TSB_SESSION,
        "part_id": _TSB_CAMERA,
    }
    return cls(**{**base, **ids})


def _tsb_ask(
    broker: StillBroker, billed: uuid.UUID = _TSB_OWNER, **ids: uuid.UUID
) -> tuple[RawStill, ...]:
    where = {"project_id": _TSB_PROJECT, "session_id": _TSB_SESSION, "part_id": _TSB_CAMERA}
    body = {"mode": "ring", "at_us": 1_000, "count": 3, "max_width": 640, "max_height": 360}
    fields: dict[str, Any] = {**where, **ids, **body}
    return asyncio.run(broker.ask(billed_user=billed, **fields))


def test_ask_answers_nothing_with_no_port() -> None:
    assert _tsb_ask(StillBroker()) == ()


def test_ask_reaches_the_owners_port_with_the_request() -> None:
    broker, port = StillBroker(), _tsb_port()
    broker.register(port)

    assert _tsb_ask(broker) == (_TSB_STILL,)
    assert port.asked == [
        {"mode": "ring", "at_us": 1_000, "count": 3, "max_width": 640, "max_height": 360}
    ]


def test_a_teammates_look_never_reaches_the_owners_app() -> None:
    broker, port = StillBroker(), _tsb_port()
    broker.register(port)

    assert _tsb_ask(broker, billed=_TSB_TEAMMATE) == ()
    assert port.asked == []


def test_ask_answers_only_the_port_of_that_project_session_and_camera() -> None:
    broker, port = StillBroker(), _tsb_port()
    broker.register(port)

    assert _tsb_ask(broker, project_id=uuid.uuid4()) == ()
    assert _tsb_ask(broker, session_id=uuid.uuid4()) == ()
    assert _tsb_ask(broker, part_id=uuid.uuid4()) == ()
    assert port.asked == []


def test_ask_never_raises() -> None:
    broker = StillBroker()
    broker.register(_tsb_port(_TsbRaisingPort))

    assert _tsb_ask(broker) == ()


def test_register_unregister_and_has_port() -> None:
    broker, port = StillBroker(), _tsb_port()
    assert not broker.has_port(_TSB_PROJECT, _TSB_SESSION, _TSB_CAMERA)

    broker.register(port)
    assert broker.has_port(_TSB_PROJECT, _TSB_SESSION, _TSB_CAMERA)
    assert not broker.has_port(_TSB_PROJECT, _TSB_SESSION, uuid.uuid4())

    broker.unregister(port)
    assert not broker.has_port(_TSB_PROJECT, _TSB_SESSION, _TSB_CAMERA)
    broker.unregister(port)  # twice is harmless
    assert _tsb_ask(broker) == ()


def test_an_old_ports_unregister_leaves_its_successor() -> None:
    broker, old, new = StillBroker(), _tsb_port(), _tsb_port()
    broker.register(old)
    broker.register(new)  # a reconnect: the newer socket's port

    broker.unregister(old)

    assert broker.has_port(_TSB_PROJECT, _TSB_SESSION, _TSB_CAMERA)
    assert _tsb_ask(broker) == (_TSB_STILL,) and new.asked and not old.asked


def test_still_broker_of_makes_one_broker_per_state() -> None:
    state, other = SimpleNamespace(), SimpleNamespace()

    broker = still_broker_of(state)

    assert isinstance(broker, StillBroker) and state.bench_stills is broker
    assert still_broker_of(state) is broker
    assert still_broker_of(other) is not broker
