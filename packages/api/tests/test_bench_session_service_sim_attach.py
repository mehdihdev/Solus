"""A sim subject attaches to its running session (SOLUSDEV-330 P9-11b, amendment D2).

A sim open names no board, so the board attach rule never attaches one. An open whose subject is
a scene (a simulator provider with a world and a model) attaches instead to an ACTIVE session of
the SAME person in the SAME project opened on that same world and model: nothing opens and
nothing of that session changes. Another person's session, an ended one, another world or
another model opens a new session as before, and for another person's world the open behaves
exactly as if no session existed. A hardware open is untouched (`test_bench_session_service.py`
and `test_bench_subjects.py` pass unedited)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from solus_api.livebench import bench_session_service
from solus_api.livebench.bench_router import BenchSessionIn
from solus_api.livebench.bench_session_service import close_bench_session, open_bench_session
from solus_api.livebench.bench_subject_types import BenchActor, StartedSession
from solus_api.livebench.sim_tests.sim_test_attached import SimTestSeat
from test_bench_session_service import _svc_actor, _svc_body, _svc_user, _SvcBench, _SvcManager

PROVIDER = "gazebo"
WORLD, MODEL = "arm_world", "arm"


@pytest.fixture
async def bench() -> AsyncIterator[_SvcBench]:
    made = _SvcBench()
    try:
        yield made
    finally:
        await made.manager.aclose_all()


def _tbssa_scene(world: str = WORLD, model: str = MODEL, **extra: Any) -> BenchSessionIn:
    return _svc_body("sim", provider=PROVIDER, world=world, model=model, **extra)


async def _tbssa_open(
    bench: _SvcBench, actor: BenchActor, body: BenchSessionIn | None = None
) -> StartedSession:
    return await open_bench_session(bench.deps, bench.no_graph, actor, body or _tbssa_scene())


def _tbssa_seat() -> SimTestSeat:
    """A running test's seat: its entry and the expiry of its mark, an hour from now."""
    return SimTestSeat(uuid.uuid4(), datetime.now(UTC) + timedelta(hours=1))


def _tbssa_peer(actor: BenchActor) -> BenchActor:
    """Another person of the same team, in the same project."""
    other = _svc_actor(project_id=actor.project_id)
    return BenchActor(
        project_id=actor.project_id, team_id=actor.team_id, user=other.user, via=actor.via
    )


async def test_a_second_open_on_the_same_world_and_model_attaches_to_the_first(
    bench: _SvcBench,
) -> None:
    actor = _svc_actor(via="sol")
    first = await _tbssa_open(bench, actor)
    before = bench.manager.get(actor.project_id, first.record.id)
    events = len(bench.rows.added)

    second = await _tbssa_open(bench, actor, _tbssa_scene(family="gz", window_seconds=2.0))

    assert first.attached is False
    assert second.attached is True and second.record.id == first.record.id
    assert second.restarted == () and second.widened == ()
    assert second.record.mine is True
    assert [s.id for s in bench.manager.list(actor.project_id)] == [first.record.id]
    assert len(bench.manager.started) == 1 and len(bench.local.opened) == 1
    assert bench.manager.get(actor.project_id, first.record.id) == before  # nothing changed
    assert len(bench.rows.added) == events  # `bench.session_started` for a new session only


async def test_an_attach_takes_no_slot_of_a_full_project() -> None:
    capped = _SvcBench(manager=_SvcManager(max_active_per_project=1))
    actor = _svc_actor()
    try:
        first = await _tbssa_open(capped, actor)
        second = await _tbssa_open(capped, actor)
    finally:
        await capped.manager.aclose_all()
    assert second.attached is True and second.record.id == first.record.id


@pytest.mark.parametrize(
    ("world", "model"),
    [("other_world", MODEL), (WORLD, "other_arm"), ("arm", "world")],
    ids=["another-world", "another-model", "names-swapped"],
)
async def test_another_world_or_another_model_opens_a_new_session(
    bench: _SvcBench, world: str, model: str
) -> None:
    actor = _svc_actor()
    first = await _tbssa_open(bench, actor)
    second = await _tbssa_open(bench, actor, _tbssa_scene(world, model))
    assert second.attached is False and second.record.id != first.record.id
    assert len(bench.manager.list(actor.project_id, status="active")) == 2


async def test_another_persons_session_on_the_world_is_never_attached_to(
    bench: _SvcBench,
) -> None:
    actor = _svc_actor()
    peer = _tbssa_peer(actor)
    theirs = await _tbssa_open(bench, peer)

    mine = await _tbssa_open(bench, actor)

    assert mine.attached is False and mine.record.id != theirs.record.id
    assert mine.record.mine is True
    assert bench.manager.owner_of(actor.project_id, mine.record.id) == actor.user.id
    assert bench.manager.owner_of(actor.project_id, theirs.record.id) == peer.user.id
    assert bench.manager.get(actor.project_id, theirs.record.id).status == "active"


async def test_for_another_persons_world_the_open_is_as_if_no_session_existed(
    bench: _SvcBench,
) -> None:
    """No existence oracle: the answer's shape is the same with and without a peer's session."""
    alone_actor = _svc_actor()
    alone = await _tbssa_open(bench, alone_actor)
    actor = _svc_actor()
    await _tbssa_open(bench, _tbssa_peer(actor))
    beside = await _tbssa_open(bench, actor)
    per_session = {"id", "created_at"}
    assert (beside.attached, beside.restarted, beside.widened) == (False, (), ())
    assert beside.record.model_dump(exclude=per_session) == alone.record.model_dump(
        exclude=per_session
    )


async def test_a_session_of_another_project_is_never_attached_to(bench: _SvcBench) -> None:
    actor, elsewhere = _svc_actor(), _svc_actor()
    actor_there = BenchActor(
        project_id=elsewhere.project_id, team_id=elsewhere.team_id, user=actor.user, via="bench"
    )
    there = await _tbssa_open(bench, actor_there)
    here = await _tbssa_open(bench, actor)
    assert here.attached is False and here.record.id != there.record.id


async def test_an_ended_session_is_never_attached_to(bench: _SvcBench) -> None:
    actor = _svc_actor()
    first = await _tbssa_open(bench, actor)
    await close_bench_session(bench.deps, bench.no_graph, actor, first.record.id)

    second = await _tbssa_open(bench, actor)

    assert second.attached is False and second.record.id != first.record.id
    assert bench.manager.get(actor.project_id, first.record.id).status == "ended"


async def test_a_topics_only_open_and_a_scene_with_no_model_never_attach(
    bench: _SvcBench,
) -> None:
    """Only a world and a model name a scene: a topics-only open, and a scene of a provider that
    names no model, open a new session every time, as before."""
    actor = _svc_actor()
    topics = _svc_body("sim", provider=PROVIDER, topics=["/model/pose"])
    scene = _svc_body("sim", provider="mujoco", scene_name="arm")
    opened = [await _tbssa_open(bench, actor, body) for body in (topics, topics, scene, scene)]
    assert [one.attached for one in opened] == [False] * 4
    assert len({one.record.id for one in opened}) == 4


async def test_a_real_open_is_never_taken_for_a_scene(bench: _SvcBench) -> None:
    actor = _svc_actor()
    await _tbssa_open(bench, actor)
    body = _svc_body("real", provider="serial", serial_number="5B42135040")
    real = await open_bench_session(bench.deps, bench.no_graph, actor, body)
    assert real.attached is False and real.record.mode == "real"


async def test_a_persons_attach_marks_the_session_theirs_and_a_tests_attach_does_not(
    bench: _SvcBench,
) -> None:
    """P9 review finding 27: once a PERSON's open attaches to a session, the session is theirs
    (a running test that opened it no longer closes it). A test's own attach, and a fresh open,
    leave the in-memory marker at its default."""
    actor = _svc_actor(via="sol")
    first = await _tbssa_open(bench, actor)
    assert bench.manager.person_attached(actor.project_id, first.record.id) is False

    by_test = await open_bench_session(
        bench.deps, bench.no_graph, actor, _tbssa_scene(), for_test=_tbssa_seat()
    )
    assert by_test.attached is True
    assert bench.manager.person_attached(actor.project_id, first.record.id) is False

    by_person = await _tbssa_open(bench, actor)
    assert by_person.attached is True and by_person.record.id == first.record.id
    assert bench.manager.person_attached(actor.project_id, first.record.id) is True


@pytest.mark.parametrize("by_test", [True, False], ids=["a_tests_open", "a_persons_open"])
async def test_an_open_whose_tail_fails_closes_the_session_it_created(
    bench: _SvcBench, monkeypatch: pytest.MonkeyPatch, by_test: bool
) -> None:
    """P9 round 2 findings 8 and 11: the session is registered, then the record's presentation
    fails. The call closes the session it created and re-raises; a retry opens a new one
    instead of attaching to an orphan. The same rule for every caller."""
    actor = _svc_actor(via="sol")
    for_test = _tbssa_seat() if by_test else None

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a read failed")

    monkeypatch.setattr(bench_session_service, "_presented", broken)
    with pytest.raises(RuntimeError, match="a read failed"):
        await open_bench_session(
            bench.deps, bench.no_graph, actor, _tbssa_scene(), for_test=for_test
        )
    [orphan] = bench.manager.list(actor.project_id)
    assert orphan.status == "ended"
    monkeypatch.undo()

    retry = await open_bench_session(
        bench.deps,
        bench.no_graph,
        actor,
        _tbssa_scene(),
        for_test=_tbssa_seat() if by_test else None,
    )
    assert retry.attached is False and retry.record.id != orphan.id


async def test_an_open_cancelled_in_its_tail_closes_the_session_it_created(
    bench: _SvcBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor = _svc_actor(via="sol")
    reached, never = asyncio.Event(), asyncio.Event()

    async def blocked(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        await never.wait()  # released only by the test's cancel

    monkeypatch.setattr(bench_session_service, "_presented", blocked)
    opening = asyncio.ensure_future(
        open_bench_session(
            bench.deps, bench.no_graph, actor, _tbssa_scene(), for_test=_tbssa_seat()
        )
    )
    await asyncio.wait_for(reached.wait(), 10)
    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(opening, 10)
    [orphan] = bench.manager.list(actor.project_id)
    assert orphan.status == "ended"


async def test_an_attach_whose_tail_fails_leaves_the_session_open(
    bench: _SvcBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a session the call itself created is closed: an attach closes nothing."""
    actor = _svc_actor(via="sol")
    first = await _tbssa_open(bench, actor)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a read failed")

    monkeypatch.setattr(bench_session_service, "_presented", broken)
    with pytest.raises(RuntimeError):
        await open_bench_session(
            bench.deps, bench.no_graph, actor, _tbssa_scene(), for_test=_tbssa_seat()
        )
    assert bench.manager.get(actor.project_id, first.record.id).status == "active"


def _tbssa_stops(bench: _SvcBench) -> list[str]:
    return [row.payload["session_id"] for row in bench.rows.added if "stopped" in row.event_type]


async def test_a_second_stop_answers_the_ended_session_and_writes_no_second_event(
    bench: _SvcBench,
) -> None:
    """P9 round 3 finding 8: the route's (and `bench.stop_session`'s) double stop."""
    actor = _svc_actor(user=_svc_user(consent=True))
    first = await _tbssa_open(bench, actor)

    one = await close_bench_session(bench.deps, bench.no_graph, actor, first.record.id)
    two = await close_bench_session(bench.deps, bench.no_graph, actor, first.record.id)

    assert (one.status, two.status) == ("ended", "ended") and one.id == two.id
    assert _tbssa_stops(bench) == [str(first.record.id)]


async def test_two_stops_at_once_write_one_event(bench: _SvcBench) -> None:
    actor = _svc_actor(user=_svc_user(consent=True))
    first = await _tbssa_open(bench, actor)

    both = await asyncio.wait_for(
        asyncio.gather(
            close_bench_session(bench.deps, bench.no_graph, actor, first.record.id),
            close_bench_session(bench.deps, bench.no_graph, actor, first.record.id),
        ),
        10,
    )

    assert [one.status for one in both] == ["ended", "ended"]
    assert _tbssa_stops(bench) == [str(first.record.id)]


def test_the_service_names_no_simulator() -> None:
    from pathlib import Path

    from solus_api.livebench import bench_session_service

    text = Path(bench_session_service.__file__).read_text(encoding="utf-8")
    start = text.index("def _scene_session")
    rule = text[start : text.index("\ndef ", start + 1)].lower()
    assert all(word not in rule for word in ("gazebo", "isaac", "mujoco"))
