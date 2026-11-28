"""SOLUSDEV-330 P7-03: the still ports of this process (P7 spec 1.6; docs/api/bench-sessions.md
section 15.3), by project, session and camera, at `app.state.bench_stills`.

A media socket registers its port after `opened` went out and unregisters it first when it
finishes. A look asks the broker, never a socket: the broker answers only for the port of that
project, session and camera whose user is the person the look is billed to (the session's
owner), so nobody else's look can ask an app for a still. It never raises.
"""

from __future__ import annotations

import logging
from typing import Any, Final, Protocol
from uuid import UUID

from solus_api.livebench.looks.still_port import RawStill, StillMode

logger = logging.getLogger(__name__)

_SbKey = tuple[UUID, UUID, UUID]  # (project, session, camera)
_SB_NOT_OWNER: Final = "still ask refused: session=%s part=%s reason=not the socket's user"
_SB_FAILED: Final = "still ask failed: session=%s part=%s error=%s"


class StillSource(Protocol):
    """A camera's stills: an app's `StillPort` or a robot link's (P10-27S `link_stills`)."""

    project_id: UUID
    session_id: UUID
    part_id: UUID
    user_id: UUID

    async def request(
        self, *, mode: StillMode, at_us: int, count: int, max_width: int, max_height: int
    ) -> tuple[RawStill, ...]: ...  # fmt: skip


def _sb_key_of(port: StillSource) -> _SbKey:
    return (port.project_id, port.session_id, port.part_id)


class StillBroker:
    """The process's still ports: one a camera stream that answers stills."""

    def __init__(self) -> None:
        self._ports: dict[_SbKey, StillSource] = {}

    def register(self, port: StillSource) -> None:
        """A socket's port, after its `opened`; a newer socket's port replaces an older one."""
        self._ports = {**self._ports, _sb_key_of(port): port}

    def unregister(self, port: StillSource) -> None:
        """A socket's port leaves when it finishes; another socket's port of the key stays."""
        key = _sb_key_of(port)
        if self._ports.get(key) is port:
            self._ports = {k: kept for k, kept in self._ports.items() if k != key}

    def has_port(self, project_id: UUID, session_id: UUID, part_id: UUID) -> bool:
        return (project_id, session_id, part_id) in self._ports

    def parts_of(self, project_id: UUID, session_id: UUID) -> tuple[UUID, ...]:
        """The cameras of the session that have a port, in the order they were registered (a
        robot computer's camera set: read from its ports, never from the robot at look time)."""
        return tuple(part for (p, s, part) in self._ports if (p, s) == (project_id, session_id))

    async def ask(
        self,
        *,
        billed_user: UUID,
        project_id: UUID,
        session_id: UUID,
        part_id: UUID,
        mode: StillMode,
        at_us: int,
        count: int,
        max_width: int,
        max_height: int,
    ) -> tuple[RawStill, ...]:
        """The camera's stills, asked of its app: () with no port, for anyone but the port's
        user, or when the request fails. Never raises."""
        port = self._ports.get((project_id, session_id, part_id))
        if port is None:
            return ()
        if port.user_id != billed_user:
            logger.info(_SB_NOT_OWNER, session_id, part_id)
            return ()
        try:
            return await port.request(
                mode=mode, at_us=at_us, count=count, max_width=max_width, max_height=max_height
            )
        except Exception as error:
            logger.warning(_SB_FAILED, session_id, part_id, type(error).__name__)
            return ()


def still_broker_of(state: Any) -> StillBroker:
    """The one getter of the process's broker (the media socket and the scheduler)."""
    broker = getattr(state, "bench_stills", None)
    if not isinstance(broker, StillBroker):
        broker = StillBroker()
        state.bench_stills = broker
    return broker
