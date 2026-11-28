"""Decoded stills cached per run (SOLUSDEV-330 P7-23, P7 spec 1.20).

"Cache decoded stills per session": a recording is a run, so the cache is per run, in the API
process's memory only (never on disk, served by no route), keyed by the VIEWER as well, so a
still decoded for one person is never answered to another (decision 17). Bound: 64 stills and
8 MiB a run, 32 MiB in all, least recently used out first, 15 minutes from its put at most.
A segment's bytes never change once stored, so a re-save of the run's record stales nothing.
Its one reader is `CachedDecoder`, the decoder a recorded look calls after the run's and the
camera's visibility passed for that viewer. Keys hold ids and numbers only.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final
from uuid import UUID

from solus_api.livebench.looks.look_types import (
    DecodeAnswer,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    StillDecoder,
)

logger = logging.getLogger(__name__)

DECODED_CACHE_RUN_ENTRIES: Final = 64
DECODED_CACHE_RUN_BYTES: Final = 8 * 1024 * 1024
DECODED_CACHE_BYTES: Final = 32 * 1024 * 1024
DECODED_CACHE_TTL_S: Final = 900


@dataclass(frozen=True, slots=True)
class DecodedKey:
    """Whose still, of which run's segment, at which wanted time and width."""

    viewer_id: UUID
    run_id: UUID
    artifact_id: UUID
    at_us: int
    max_width: int


@dataclass(frozen=True, slots=True)
class _DchEntry:
    still: DecodedStill
    expires: float

    @property
    def size(self) -> int:
        return len(self.still.jpeg)


class DecodedCache:
    """The bounded store; least recently used first in `_order` and in each run's own order."""

    def __init__(self, *, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._order: OrderedDict[DecodedKey, _DchEntry] = OrderedDict()
        self._runs: dict[UUID, OrderedDict[DecodedKey, None]] = {}
        self._run_bytes: dict[UUID, int] = {}
        self._bytes = 0

    def get(self, key: DecodedKey) -> DecodedStill | None:
        entry = self._order.get(key)
        if entry is None:
            return None
        if entry.expires <= self._now():
            self._dch_drop(key)
            return None
        self._order.move_to_end(key)
        self._runs[key.run_id].move_to_end(key)
        return entry.still

    def put(self, key: DecodedKey, still: DecodedStill) -> None:
        """Kept unless larger than a run's whole room; what it needs room for goes LRU first."""
        size = len(still.jpeg)
        if size > DECODED_CACHE_RUN_BYTES or size > DECODED_CACHE_BYTES:
            return
        if key in self._order:
            self._dch_drop(key)
        self._dch_expire()
        self._dch_room(key.run_id, size)
        self._order[key] = _DchEntry(still, self._now() + DECODED_CACHE_TTL_S)
        self._runs.setdefault(key.run_id, OrderedDict())[key] = None
        self._run_bytes[key.run_id] = self._run_bytes.get(key.run_id, 0) + size
        self._bytes += size

    def clear(self) -> None:
        """Everything out. The app never calls it (the cache lives and dies with the process);
        tests do."""
        self._order, self._runs, self._run_bytes, self._bytes = OrderedDict(), {}, {}, 0

    def _dch_room(self, run_id: UUID, size: int) -> None:
        run = self._runs.get(run_id, OrderedDict())
        while run and (
            len(run) >= DECODED_CACHE_RUN_ENTRIES
            or self._run_bytes[run_id] + size > DECODED_CACHE_RUN_BYTES
        ):
            self._dch_drop(next(iter(run)))
        while self._order and self._bytes + size > DECODED_CACHE_BYTES:
            self._dch_drop(next(iter(self._order)))

    def _dch_expire(self) -> None:
        now = self._now()
        for key in [key for key, entry in self._order.items() if entry.expires <= now]:
            self._dch_drop(key)

    def _dch_drop(self, key: DecodedKey) -> None:
        entry = self._order.pop(key)
        run = self._runs[key.run_id]
        del run[key]
        self._bytes -= entry.size
        self._run_bytes[key.run_id] -= entry.size
        if not run:
            del self._runs[key.run_id], self._run_bytes[key.run_id]


def _dch_key(request: DecodeRequest, at_us: int) -> DecodedKey:
    scope = request.scope
    return DecodedKey(scope.viewer_id, scope.run_id, scope.artifact_id, at_us, request.max_width)


class CachedDecoder:
    """1.19's `StillDecoder` in front of `inner`: every wanted time found under (the request's
    scope, the time, the width) answers from the cache; only the others reach `inner` (one child
    for them); what `inner` answers for them is put, a refusal puts nothing. Never raises."""

    def __init__(self, inner: StillDecoder, cache: DecodedCache) -> None:
        self._inner, self._cache = inner, cache

    async def decode(self, request: DecodeRequest) -> DecodeAnswer:
        try:
            return await self._dch_decode(request)
        except Exception as exc:  # never raises (a cancellation is no `Exception`): one log line
            run, error = request.scope.run_id, type(exc).__name__
            logger.warning("decoded stills failed: run=%s error=%s", run, error)
            return DecodeRefusal("failed")

    async def _dch_decode(self, request: DecodeRequest) -> DecodeAnswer:
        wanted = sorted(set(request.want_us))
        found = {at: still for at in wanted if (still := self._cache.get(_dch_key(request, at)))}
        missing = tuple(at for at in wanted if at not in found)
        if missing:
            answer = await self._inner.decode(replace(request, want_us=missing))
            if isinstance(answer, DecodeRefusal):
                return answer
            got = {still.at_us: still for still in answer if still.at_us in missing}
            for at, still in got.items():
                self._cache.put(_dch_key(request, at), still)
            found = {**found, **got}
        cached, run = len(wanted) - len(missing), request.scope.run_id
        logger.info("decoded stills: run=%s cached=%s decoded=%s", run, cached, len(missing))
        return tuple(found[at] for at in sorted(request.want_us) if at in found)
