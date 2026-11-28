"""SOLUSDEV-330 P10 review round 4 — what a robot link's skip claims (`LinkClaims`): the devices
its robot records, never an id another computer of the same session also folds or lists."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from solus_api.livebench.robot_link.link_offer import LinkChannel
from solus_api.livebench.robot_link.link_record_claims import LinkClaims, lrcl_session
from solus_api.livebench.sessions import SessionNotFoundError

_LRCLT_SESSION = uuid.UUID(int=40)


def _lrclt_link(folds: dict[str, str], *topics: str) -> Any:
    channels = {n: LinkChannel(c=n, payload="ros", topic=t) for n, t in enumerate(topics, 1)}
    return SimpleNamespace(_folds=folds, _channels=channels)


def _lrclt_conn(*links: Any) -> Any:
    return SimpleNamespace(links=lambda: links)


def test_a_link_alone_claims_its_ros_topics_and_its_own_library_lines() -> None:
    link = _lrclt_link({"/solus/lib/imu": "a", "/joint_states": "a"}, "/joint_states")
    claims = LinkClaims(link)
    assert claims.held((_LRCLT_SESSION, _lrclt_conn(link))) == _LRCLT_SESSION
    assert claims("/joint_states") and claims("/joint_states/arm") and claims("/solus/lib/imu")
    assert not claims("/solus/lib/other") and not claims("/joint") and not claims("usb:ARM-1")


def test_an_id_another_computer_also_folds_or_lists_is_never_claimed() -> None:
    link = _lrclt_link({"/solus/lib/imu": "a", "/solus/lib/own": "a"}, "/joint_states", "/odom")
    other = _lrclt_link({"/solus/lib/imu": "b", "/odom": "b"}, "/joint_states")
    claims = LinkClaims(link)
    claims.held((_LRCLT_SESSION, _lrclt_conn(link, other)))
    assert not claims("/solus/lib/imu")  # a library id both computers send
    assert not claims("/joint_states/arm")  # a topic both list
    assert not claims("/odom")  # a topic the other computer's lines also folded
    assert claims("/solus/lib/own")  # only this computer's
    assert claims("/odom/x")  # the other folded `/odom` only, not what is under it


def test_a_computer_that_joins_later_is_read_from_the_session_as_it_holds_it() -> None:
    link, other = _lrclt_link({"/solus/lib/imu": "a"}), _lrclt_link({})
    held: list[Any] = [link]
    claims = LinkClaims(link)
    claims.held((_LRCLT_SESSION, SimpleNamespace(links=lambda: tuple(held))))
    assert claims("/solus/lib/imu")
    held.append(other)
    other._folds = {"/solus/lib/imu": "b"}
    assert not claims("/solus/lib/imu")


def test_a_link_with_no_session_held_or_a_connection_without_links_claims_its_own() -> None:
    link = _lrclt_link({"/solus/lib/imu": "a"})
    claims = LinkClaims(link)
    assert claims.held(None) is None and claims("/solus/lib/imu")
    claims.held((_LRCLT_SESSION, link))  # a session whose one connection is the link itself
    assert claims("/solus/lib/imu")
    assert not LinkClaims(SimpleNamespace())("/solus/lib/imu")  # no table: nothing claimed


def test_the_session_is_found_by_its_connection_or_the_links_it_holds() -> None:
    link, conn = _lrclt_link({}), None
    gone = uuid.UUID(int=41)

    def find(project_id: uuid.UUID, session_id: uuid.UUID) -> Any:
        if session_id == gone:
            raise SessionNotFoundError(str(session_id))
        return SimpleNamespace(conn=conn)

    outs = [SimpleNamespace(id=gone), SimpleNamespace(id=_LRCLT_SESSION)]
    manager = SimpleNamespace(list=lambda project_id, status: outs, _find=find)
    assert lrcl_session(manager, uuid.UUID(int=1), link) is None
    conn = _lrclt_conn(link)
    assert lrcl_session(manager, uuid.UUID(int=1), link) == (_LRCLT_SESSION, conn)
    conn = link
    assert lrcl_session(manager, uuid.UUID(int=1), link) == (_LRCLT_SESSION, link)
