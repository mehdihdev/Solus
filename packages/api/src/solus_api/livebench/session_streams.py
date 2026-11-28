"""SOLUSDEV-330 P5-11: the stream rows of one `local_media` session (P5 spec 1.4;
docs/api/bench-sessions.md section 15).

A row is opened when the media socket accepts an `open`, grows by what a run took of it, and
ends when the socket closes, the open is refused or the session ends. At most
`MAX_SESSION_STREAMS` rows are live, one per part; at most `MAX_SESSION_STREAM_ROWS` are listed,
the oldest ended row leaving first and a live row never. Rows are frozen models: every change
replaces one. Pure: no database, no asyncio.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Final
from uuid import UUID

from solus_api.livebench.session_stream_types import (
    MAX_SESSION_STREAM_ROWS,
    MAX_SESSION_STREAMS,
    MEDIA_PRODUCER,
    SessionStreamOut,
    StreamClockOut,
    StreamEndReason,
    StreamKind,
)

#: why an open is refused (words only)
TOO_MANY_STREAMS: Final = "too_many_streams"
PART_STREAMING: Final = "part_already_streaming"
_SS_CLOCK: Final = StreamClockOut(basis="wall", stamped_by="host")


class StreamRefusedError(Exception):
    """An open the session's stream rows refuse. `reason` is fixed words."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SessionStreams:
    """The stream rows of one session, in open order."""

    def __init__(self) -> None:
        self._rows: dict[UUID, SessionStreamOut] = {}

    def _live(self) -> list[SessionStreamOut]:
        return [row for row in self._rows.values() if row.status == "live"]

    def open(
        self,
        *,
        part_id: UUID,
        device_id: str,
        kind: StreamKind,
        codec: str,
        width: int | None,
        height: int | None,
        fps: float | None,
        at: datetime,
    ) -> SessionStreamOut:
        """A new live row. Raises `StreamRefusedError` for a part with a live stream and for a
        stream past `MAX_SESSION_STREAMS` live ones; nothing changes then."""
        live = self._live()
        if any(row.part_id == part_id for row in live):
            raise StreamRefusedError(PART_STREAMING)
        if len(live) >= MAX_SESSION_STREAMS:
            raise StreamRefusedError(TOO_MANY_STREAMS)
        row = SessionStreamOut(
            stream_id=uuid.uuid4(),
            part_id=part_id,
            device_id=device_id,
            kind=kind,
            codec=codec,
            width=width,
            height=height,
            fps=fps,
            clock=_SS_CLOCK,
            producer=MEDIA_PRODUCER,
            status="live",
            started_at=at,
        )
        self._rows[row.stream_id] = row
        self._trim()
        return row

    def _trim(self) -> None:
        """The oldest ended rows leave until the bound holds (live rows are at most 8 of 32)."""
        ended = [key for key, row in self._rows.items() if row.status == "ended"]
        for key in ended[: max(0, len(self._rows) - MAX_SESSION_STREAM_ROWS)]:
            del self._rows[key]

    def add(self, stream_id: UUID, *, units: int, bytes: int) -> None:
        """What a run took of the stream; an unknown stream is a no-op."""
        row = self._rows.get(stream_id)
        if row is None:
            return
        grown = {"units": row.units + max(0, units), "bytes": row.bytes + max(0, bytes)}
        self._rows[stream_id] = row.model_copy(update=grown)

    def end(
        self, stream_id: UUID, reason: StreamEndReason, at: datetime
    ) -> SessionStreamOut | None:
        """The row ended now; None for an unknown stream and for one already ended."""
        row = self._rows.get(stream_id)
        if row is None or row.status == "ended":
            return None
        ended = SessionStreamOut.model_validate(
            {**row.model_dump(), "status": "ended", "ended_at": at, "end_reason": reason}
        )
        self._rows[stream_id] = ended
        return ended

    def end_all(self, reason: StreamEndReason, at: datetime) -> list[SessionStreamOut]:
        """Every live row ended now, in open order."""
        ended = (self.end(row.stream_id, reason, at) for row in self._live())
        return [row for row in ended if row is not None]

    def rows(self) -> list[SessionStreamOut]:
        """A copy of every row, in open order; ended rows stay listed within the bound."""
        return list(self._rows.values())
