"""SOLUSDEV-330 P10 review: who may take one of a robot link's streams (P10 spec 1.13 R5).

A stream takes at most `LINK_SUBSCRIBERS_MAX` (8) sockets, at most `LINK_PERSON_SUBSCRIBERS` (2)
of one person, and everyone but the session's owner together at most `LINK_OTHERS_SUBSCRIBERS`
(6): the owner is never locked out of their own camera. The server's own takers (a recording,
the looks' stills) hold slots of their own. A refusal is `ValueError`; a socket answers it with
its existing 4429 (`test_link_media_socket.py`).
"""

from __future__ import annotations

import uuid

import pytest
from solus_api.livebench.robot_link import link_events
from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
from solus_api.livebench.robot_link.link_events import LinkTakers
from solus_api.livebench.robot_link.link_wire import FLAG_KEY_UNIT
from test_link_connection import CAM, H264_KEY, _tlc_link, _tlc_row

_TLT_STREAM = uuid.uuid4()
_TLT_OWNER = uuid.uuid4()


def _tlt_take(unit: LinkStreamUnit) -> None:
    return None


def _tlt_add(takers: LinkTakers, person: uuid.UUID | None, owner: bool = False) -> object:
    return takers.add(_TLT_STREAM, _tlt_take, person, owner)


def test_the_caps_are_eight_two_and_six() -> None:
    assert link_events.LINK_SUBSCRIBERS_MAX == 8
    assert link_events.LINK_PERSON_SUBSCRIBERS == 2
    assert link_events.LINK_OTHERS_SUBSCRIBERS == 6


def test_a_persons_third_socket_on_one_stream_is_refused() -> None:
    takers, bob = LinkTakers(), uuid.uuid4()
    _tlt_add(takers, bob)
    _tlt_add(takers, bob)

    with pytest.raises(ValueError):
        _tlt_add(takers, bob)
    _tlt_add(takers, uuid.uuid4())  # another person still may
    assert len(takers.of(_TLT_STREAM)) == 3


def test_teammates_together_leave_the_owner_room_for_two() -> None:
    takers = LinkTakers()
    for _ in range(3):  # three teammates, two sockets each: the six others may hold
        person = uuid.uuid4()
        _tlt_add(takers, person)
        _tlt_add(takers, person)

    with pytest.raises(ValueError):
        _tlt_add(takers, uuid.uuid4())  # a fourth teammate
    _tlt_add(takers, _TLT_OWNER, owner=True)
    _tlt_add(takers, _TLT_OWNER, owner=True)
    assert len(takers.of(_TLT_STREAM)) == link_events.LINK_SUBSCRIBERS_MAX
    with pytest.raises(ValueError):
        _tlt_add(takers, _TLT_OWNER, owner=True)  # the owner's own cap still holds


def test_a_released_slot_is_free_again_and_streams_are_counted_apart() -> None:
    takers, bob = LinkTakers(), uuid.uuid4()
    _tlt_add(takers, bob)
    release = takers.add(_TLT_STREAM, _tlt_take, bob, False)
    with pytest.raises(ValueError):
        _tlt_add(takers, bob)

    release()
    _tlt_add(takers, bob)
    takers.add(uuid.uuid4(), _tlt_take, bob, False)  # another stream: its own count
    assert len(takers.of(_TLT_STREAM)) == 2


def test_the_servers_own_takers_never_take_a_persons_slot() -> None:
    takers = LinkTakers()
    for _ in range(link_events.LINK_SUBSCRIBERS_MAX):
        _tlt_add(takers, None)
    with pytest.raises(ValueError):
        _tlt_add(takers, None)

    _tlt_add(takers, _TLT_OWNER, owner=True)  # a socket still has its room
    assert len(takers.of(_TLT_STREAM)) == link_events.LINK_SUBSCRIBERS_MAX + 1


async def test_the_connection_holds_a_teammate_to_two_and_still_serves_the_owner() -> None:
    async with _tlc_link() as w:
        await w.conn.start()
        row, bob = _tlc_row(w.conn, CAM), uuid.uuid4()
        seen: list[LinkStreamUnit] = []
        for _ in range(2):
            w.conn.subscribe_stream(row.stream_id, seen.append, person=bob)
        with pytest.raises(ValueError):
            w.conn.subscribe_stream(row.stream_id, seen.append, person=bob)

        mine: list[LinkStreamUnit] = []
        w.conn.subscribe_stream(row.stream_id, mine.append, person=_TLT_OWNER, owner=True)
        await w.send_until(600, H264_KEY, lambda: bool(mine), flags=FLAG_KEY_UNIT)
        assert len(seen) == 2 * len(mine)
