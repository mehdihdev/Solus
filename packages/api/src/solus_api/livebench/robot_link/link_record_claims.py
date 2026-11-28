"""SOLUSDEV-330 P10 — what a robot link's skip claims (`LinkClaims`, the run recorder's predicate).

The devices its robot records itself: its ROS topics' lines and the telemetry-library lines that
arrived on that link, never an id another computer of the same session also folds or lists (that
robot never read the other computer's lines, so the laptop writes the id for every computer). Read
per packet from the tables the session's links hold now: no await, no graph read. Since review
round 5 a library id has one owner a session (the first link to fold it; another link refuses its
lines, `RobotLinkConnection.unowned_lib`), so this rule is the second guard."""

from __future__ import annotations

import contextlib
from typing import Any
from uuid import UUID

from solus_api.livebench.robot_link.link_offer import LIB_ROOT
from solus_api.livebench.sessions import SessionNotFoundError


def lrcl_session(manager: Any, project_id: UUID, link: Any) -> tuple[UUID, Any] | None:
    """The active session whose connection is `link` or holds it (`BrainsConnection.links`), and
    that connection. `SessionManager` has no public read of a connection: `_find`, as the media
    socket does."""
    for out in manager.list(project_id, status="active"):
        with contextlib.suppress(SessionNotFoundError):
            conn = manager._find(project_id, out.id).conn
            links = getattr(conn, "links", None)
            if conn is link or (callable(links) and link in links()):
                return UUID(str(out.id)), conn
    return None


def _lrcl_topic(link: Any, device_id: str) -> bool:
    channels = getattr(link, "_channels", {}).values()  # the link's own table
    topics = [c.topic for c in channels if c.payload == "ros" and c.topic]
    return any(device_id == t or device_id.startswith(t + "/") for t in topics)


class LinkClaims:
    """One link's skip predicate: its robot's devices no other computer of its session sends."""

    def __init__(self, link: Any) -> None:
        self._link = link
        self._conn: Any = None  # the session's connection: its links read as it holds them

    def held(self, found: tuple[UUID, Any] | None) -> UUID | None:
        """The link's session found (`lrcl_session`): its connection kept; the session's id."""
        if found is None:
            return None
        self._conn = found[1]
        return found[0]

    def __call__(self, device_id: str) -> bool:
        if device_id.startswith(LIB_ROOT + "/"):
            mine = device_id in getattr(self._link, "_folds", {})  # what arrived on this link
        else:
            mine = _lrcl_topic(self._link, device_id)
        return mine and not any(
            other is not self._link
            and (device_id in getattr(other, "_folds", {}) or _lrcl_topic(other, device_id))
            for other in self._others()
        )

    def refused(self) -> frozenset[str]:
        """The library ids the link refused (another computer of the session owns each): its
        robot copy's lines of them are not the run's (the pull leaves their rows out)."""
        return frozenset(getattr(self._link, "unowned_lib", ()))

    def _others(self) -> tuple[Any, ...]:
        links = getattr(self._conn, "links", None)
        return tuple(links()) if callable(links) else ()
