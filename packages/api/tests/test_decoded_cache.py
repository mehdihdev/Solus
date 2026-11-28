"""Decoded stills cached per run (SOLUSDEV-330 P7-23, P7 spec 1.20).

`DecodedCache`'s bounds (64 stills and 8 MiB a run, 32 MiB in all, least recently used out
first, 15 minutes at most) on a fake clock, and `CachedDecoder` over a decoder double: only the
uncached wanted times reach the inner decoder, answered in time order; a refusal puts nothing.
No child starts here (the real binary's cases are `test_look_recorded_h264.py`'s)."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Final

import pytest
from solus_api.core.logging import _ConsoleFormatter
from solus_api.livebench.looks import decoded_cache
from solus_api.livebench.looks.decoded_cache import (
    DECODED_CACHE_BYTES,
    DECODED_CACHE_RUN_BYTES,
    DECODED_CACHE_RUN_ENTRIES,
    DECODED_CACHE_TTL_S,
    CachedDecoder,
    DecodedCache,
    DecodedKey,
)
from solus_api.livebench.looks.look_types import (
    DecodeAnswer,
    DecodedStill,
    DecodeRefusal,
    DecodeRequest,
    DecodeScope,
)
from solus_api.livebench.media_units import AccessUnit

_TDCH_MIB: Final = 1024 * 1024
_TDCH_MIB_JPEG: Final = bytes(_TDCH_MIB)  # one shared buffer: the cache counts its length
_TDCH_VIEWER: Final = uuid.UUID(int=1)
_TDCH_TEAMMATE: Final = uuid.UUID(int=2)
_TDCH_RUN: Final = uuid.UUID(int=10)
_TDCH_OTHER_RUN: Final = uuid.UUID(int=11)
_TDCH_ARTIFACT: Final = uuid.UUID(int=20)
_TDCH_WIDTH: Final = 640
_TDCH_UNITS: Final = (
    AccessUnit(key=True, capture_us=1_000, payload=b"\x00\x00\x01\x65", nal_types=()),
)


class _TdchClock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass
class _TdchDecoder:
    """A decoder double: one still per wanted time (or `answer`), every request kept."""

    answer: DecodeAnswer | None = None
    fail: bool = False
    asked: list[DecodeRequest] = field(default_factory=list)

    async def decode(self, request: DecodeRequest) -> DecodeAnswer:
        self.asked.append(request)
        if self.fail:
            raise RuntimeError("a decoder that breaks its contract")
        if self.answer is not None:
            return self.answer
        return tuple(_tdch_still(at) for at in request.want_us)


def _tdch_key(
    at_us: int = 0, *, run: uuid.UUID = _TDCH_RUN, viewer: uuid.UUID = _TDCH_VIEWER
) -> DecodedKey:
    return DecodedKey(viewer, run, _TDCH_ARTIFACT, at_us, _TDCH_WIDTH)


def _tdch_still(at_us: int, jpeg: bytes = b"\xff\xd8\xff\xd9") -> DecodedStill:
    return DecodedStill(at_us=at_us, jpeg=jpeg, width=64, height=36)


def _tdch_request(*want: int, viewer: uuid.UUID = _TDCH_VIEWER) -> DecodeRequest:
    scope = DecodeScope(viewer_id=viewer, run_id=_TDCH_RUN, artifact_id=_TDCH_ARTIFACT)
    return DecodeRequest(scope, _TDCH_UNITS, tuple(want), _TDCH_WIDTH, 360)


def _tdch_kept(cache: DecodedCache, *keys: DecodedKey) -> list[bool]:
    return [cache.get(key) is not None for key in keys]


# --- the cache's bounds -------------------------------------------------------------------------


def test_the_bounds_are_the_spec_s() -> None:
    assert (DECODED_CACHE_RUN_ENTRIES, DECODED_CACHE_RUN_BYTES) == (64, 8 * _TDCH_MIB)
    assert (DECODED_CACHE_BYTES, DECODED_CACHE_TTL_S) == (32 * _TDCH_MIB, 900)


def test_a_put_still_is_got_back_under_its_key_only() -> None:
    cache, still = DecodedCache(), _tdch_still(5)
    cache.put(_tdch_key(5), still)

    assert cache.get(_tdch_key(5)) is still
    assert cache.get(_tdch_key(6)) is None
    assert cache.get(_tdch_key(5, run=_TDCH_OTHER_RUN)) is None
    assert cache.get(DecodedKey(_TDCH_VIEWER, _TDCH_RUN, uuid.UUID(int=21), 5, 640)) is None
    assert cache.get(DecodedKey(_TDCH_VIEWER, _TDCH_RUN, _TDCH_ARTIFACT, 5, 320)) is None


def test_a_key_with_another_viewer_misses() -> None:
    cache = DecodedCache()
    cache.put(_tdch_key(5), _tdch_still(5))

    assert cache.get(_tdch_key(5, viewer=_TDCH_TEAMMATE)) is None
    assert cache.get(_tdch_key(5)) is not None


def test_a_run_keeps_64_stills_the_least_recently_used_out_first() -> None:
    cache = DecodedCache()
    for at in range(64):
        cache.put(_tdch_key(at), _tdch_still(at))
    cache.put(_tdch_key(0, run=_TDCH_OTHER_RUN), _tdch_still(0))
    assert cache.get(_tdch_key(0)) is not None  # read: now the most recently used

    cache.put(_tdch_key(64), _tdch_still(64))

    assert _tdch_kept(cache, _tdch_key(1)) == [False]  # the least recently used of the run
    assert all(_tdch_kept(cache, *(_tdch_key(at) for at in (0, *range(2, 65)))))
    assert _tdch_kept(cache, _tdch_key(0, run=_TDCH_OTHER_RUN)) == [True]  # another run's room


def test_a_run_keeps_8_mib_the_least_recently_used_out_first() -> None:
    cache = DecodedCache()
    for at in range(8):
        cache.put(_tdch_key(at), _tdch_still(at, _TDCH_MIB_JPEG))
    assert all(_tdch_kept(cache, *(_tdch_key(at) for at in range(8))))  # exactly 8 MiB

    cache.put(_tdch_key(8), _tdch_still(8, _TDCH_MIB_JPEG))

    assert _tdch_kept(cache, _tdch_key(0)) == [False]
    assert all(_tdch_kept(cache, *(_tdch_key(at) for at in range(1, 9))))


def test_a_still_larger_than_a_run_s_room_is_not_kept_and_evicts_nothing() -> None:
    cache = DecodedCache()
    cache.put(_tdch_key(0), _tdch_still(0))

    cache.put(_tdch_key(1), _tdch_still(1, bytes(8 * _TDCH_MIB + 1)))

    assert _tdch_kept(cache, _tdch_key(0), _tdch_key(1)) == [True, False]


def test_a_re_put_key_replaces_its_still_and_counts_once() -> None:
    cache, last = DecodedCache(), _tdch_still(0, bytes(_TDCH_MIB))
    for _ in range(9):
        cache.put(_tdch_key(0), _tdch_still(0, _TDCH_MIB_JPEG))
    cache.put(_tdch_key(0), last)
    for at in range(1, 8):
        cache.put(_tdch_key(at), _tdch_still(at, _TDCH_MIB_JPEG))

    assert cache.get(_tdch_key(0)) is last
    assert all(_tdch_kept(cache, *(_tdch_key(at) for at in range(8))))


def test_all_runs_keep_32_mib_the_least_recently_used_out_first() -> None:
    cache = DecodedCache()
    runs = [uuid.UUID(int=100 + n) for n in range(5)]
    for run in runs[:4]:
        for at in range(8):
            cache.put(_tdch_key(at, run=run), _tdch_still(at, _TDCH_MIB_JPEG))
    assert all(_tdch_kept(cache, *(_tdch_key(at, run=r) for r in runs[:4] for at in range(8))))
    assert cache.get(_tdch_key(0, run=runs[0])) is not None  # read: the most recently used

    cache.put(_tdch_key(0, run=runs[4]), _tdch_still(0, _TDCH_MIB_JPEG))

    assert _tdch_kept(cache, _tdch_key(1, run=runs[0])) == [False]  # the least recently used
    assert _tdch_kept(cache, _tdch_key(0, run=runs[0]), _tdch_key(0, run=runs[4])) == [True] * 2
    assert all(_tdch_kept(cache, *(_tdch_key(at, run=r) for r in runs[1:4] for at in range(8))))


def test_a_still_is_answered_for_15_minutes_from_its_put_at_most() -> None:
    clock = _TdchClock()
    cache = DecodedCache(now=clock)
    cache.put(_tdch_key(0), _tdch_still(0))

    clock.now = DECODED_CACHE_TTL_S - 0.5
    assert cache.get(_tdch_key(0)) is not None  # a read does not lengthen its life
    clock.now = DECODED_CACHE_TTL_S
    assert cache.get(_tdch_key(0)) is None
    clock.now = 0.0
    assert cache.get(_tdch_key(0)) is None  # gone, not hidden


def test_an_expired_still_gives_its_room_back_before_a_live_one_is_evicted() -> None:
    clock = _TdchClock()
    cache = DecodedCache(now=clock)
    runs = [uuid.UUID(int=200 + n) for n in range(5)]
    for at in range(8):
        cache.put(_tdch_key(at, run=runs[0]), _tdch_still(at, _TDCH_MIB_JPEG))
    clock.now = 1.0
    for run in runs[1:4]:
        for at in range(8):
            cache.put(_tdch_key(at, run=run), _tdch_still(at, _TDCH_MIB_JPEG))
    clock.now = DECODED_CACHE_TTL_S - 1
    assert all(_tdch_kept(cache, *(_tdch_key(at, run=runs[0]) for at in range(8))))  # now newest
    clock.now = DECODED_CACHE_TTL_S + 0.5  # the first run's stills expired, the others not

    cache.put(_tdch_key(0, run=runs[4]), _tdch_still(0, _TDCH_MIB_JPEG))

    assert all(_tdch_kept(cache, *(_tdch_key(at, run=r) for r in runs[1:5] for at in range(8)
                                   if r != runs[4] or at == 0)))  # fmt: skip


def test_clear_empties_every_run() -> None:
    cache = DecodedCache()
    cache.put(_tdch_key(0), _tdch_still(0))
    cache.put(_tdch_key(0, run=_TDCH_OTHER_RUN), _tdch_still(0))

    cache.clear()

    assert _tdch_kept(cache, _tdch_key(0), _tdch_key(0, run=_TDCH_OTHER_RUN)) == [False, False]
    cache.put(_tdch_key(1), _tdch_still(1))
    assert cache.get(_tdch_key(1)) is not None


# --- the cached decoder -------------------------------------------------------------------------


async def test_only_the_uncached_times_reach_the_inner_decoder_answered_in_time_order() -> None:
    cache, inner = DecodedCache(), _TdchDecoder()
    kept = _tdch_still(2_000)
    cache.put(_tdch_key(2_000), kept)
    request = _tdch_request(1_000, 2_000, 3_000)

    answer = await CachedDecoder(inner, cache).decode(request)

    (asked,) = inner.asked
    assert asked.want_us == (1_000, 3_000)
    assert (asked.scope, asked.units) == (request.scope, request.units)
    assert (asked.max_width, asked.max_height) == (request.max_width, request.max_height)
    assert isinstance(answer, tuple) and [s.at_us for s in answer] == [1_000, 2_000, 3_000]
    assert answer[1] is kept
    assert cache.get(_tdch_key(1_000)) is answer[0] and cache.get(_tdch_key(3_000)) is answer[2]


async def test_a_second_request_at_the_same_times_never_reaches_the_inner_decoder() -> None:
    cache, inner = DecodedCache(), _TdchDecoder()
    decoder = CachedDecoder(inner, cache)
    first = await decoder.decode(_tdch_request(1_000, 2_000, 3_000))

    again = await decoder.decode(_tdch_request(1_000, 2_000, 3_000))

    assert len(inner.asked) == 1 and again == first


async def test_another_viewer_s_request_is_decoded_for_them_never_answered_from_the_first() -> None:
    cache, inner = DecodedCache(), _TdchDecoder()
    decoder = CachedDecoder(inner, cache)
    await decoder.decode(_tdch_request(1_000))

    await decoder.decode(_tdch_request(1_000, viewer=_TDCH_TEAMMATE))

    assert [a.scope.viewer_id for a in inner.asked] == [_TDCH_VIEWER, _TDCH_TEAMMATE]
    assert inner.asked[1].want_us == (1_000,)


async def test_an_inner_refusal_is_answered_and_nothing_is_put() -> None:
    cache, inner = DecodedCache(), _TdchDecoder(answer=DecodeRefusal("timed_out"))

    answer = await CachedDecoder(inner, cache).decode(_tdch_request(1_000, 2_000))

    assert answer == DecodeRefusal("timed_out")
    assert _tdch_kept(cache, _tdch_key(1_000), _tdch_key(2_000)) == [False, False]


async def test_a_still_for_a_time_not_asked_is_neither_put_nor_answered() -> None:
    stray = (_tdch_still(1_000), _tdch_still(9_999))
    cache, inner = DecodedCache(), _TdchDecoder(answer=stray)

    answer = await CachedDecoder(inner, cache).decode(_tdch_request(1_000, 2_000))

    assert isinstance(answer, tuple) and [s.at_us for s in answer] == [1_000]
    assert _tdch_kept(cache, _tdch_key(1_000), _tdch_key(9_999)) == [True, False]


async def test_an_inner_decoder_that_raises_is_a_failed_answer_never_a_raise() -> None:
    cache, inner = DecodedCache(), _TdchDecoder(fail=True)

    answer = await CachedDecoder(inner, cache).decode(_tdch_request(1_000))

    assert answer == DecodeRefusal("failed")
    assert cache.get(_tdch_key(1_000)) is None


# --- the log lines carry their context in their message -----------------------------------------


def _tdch_said(caplog: pytest.LogCaptureFixture, words: str) -> list[str]:
    """The messages of the lines of `words`, as the app's one console sink writes them."""
    sink = _ConsoleFormatter()
    lines = [r for r in caplog.records if r.getMessage().partition(":")[0] == words]
    return [str(json.loads(sink.format(r))["message"]) for r in lines]


async def test_the_decoded_line_names_its_run_and_counts_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=decoded_cache.__name__)
    cache, inner = DecodedCache(), _TdchDecoder()
    cache.put(_tdch_key(2_000), _tdch_still(2_000))

    await CachedDecoder(inner, cache).decode(_tdch_request(1_000, 2_000, 3_000))

    said = f"decoded stills: run={_TDCH_RUN} cached=1 decoded=2"
    assert _tdch_said(caplog, "decoded stills") == [said]


async def test_the_failed_line_names_its_run_and_error_type_through_the_sink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger=decoded_cache.__name__)

    await CachedDecoder(_TdchDecoder(fail=True), DecodedCache()).decode(_tdch_request(1_000))

    said = f"decoded stills failed: run={_TDCH_RUN} error=RuntimeError"
    assert _tdch_said(caplog, "decoded stills failed") == [said]
    assert "breaks its contract" not in caplog.text
