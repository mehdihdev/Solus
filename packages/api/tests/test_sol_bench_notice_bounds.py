"""SOLUSDEV-330 P2-07, review fixes: the bounds of the bench notice (docs/api/API-implementation.md
§11, "The bench notice").

- One person's share of each notice table is bounded (256 entries), so a person who fills theirs
  is refused alone; the size of a table (32,768) is only the memory backstop.
- `MessageCreate.surface` never accompanies a notice or a wake (docs/contracts/action-gate.md
  §Cards 4): the server refuses the body.
- A finding notice's own finding is the first one the turn's bench block lists.

The limit rules are tested on the module's own functions, with no database; the two route cases
use the fixture of `test_sol_bench_notice.py`.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.routers import sol_bench_notice
from solus_api.routers.sol import MessageCreate
from test_sol_bench_notice import (  # noqa: F401 — `bench` is a fixture
    _BN_CAPPED,
    _bn_live,
    _BnBench,
    bench,
)

_BNB_PROJECT = uuid.uuid4()
_BNB_TABLES = ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings")
_BNB_BENCH_NOTICE = {"kind": "bench", "event": "added", "ref": str(uuid.uuid4())}


@pytest.fixture
def notice_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The notice state, empty, on a clock the test moves (it starts at the start of an hour)."""
    now = [3_600_000.0]
    monkeypatch.setattr(sol_bench_notice, "_bn_now", lambda: now[0])
    monkeypatch.setattr(sol_bench_notice, "_bn_hour", lambda: int(now[0] // 3600))
    for table in _BNB_TABLES:
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    return now


def _bnb_ask(
    person: uuid.UUID,
    run: uuid.UUID | None = None,
    *,
    event: Any = "opened",
    project: uuid.UUID = _BNB_PROJECT,
) -> Any:
    """One checked notice about a run (a new one unless given), under limits no test reaches."""
    ident = run or uuid.uuid4()
    limits = sol_bench_notice._BnLimits(cap=6, ceiling=100_000, finding_debounce=15.0)
    return sol_bench_notice._BnAsk(person, project, event, ident, "run", ident, limits)


def _bnb_sizes() -> list[int]:
    return [len(getattr(sol_bench_notice, table).rows) for table in _BNB_TABLES]


def _bnb_held(person: uuid.UUID) -> list[int]:
    """How many entries of each table are counted as `person`'s."""
    return [getattr(sol_bench_notice, table).held.get(person, 0) for table in _BNB_TABLES]


def _bnb_owned(person: uuid.UUID) -> list[int]:
    """How many entries of each table really are `person`'s, read from the keys."""
    return [
        sum(1 for at in getattr(sol_bench_notice, table).rows if person in at)
        for table in _BNB_TABLES
    ]


def test_the_quota_is_256_a_person_and_the_table_bound_32768() -> None:
    assert sol_bench_notice._BN_PERSON_QUOTA == 256
    assert sol_bench_notice._BN_TABLE_CAP == 32_768


def test_a_person_at_their_quota_is_refused_alone_and_keeps_their_live_counters(
    notice_clock: list[float],
) -> None:
    """Alice opens 256 runs: each leaves a cap counter and a once entry of hers for 24 h. Her
    next new key is refused (`notice_capped`, no first-refusal event) and writes nothing;
    Bob's first notice passes; a key Alice already holds still counts. A day later her
    entries have run out, the counts beside the tables say so, and she has room again."""
    alice, bob = uuid.uuid4(), uuid.uuid4()
    asked = [_bnb_ask(alice) for _ in range(sol_bench_notice._BN_PERSON_QUOTA)]
    for ask in asked:
        assert sol_bench_notice._bn_claim(ask, claim=True).code is None
        notice_clock[0] += 3  # past the debounce window, so only the 24 h tables fill

    checked = sol_bench_notice._bn_claim(_bnb_ask(alice), claim=False)
    claimed = sol_bench_notice._bn_claim(_bnb_ask(alice), claim=True)

    assert (checked.code, checked.first) == ("notice_capped", False)
    assert claimed.code == "notice_capped"
    # Neither wrote an entry: 256 once entries, 256 cap counters and the hour's ceiling.
    assert _bnb_sizes() == _bnb_held(alice) == _bnb_owned(alice) == [0, 256, 256, 1]
    theirs = sol_bench_notice._bn_claim(_bnb_ask(bob), claim=True)
    again = sol_bench_notice._bn_claim(_bnb_ask(alice, asked[0].ident, event="added"), claim=True)
    assert (theirs.code, theirs.count) == (None, 1)
    assert (again.code, again.count) == (None, 2)

    notice_clock[0] += 25 * 3600
    later = sol_bench_notice._bn_claim(_bnb_ask(alice), claim=True)
    assert later.code is None
    assert _bnb_held(alice) == _bnb_owned(alice) == [1, 1, 1, 1]
    assert _bnb_held(bob) == _bnb_owned(bob) == [0, 0, 0, 0]
    assert all(not getattr(sol_bench_notice, table).held.get(bob) for table in _BNB_TABLES)


@pytest.mark.parametrize("table", _BNB_TABLES)
def test_each_table_holds_a_quota_of_one_persons_entries(
    table: str, notice_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whichever of the four tables a person's share is full in, their next new key is
    refused, and another person's is not."""
    monkeypatch.setattr(sol_bench_notice, "_BN_PERSON_QUOTA", 3)
    alice, bob, now = uuid.uuid4(), uuid.uuid4(), notice_clock[0]
    hour = int(now // 3600)
    count = sol_bench_notice._BnCount(1, now)
    entries: dict[str, Any] = {
        "_bn_windows": lambda: ((alice, _BNB_PROJECT, "run", uuid.uuid4(), "opened"), now + 60),
        "_bn_once": lambda: ((alice, "opened", uuid.uuid4()), now),
        "_bn_caps": lambda: (("person", alice, uuid.uuid4(), hour), count),
        "_bn_ceilings": lambda: ((alice, uuid.uuid4(), hour), count),
    }
    for _ in range(3):
        getattr(sol_bench_notice, table).put(*entries[table]())

    hers = sol_bench_notice._bn_claim(_bnb_ask(alice), claim=True)
    his = sol_bench_notice._bn_claim(_bnb_ask(bob), claim=True)

    assert (hers.code, his.code) == ("notice_capped", None)
    assert _bnb_held(alice) == _bnb_owned(alice)
    assert sum(_bnb_held(alice)) == 3 and _bnb_held(bob) == [1, 1, 1, 1]


def test_a_full_table_refuses_a_new_key_and_evicts_no_live_counter(
    notice_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The size bound is the backstop: with the cap table full of other people's live
    counters a new key is refused, whoever asks, and every counter there still counts."""
    monkeypatch.setattr(sol_bench_notice, "_BN_TABLE_CAP", 8)
    asked = [_bnb_ask(uuid.uuid4(), event="added") for _ in range(8)]
    for ask in asked:
        assert sol_bench_notice._bn_claim(ask, claim=True).code is None
    notice_clock[0] += 3

    refused = sol_bench_notice._bn_claim(_bnb_ask(uuid.uuid4(), event="added"), claim=True)
    live = sol_bench_notice._bn_claim(asked[0], claim=True)

    assert (refused.code, refused.first) == ("notice_capped", False)
    assert (live.code, live.count) == (None, 2)
    assert len(sol_bench_notice._bn_caps.rows) == 8


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"notice": _BNB_BENCH_NOTICE}, "a notice carries no"),
        ({"notice": {"kind": "device", "device_ref": "usb:port-1"}}, "a notice carries no"),
        ({"process_prompt": {"process_id": "p1", "prompt_seq": 0}}, "a wake carries no"),
    ],
)
def test_surface_never_accompanies_a_notice_or_a_wake(body: dict[str, Any], reason: str) -> None:
    """The contract's sentence (action-gate §Cards 4), held by the server: 422."""
    assert MessageCreate.model_validate(body).surface is None

    with pytest.raises(ValidationError) as refused:
        MessageCreate.model_validate({**body, "surface": "bench"})

    assert reason in str(refused.value) and "surface" in str(refused.value)


@pytest.mark.parametrize(
    "body",
    [
        {"content": "what is on the bench?"},
        {"answer": {"question_id": str(uuid.uuid4()), "choice": 0}},
        {"resume_confirmation_id": str(uuid.uuid4())},
    ],
)
def test_a_typed_turn_an_answer_and_a_resume_keep_their_surface(body: dict[str, Any]) -> None:
    assert MessageCreate.model_validate({**body, "surface": "bench"}).surface == "bench"


async def test_a_notice_sent_with_a_surface_is_422_and_spends_nothing(
    bench: _BnBench,  # noqa: F811 — the imported fixture
) -> None:
    answered = await bench.post("added", bench.arm.parts[0], surface="bench")

    assert answered.status_code == 422, answered.text
    assert answered.json()["error"]["code"] == "validation_error"
    assert bench.told.prompts == [] and await bench.turns() == []
    assert (await bench.post("added", bench.arm.parts[0])).status_code == 200


async def test_a_person_at_their_quota_gets_409_and_a_teammate_is_still_heard(
    bench: _BnBench,  # noqa: F811 — the imported fixture
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the route: Alice's third run is `409 notice_capped` and writes no turn; Bob's
    notice about it passes; no `bench.notice_capped` is stored for a quota refusal."""
    monkeypatch.setattr(sol_bench_notice, "_BN_PERSON_QUOTA", 2)
    runs = [("opened", await bench.run(f"pass {n}")) for n in range(3)]

    mine = await bench.many(runs[:2])
    refused = await bench.post(*runs[2])
    theirs = await bench.post(*runs[2], "bob")

    assert mine == [200, 200] and refused.status_code == 409
    assert refused.json() == _BN_CAPPED
    assert theirs.status_code == 200, theirs.text
    assert len(await bench.turns()) == 3
    assert await bench.events("bench.notice_capped") == []


async def test_a_finding_notice_lists_its_own_finding_first_in_the_bench_block(
    bench: _BnBench,  # noqa: F811 — the imported fixture
) -> None:
    """With nothing live on the bench the block of a typed bench turn lists no finding; a
    finding notice's block lists the finding SOL was just told about, by id, so SOL can read
    it with its finding tools."""
    loose = await bench.finding([bench.arm.parts[0]], "r.loose")

    typed = await bench.say(surface="bench")
    noticed = await bench.post("finding", loose)

    assert (typed.status_code, noticed.status_code) == (200, 200), noticed.text
    plain, pinned = bench.told.contexts
    assert plain.bench is not None and plain.bench.findings == []
    assert pinned.bench is not None
    assert [finding.id for finding in pinned.bench.findings] == [loose]
    assert str(loose) in _bn_live(pinned) and str(loose) not in pinned.prompt
