"""SOLUSDEV-330 P4 (the orchestrator's fix after security reviews of `da4dda90` and `0975f120`):
an export's claim is refreshed by each chunk and lapses only when not refreshed for its hold, so
a stream its client left never holds a slot for good while a flowing one keeps it; a stream
whose claim lapsed stops at its next chunk; a release frees only its own claim. From P4 review
round 1 (S3.1) a lapse also closes the stream's file, once, so a stalled stream never keeps its
temporary file past its claim. No database."""

from __future__ import annotations

import io
import tempfile
import uuid
from functools import partial

import pytest
from solus_api.core.errors import APIError
from solus_api.livebench.runs.run_file_routes import EXPORT_HOLD_SECONDS, _rf_stream, _RfExports


class _TfeClock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _tfe_busy(exports: _RfExports, user: uuid.UUID) -> bool:
    try:
        exports.claim(user)
    except APIError as exc:
        assert (exc.status_code, exc.code) == (409, "export_busy")
        return True
    return False


def test_a_claim_never_released_lapses_after_its_hold() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    exports.claim(user)  # its stream was left before its body ran: no release
    assert _tfe_busy(exports, user)
    clock.now += EXPORT_HOLD_SECONDS - 1
    assert _tfe_busy(exports, user)
    clock.now += 1
    assert not _tfe_busy(exports, user)  # the old claim lapsed


def test_a_late_release_does_not_free_a_newer_claim() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    old = exports.claim(user)
    clock.now += EXPORT_HOLD_SECONDS
    exports.claim(user)
    exports.release(user, old)  # the first stream's cleanup runs late
    assert _tfe_busy(exports, user)  # the newer claim still holds


def test_lapsed_claims_free_the_process_limit() -> None:
    clock = _TfeClock()
    exports = _RfExports(2, clock=clock)
    exports.claim(uuid.uuid4())
    exports.claim(uuid.uuid4())
    assert _tfe_busy(exports, uuid.uuid4())
    clock.now += EXPORT_HOLD_SECONDS
    assert not _tfe_busy(exports, uuid.uuid4())


def test_a_release_frees_its_own_claim_at_once() -> None:
    exports = _RfExports(4, clock=_TfeClock())
    user = uuid.uuid4()
    token = exports.claim(user)
    exports.release(user, token)
    assert not _tfe_busy(exports, user)


def test_a_flowing_stream_keeps_its_claim_past_the_hold() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    token = exports.claim(user)
    for _ in range(3):  # a chunk every half hold: each refreshes the claim
        clock.now += EXPORT_HOLD_SECONDS / 2
        assert exports.touch(user, token)
    assert _tfe_busy(exports, user)  # no second export while the first one flows


def test_a_stalled_stream_finds_its_claim_lapsed_and_a_newer_one_is_not_its_own() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    old = exports.claim(user)
    clock.now += EXPORT_HOLD_SECONDS
    assert not exports.touch(user, old)  # it stalled past the hold
    new = exports.claim(user)
    assert not exports.touch(user, old) and exports.touch(user, new)


async def test_a_stream_stops_at_its_next_chunk_once_its_claim_lapsed() -> None:
    chunks = iter([True, True, False])
    released: list[bool] = []
    body = io.BytesIO(b"x" * (3 * 1024 * 1024 + 1))
    sent = [
        chunk
        async for chunk in _rf_stream(body, lambda: released.append(True), lambda: next(chunks))
    ]
    assert len(sent) == 2  # the third chunk is never read
    assert body.closed and released == [True]


@pytest.mark.parametrize("released", [False, True])
def test_a_second_release_is_harmless(released: bool) -> None:
    exports = _RfExports(4, clock=_TfeClock())
    user = uuid.uuid4()
    token = exports.claim(user)
    exports.release(user, token)
    if released:
        exports.release(user, token)
    assert not _tfe_busy(exports, user)


# ------------------------------------------------------------------ a lapse closes its file (S3.1)


class _TfeFile:
    """What a claim closes when it lapses: counts its calls."""

    def __init__(self, fails: bool = False) -> None:
        self.calls = 0
        self.fails = fails

    def close(self) -> None:
        self.calls += 1
        if self.fails:
            raise OSError("the disk went away")


def test_a_lapsed_claim_closes_its_file_once_when_the_next_claim_prunes_it() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user, other = uuid.uuid4(), uuid.uuid4()
    file = _TfeFile()
    assert exports.attach(user, exports.claim(user), file.close)
    clock.now += EXPORT_HOLD_SECONDS

    assert not _tfe_busy(exports, user)  # the person's next export is allowed
    assert file.calls == 1
    clock.now += EXPORT_HOLD_SECONDS
    exports.claim(other)  # a later prune finds nothing of the old claim to close again
    assert file.calls == 1


def test_a_claim_refreshed_before_its_hold_keeps_its_file_open() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    file = _TfeFile()
    token = exports.claim(user)
    exports.attach(user, token, file.close)
    clock.now += EXPORT_HOLD_SECONDS - 1
    assert exports.touch(user, token)
    clock.now += EXPORT_HOLD_SECONDS - 1

    assert _tfe_busy(exports, user)
    assert file.calls == 0
    exports.release(user, token)  # the stream's own end closes the file, never the claim
    assert file.calls == 0


def test_a_touch_after_the_hold_closes_the_file_once() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    file = _TfeFile()
    token = exports.claim(user)
    exports.attach(user, token, file.close)
    clock.now += EXPORT_HOLD_SECONDS

    assert not exports.touch(user, token)
    assert not exports.touch(user, token)
    assert not _tfe_busy(exports, user)
    assert file.calls == 1


def test_a_file_attached_to_a_claim_no_longer_held_is_closed_at_once() -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    file = _TfeFile()
    token = exports.claim(user)
    clock.now += EXPORT_HOLD_SECONDS

    assert not exports.attach(user, token, file.close)
    assert file.calls == 1


def test_a_close_that_fails_is_logged_and_never_refuses_the_next_claim(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    exports.attach(user, exports.claim(user), _TfeFile(fails=True).close)
    clock.now += EXPORT_HOLD_SECONDS

    assert not _tfe_busy(exports, user)
    assert "run export file close failed" in caplog.text and "OSError" in caplog.text


async def test_a_stalled_exports_file_is_closed_when_its_claim_lapses() -> None:
    """A client that stops reading leaves the stream suspended at its `yield`: the person's next
    claim prunes the lapsed one and closes the spooled file, and the old stream, resumed, ends
    without a byte more and frees nothing of the new claim."""
    clock = _TfeClock()
    exports = _RfExports(4, clock=clock)
    user = uuid.uuid4()
    out = tempfile.SpooledTemporaryFile(max_size=1024)  # noqa: SIM115 — the stream closes it
    out.write(b"x" * (3 * 1024 * 1024))
    out.seek(0)
    token = exports.claim(user)
    exports.attach(user, token, out.close)
    stream = _rf_stream(
        out, partial(exports.release, user, token), partial(exports.touch, user, token)
    )
    assert await anext(stream)  # one chunk sent, then the client stalls

    clock.now += EXPORT_HOLD_SECONDS
    newer = exports.claim(user)

    assert out.closed
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert exports.touch(user, newer)  # the old stream's end released nothing of the new claim
