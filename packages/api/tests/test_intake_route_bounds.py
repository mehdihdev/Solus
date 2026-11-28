"""SOLUSDEV-330 P6-15: the upload's bounds, in the order of P6 spec 1.5: the length header, the
body counted while it is read, the magic before the second chunk, one reservation a person, the
process's queue, the byte budgets and their refunds, the project cap, the spool and its disk."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, BinaryIO, Final

import pytest
from conftest import add_member, bearer, me
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from solus_api.core.config import REPO_ROOT, Settings
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings import intake_route
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.recording_types import PROJECT_RECORDING_CAP
from solus_api.main import create_app
from solus_api.models import Domain, GraphEntity
from solus_api.services import artifacts as artifact_service
from solus_api.services import upload_budget
from sqlalchemy.ext.asyncio import AsyncEngine
from test_in_graph import _Team, _team
from test_intake_route import _TIR_MCAP, _tir_consent, _tir_events, _tir_hold, _tir_post, _tir_spool

_TIRB_CHUNK = it.IMPORT_READ_CHUNK_BYTES
_TIRB_MIB = 1024 * 1024
_TIRB_GOOD = it.MCAP_MAGIC + bytes(it.IMPORT_MIN_BYTES)
_TIRB_SPAN_S = 30.0


class _TirbBody:
    """A body of `total` bytes in 64 KiB chunks, `head` first; it counts what the server pulled
    and, with `pause`, waits after its first chunk until the test lets it go on."""

    def __init__(self, head: bytes, total: int, *, pause: asyncio.Event | None = None) -> None:
        self.head, self.total, self.pause = head, total, pause
        self.sent = self.chunks = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self.sent < self.total:
            size = min(_TIRB_CHUNK, self.total - self.sent)
            chunk = (self.head + bytes(size))[:size] if self.sent == 0 else bytes(size)
            self.sent += size
            self.chunks += 1
            yield chunk
            if self.pause is not None and self.chunks == 1:
                await self.pause.wait()


class _TirbTrickle:
    """A body that sends `head`, then one byte every `gap` seconds, for ever."""

    def __init__(self, head: bytes, gap: float) -> None:
        self.head, self.gap, self.sent = head, gap, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.sent += len(self.head)
        yield self.head
        while True:
            await asyncio.sleep(self.gap)
            self.sent += 1
            yield b"\x00"


class _TirbClock:
    """The `time` module with its wall clock moved on by `by` seconds (the budgets' windows)."""

    def __init__(self) -> None:
        self.by = 0.0

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)

    def time(self) -> float:
        return time.time() + self.by


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"bench_recording_import_spool_dir": tmp_path / "imports"})


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    made = await _team(client, alice_headers, bob_headers)
    for headers in (alice_headers, bob_headers):
        await _tir_consent(client, headers)
    return made


@pytest.fixture(autouse=True)
async def _tirb_held(app: FastAPI) -> AsyncIterator[None]:
    held = _tir_hold(app)
    yield
    await held.aclose()


async def _tirb_members(
    client: AsyncClient, team: _Team, owner: dict[str, str], count: int
) -> list[dict[str, str]]:
    """`count` more members of the team, each consenting to data collection."""
    made = []
    for index in range(count):
        email = f"member{index}@example.com"
        headers = bearer(f"00000000-0000-0000-0000-0000000c{index:04d}", email)
        await me(client, headers)
        await add_member(client, owner, headers, {"email": email}, team.team)
        await _tir_consent(client, headers)
        made.append(headers)
    return made


async def _tirb_spent(app: FastAPI, team: _Team) -> int:
    budget = app.state.recording_import_byte_limiter
    spent: int = await budget.bump(team.team, 0)
    return spent


async def _tirb_clean(
    app: FastAPI, client: AsyncClient, team: _Team, headers: dict[str, str]
) -> None:
    """No `.part` is left, and the person's reservation is free again."""
    spool = _tir_spool(app)
    left = [name for name in os.listdir(spool) if name.endswith(".part")] if spool.exists() else []
    assert left == []
    again = await _tir_post(client, team, headers, _TIRB_GOOD)
    assert again.status_code == 202, again.text


def _tirb_code(answer: Any) -> tuple[int, str]:
    return answer.status_code, answer.json()["error"]["code"]


async def _tirb_until(predicate: Any) -> None:
    async with asyncio.timeout(_TIRB_SPAN_S):
        while not predicate():
            await asyncio.sleep(0.01)


# ── the length header ─────────────────────────────────────────────────────────────────────────


async def test_no_content_length_is_411(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    body = _TirbBody(_TIRB_GOOD, 2 * _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body)
    assert _tirb_code(answer) == (411, "length_required") and body.sent == 0


#: C9: the header is read as ASCII digits of at most 19 characters. A digit that is no ASCII digit
#: (`\xb2`, a superscript two, is one to `str.isdigit` and none to `int`) and a number too long
#: for `int()` never reach it.
_TIRB_NO_LENGTHS: Final[tuple[tuple[bytes, tuple[int, str]], ...]] = (
    (b"abc", (411, "length_required")),
    (b"-64", (411, "length_required")),
    (b"\xb2", (411, "length_required")),
    (b"6\xb24", (411, "length_required")),
    (b"9" * 20, (413, "payload_too_large")),
    (b"9" * 5000, (413, "payload_too_large")),
)


@pytest.mark.parametrize(("declared", "refusal"), _TIRB_NO_LENGTHS)
async def test_a_length_that_is_no_plain_number_is_refused_before_any_byte_is_read(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str], declared: bytes,
    refusal: tuple[int, str],
) -> None:  # fmt: skip
    body = _TirbBody(_TIRB_GOOD, 64)
    # all bytes: a header that is no ASCII text cannot be sent as `str`
    sent = {**alice_headers, "content-type": "application/octet-stream"}
    headers = {name.encode(): value.encode() for name, value in sent.items()}
    answer = await client.post(
        team.url("bench", "recordings"), params={"name": "run.mcap"},
        content=body, headers={**headers, b"content-length": declared},
    )  # fmt: skip
    assert _tirb_code(answer) == refusal and body.sent == 0


async def test_63_bytes_is_422(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    answer = await _tir_post(client, team, alice_headers, _TIRB_GOOD[: it.IMPORT_MIN_BYTES - 1])
    assert _tirb_code(answer) == (422, "validation_error")


async def test_a_declared_length_past_512_mib_is_413_before_any_byte_is_read(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    body = _TirbBody(_TIRB_GOOD, 4 * _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=it.IMPORT_MAX_BYTES + 1)
    assert _tirb_code(answer) == (413, "payload_too_large") and body.sent == 0
    assert await _tirb_spent(app, team) == 0


async def test_a_body_longer_than_declared_stops_one_chunk_past_it_and_is_413(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    declared = 2 * _TIRB_CHUNK
    body = _TirbBody(_TIRB_GOOD, 16 * _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=declared)
    assert _tirb_code(answer) == (413, "payload_too_large")
    assert body.sent <= declared + _TIRB_CHUNK
    assert await _tir_events(app, "bench.recording_import_refused") == [{"reason": "too_large"}]
    await _tirb_clean(app, client, team, alice_headers)


async def test_a_body_shorter_than_declared_is_400_short_body(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=2 * _TIRB_CHUNK)
    assert _tirb_code(answer) == (400, "short_body")
    assert await _tirb_spent(app, team) == _TIRB_CHUNK  # what arrived; the rest refunded
    await _tirb_clean(app, client, team, alice_headers)


# ── C10: the body's deadline, the refund's window, a cancellation while the budgets are spent ──


@pytest.mark.parametrize("sender", ["stalls", "trickles"])
async def test_a_body_past_its_idle_or_wall_bound_is_400_short_body_with_its_slot_free(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, sender: str,
) -> None:  # fmt: skip
    """C10: a body has an idle bound (the longest wait for its next chunk) and a wall bound (its
    whole reading). Past either it ends `short_body`: the bytes that never arrived are given back,
    no file is left and the person's reservation is free."""
    length = 2 * _TIRB_CHUNK
    monkeypatch.setattr(it, "IMPORT_BODY_IDLE_SECONDS", 0.2 if sender == "stalls" else 5.0)
    monkeypatch.setattr(it, "IMPORT_BODY_WALL_SECONDS", 5.0 if sender == "stalls" else 0.3)
    pause = asyncio.Event()
    stalling, trickling = _TirbBody(_TIRB_GOOD, length, pause=pause), _TirbTrickle(_TIRB_GOOD, 0.02)
    try:
        async with asyncio.timeout(10.0):
            answer = await _tir_post(
                client, team, alice_headers, stalling if sender == "stalls" else trickling,
                length=length,
            )  # fmt: skip
    finally:
        pause.set()
    assert _tirb_code(answer) == (400, "short_body")
    assert 0 < await _tirb_spent(app, team) < length  # what arrived; the rest is given back
    await _tirb_clean(app, client, team, alice_headers)


async def test_bytes_are_given_back_to_the_hour_they_were_spent_in(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """C10: a body that ends early after the hour turned gives nothing back to the new hour: its
    counts stay at zero, never below (a refund into another hour is allowance nobody paid for)."""
    clock = _TirbClock()
    monkeypatch.setattr(upload_budget, "time", clock)
    monkeypatch.setattr(artifact_service, "time", clock)
    pause = asyncio.Event()
    body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK, pause=pause)
    upload = asyncio.create_task(
        _tir_post(client, team, alice_headers, body, length=2 * _TIRB_CHUNK)
    )
    try:
        await _tirb_until(lambda: body.chunks == 1)
        assert await _tirb_spent(app, team) == 2 * _TIRB_CHUNK
        clock.by = 3600.0
    finally:
        pause.set()
        answer = await upload
    assert _tirb_code(answer) == (400, "short_body")
    person = app.state.recording_import_user_byte_limiter
    assert (await _tirb_spent(app, team), await person.bump(str(team.alice_id), 0)) == (0, 0)


async def test_a_request_cancelled_while_its_budgets_are_spent_gets_all_of_it_back(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """C10: the team's budget is charged, then the person's. A request cancelled between the two
    is still given back everything it was charged, and reads no byte."""
    person = app.state.recording_import_user_byte_limiter
    real, reached, go_on = person.bump, asyncio.Event(), asyncio.Event()

    async def held(key: str, amount: int = 1, *, window: int | None = None) -> int:
        if amount > 0:
            reached.set()
            await go_on.wait()
        return int(await real(key, amount, window=window))

    monkeypatch.setattr(person, "bump", held)
    body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK)
    upload = asyncio.create_task(_tir_post(client, team, alice_headers, body, length=_TIRB_CHUNK))
    try:
        async with asyncio.timeout(_TIRB_SPAN_S):
            await reached.wait()
        upload.cancel()
        await asyncio.sleep(0)
    finally:
        go_on.set()
    with contextlib.suppress(asyncio.CancelledError):
        await upload
    assert (await _tirb_spent(app, team), await real(str(team.alice_id), 0)) == (0, 0)
    assert body.sent == 0


@pytest.mark.parametrize("turn", ["charge", "refund"])
async def test_each_budget_is_given_back_in_the_hour_it_was_itself_charged_in(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, turn: str,
) -> None:  # fmt: skip
    """The hour turns between the two budgets' bumps (a slow shared counter): `charge` while the
    team's charge is made, so the person is charged in the new hour; `refund` while the team's
    refund is made. Each budget is refunded exactly when its own charge's hour is still the
    current one: never into a later hour, never skipped inside the same one."""
    clock = _TirbClock()
    monkeypatch.setattr(upload_budget, "time", clock)
    monkeypatch.setattr(artifact_service, "time", clock)
    hour = int(clock.time()) // 3600
    bumps: list[tuple[str, int, int]] = []

    def watched(word: str, budget: upload_budget.UploadBudget) -> Any:
        real = budget.bump

        async def bump(key: str, amount: int = 1, *, window: int | None = None) -> int:
            lands = budget.window() if window is None else window  # the hour this bump lands in
            bumps.append((word, amount, lands - hour))
            total = int(await real(key, amount, window=window))
            if word == "team" and (amount > 0) == (turn == "charge"):
                clock.by = 3600.0  # the hour turns while this bump waits on the counter
            return total

        return bump

    for word, name in (("team", "recording_import_byte_limiter"),
                       ("person", "recording_import_user_byte_limiter")):  # fmt: skip
        budget = getattr(app.state, name)
        monkeypatch.setattr(budget, "bump", watched(word, budget))
    body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=2 * _TIRB_CHUNK)
    assert _tirb_code(answer) == (400, "short_body")
    charged = [("team", 2 * _TIRB_CHUNK, 0), ("person", 2 * _TIRB_CHUNK, int(turn == "charge"))]
    refunds = [("person", -_TIRB_CHUNK, 1)] if turn == "charge" else [("team", -_TIRB_CHUNK, 0)]
    assert bumps == charged + refunds


# ── what the body is ──────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "head",
    [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        b"PK\x03\x04\x14\x00\x00\x00\x08\x00",
        b"notes.txt\x00\x00\x00\x00\x00\x00\x00",
        b"\x7fELF\x02\x01\x01\x00",
        b"",
    ],
    ids=["png", "zip", "tar", "elf", "zeros"],
)
async def test_a_file_that_is_no_recording_is_415_with_at_most_one_chunk_read(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str], head: bytes
) -> None:
    total = it.IMPORT_MIN_BYTES if head == b"" else 8 * _TIRB_CHUNK
    body = _TirbBody(head, total)
    answer = await _tir_post(client, team, alice_headers, body, length=total)
    assert _tirb_code(answer) == (415, "not_a_recording") and body.chunks <= 1
    assert await _tirb_spent(app, team) == min(total, _TIRB_CHUNK)
    await _tirb_clean(app, client, team, alice_headers)


async def test_multipart_form_data_is_415(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    answer = await _tir_post(
        client, team, alice_headers, _TIRB_GOOD, content_type="multipart/form-data; boundary=x"
    )
    assert _tirb_code(answer) == (415, "unsupported_media_type")


@pytest.mark.parametrize(
    "name",
    ["a/b.mcap", "a\\b.mcap", "a\x00b.mcap", "a\nb.mcap", ".hidden.mcap", "x" * 256],
    ids=["slash", "backslash", "nul", "newline", "leading_dot", "256_characters"],
)
async def test_a_name_that_is_no_file_name_is_422(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str], name: str
) -> None:
    answer = await _tir_post(client, team, alice_headers, _TIRB_GOOD, name=name)
    assert _tirb_code(answer) == (422, "validation_error")


# ── one reservation a person, a queue a process ───────────────────────────────────────────────


async def test_a_second_upload_while_one_is_queued_is_409_and_emits_its_budget(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    first = await _tir_post(client, team, alice_headers, _TIRB_GOOD)
    assert first.status_code == 202, first.text
    second = await _tir_post(client, team, alice_headers, _TIRB_GOOD)
    assert _tirb_code(second) == (409, "import_in_flight")
    hits = await _tir_events(app, "rate_limit.exceeded")
    assert hits == [{"budget": "recording_import_in_flight", "retry_after_seconds": 60}]


async def test_a_concurrent_second_upload_mid_body_is_409_and_reads_no_byte(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    pause = asyncio.Event()
    first_body = _TirbBody(_TIRB_GOOD, 2 * _TIRB_CHUNK, pause=pause)
    first = asyncio.create_task(
        _tir_post(client, team, alice_headers, first_body, length=2 * _TIRB_CHUNK)
    )
    try:
        await _tirb_until(lambda: first_body.chunks == 1)
        second_body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK)
        second = await _tir_post(client, team, alice_headers, second_body, length=_TIRB_CHUNK)
        assert _tirb_code(second) == (409, "import_in_flight") and second_body.sent == 0
    finally:
        pause.set()
        answer = await first
    assert answer.status_code == 202, answer.text


async def test_a_fifth_upload_while_four_people_are_mid_body_is_429_and_emits_its_budget(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    people = await _tirb_members(client, team, alice_headers, it.IMPORT_QUEUE_MAX + 1)
    pause = asyncio.Event()
    bodies = [
        _TirbBody(_TIRB_GOOD, 2 * _TIRB_CHUNK, pause=pause) for _ in range(it.IMPORT_QUEUE_MAX)
    ]
    posts = [
        asyncio.create_task(_tir_post(client, team, headers, body, length=2 * _TIRB_CHUNK))
        for headers, body in zip(people, bodies, strict=False)
    ]
    try:
        await _tirb_until(lambda: all(body.chunks == 1 for body in bodies))
        fifth = await _tir_post(client, team, people[-1], _TIRB_GOOD)
        assert _tirb_code(fifth) == (429, "rate_limited") and fifth.headers["retry-after"] == "60"
    finally:
        pause.set()
        await asyncio.gather(*posts)
    hits = await _tir_events(app, "rate_limit.exceeded")
    assert hits == [{"budget": "recording_import_queue", "retry_after_seconds": 60}]


# ── the byte budgets and their refunds ────────────────────────────────────────────────────────


async def test_the_team_byte_budget_refuses_before_reading_and_a_refused_bump_spends_nothing(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(
        app.state.settings, "bench_recording_import_bytes_per_hour_per_team", _TIRB_MIB
    )
    body = _TirbBody(_TIRB_GOOD, 2 * _TIRB_MIB)
    answer = await _tir_post(client, team, alice_headers, body, length=2 * _TIRB_MIB)
    assert _tirb_code(answer) == (429, "rate_limited") and answer.headers["retry-after"] == "3600"
    assert body.sent == 0 and await _tirb_spent(app, team) == 0
    user_spent = await app.state.recording_import_user_byte_limiter.bump(team.alice["id"], 0)
    assert user_spent == 0
    hits = await _tir_events(app, "rate_limit.exceeded")
    assert hits == [{"budget": "recording_import_bytes", "retry_after_seconds": 3600}]
    await _tirb_clean(app, client, team, alice_headers)


async def test_the_per_person_budget_refuses_one_person_and_not_a_teammate(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    bob_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(
        app.state.settings, "bench_recording_import_bytes_per_hour_per_user", _TIRB_MIB
    )
    alice_body = _TirbBody(_TIRB_GOOD, _TIRB_MIB + _TIRB_CHUNK)
    alice = await _tir_post(client, team, alice_headers, alice_body, length=alice_body.total)
    assert _tirb_code(alice) == (429, "rate_limited") and alice_body.sent == 0
    hits = await _tir_events(app, "rate_limit.exceeded")
    assert hits == [{"budget": "recording_import_bytes_user", "retry_after_seconds": 3600}]
    assert await _tirb_spent(app, team) == 0
    bob = await _tir_post(
        client, team, bob_headers, _TirbBody(_TIRB_GOOD, _TIRB_MIB), length=_TIRB_MIB
    )
    assert bob.status_code == 202, bob.text
    assert await _tirb_spent(app, team) == _TIRB_MIB


async def test_uploads_refused_at_their_magic_spend_one_chunk_so_a_valid_one_still_passes(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    png = b"\x89PNG\r\n\x1a\n"
    for _ in range(4):
        body = _TirbBody(png, it.IMPORT_MAX_BYTES)
        answer = await _tir_post(client, team, alice_headers, body, length=it.IMPORT_MAX_BYTES)
        assert _tirb_code(answer) == (415, "not_a_recording") and body.chunks == 1
    assert await _tirb_spent(app, team) == 4 * _TIRB_CHUNK
    valid = await _tir_post(client, team, alice_headers, _TIR_MCAP.read_bytes())
    assert valid.status_code == 202, valid.text


# ── the project cap, the spool and its disk, the environment ──────────────────────────────────


async def test_a_project_at_its_cap_is_409_and_spends_no_budget(
    app: FastAPI, engine: AsyncEngine, client: AsyncClient, team: _Team,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    async with app.state.sessionmaker() as db:
        db.add(
            GraphEntity(
                project_id=team.project_id, kind=run_store.RUN_KIND, domain=Domain.PROJECT,
                origin="system", name="A full project's run",
                attrs={"recording": {"bytes": PROJECT_RECORDING_CAP}},
            )
        )  # fmt: skip
        await db.commit()
    body = _TirbBody(_TIRB_GOOD, _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=_TIRB_CHUNK)
    assert _tirb_code(answer) == (409, "project_cap") and body.sent == 0
    assert await _tirb_spent(app, team) == 0
    assert await _tir_events(app, "bench.recording_import_refused") == [{"reason": "project_cap"}]


async def test_a_spool_inside_the_repository_is_503(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    inside = REPO_ROOT / f".recording-import-spool-{uuid.uuid4().hex}"
    monkeypatch.setattr(app.state.settings, "bench_recording_import_spool_dir", inside)
    try:
        answer = await _tir_post(client, team, alice_headers, _TIRB_GOOD)
        assert _tirb_code(answer) == (503, "source_unavailable")
        assert not inside.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            inside.rmdir()


async def test_free_space_below_the_ask_is_507_and_at_the_ask_is_accepted(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    ask = len(_TIRB_GOOD) + it.CHILD_OUTPUT_MAX_BYTES + 64 * _TIRB_MIB
    free = [ask - 1]

    def usage(_: Any) -> Any:
        return type("Usage", (), {"total": ask * 2, "used": ask * 2 - free[0], "free": free[0]})()

    monkeypatch.setattr("shutil.disk_usage", usage)
    low = await _tir_post(client, team, alice_headers, _TIRB_GOOD)
    assert _tirb_code(low) == (507, "insufficient_storage")
    free[0] = ask
    await _tirb_clean(app, client, team, alice_headers)


async def test_a_full_disk_mid_body_is_507(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    real, writes = intake_route._ir_write, [0]

    def full(stream: BinaryIO, chunk: bytes) -> None:
        writes[0] += 1
        if writes[0] == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(stream, chunk)

    monkeypatch.setattr(intake_route, "_ir_write", full)
    body = _TirbBody(_TIRB_GOOD, 3 * _TIRB_CHUNK)
    answer = await _tir_post(client, team, alice_headers, body, length=body.total)
    assert _tirb_code(answer) == (507, "insufficient_storage")
    monkeypatch.setattr(intake_route, "_ir_write", real)
    await _tirb_clean(app, client, team, alice_headers)


@pytest.mark.parametrize("app_env", ["staging", "production"])
async def test_an_api_that_is_not_dev_is_503(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, app_env: str,
) -> None:  # fmt: skip
    monkeypatch.setattr(app.state.settings, "app_env", app_env)
    answer = await _tir_post(client, team, alice_headers, _TIRB_GOOD)
    assert _tirb_code(answer) == (503, "source_unavailable")


async def test_a_cancelled_request_removes_its_part_and_releases_its_reservation(
    app: FastAPI, client: AsyncClient, team: _Team, alice_headers: dict[str, str]
) -> None:
    pause = asyncio.Event()
    body = _TirbBody(_TIRB_GOOD, 2 * _TIRB_CHUNK, pause=pause)
    post = asyncio.create_task(_tir_post(client, team, alice_headers, body, length=body.total))
    spool = _tir_spool(app)

    def first_chunk_written() -> bool:
        """The `.part` file exists from its open, before a byte is counted: wait for the chunk."""
        names = os.listdir(spool) if spool.exists() else []
        parts = [spool / name for name in names if name.endswith(".part")]
        return any(part.stat().st_size >= _TIRB_CHUNK for part in parts)

    await _tirb_until(first_chunk_written)
    post.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await post
    assert await _tirb_spent(app, team) == _TIRB_CHUNK
    await _tirb_clean(app, client, team, alice_headers)


async def test_a_429_from_the_rate_limit_middleware_reaches_the_caller_as_rate_limited(
    settings: Settings, engine: AsyncEngine, team: _Team, alice_headers: dict[str, str]
) -> None:
    limited = create_app(
        settings=settings.model_copy(update={"write_rate_limit_per_minute": 1}), engine=engine
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=limited), base_url="http://test") as c:
            answers = [
                await _tir_post(c, team, alice_headers, _TIRB_GOOD, content_type="text/plain")
                for _ in range(2)
            ]
    finally:
        await limited.state.bench_recordings.aclose()
        await limited.state.write_ups.aclose()
        await limited.state.hardware_connections.aclose()
    assert _tirb_code(answers[0]) == (415, "unsupported_media_type")
    assert _tirb_code(answers[1]) == (429, "rate_limited")
