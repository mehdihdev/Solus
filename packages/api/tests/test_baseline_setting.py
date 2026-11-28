"""SOLUSDEV-330 P1-11 — the baseline service (docs/api/bench-runs.md, "Baseline").

`plan_baseline` reads a stored run through a `RunSignalReader` and says what making it the
baseline would write: a measured band per qualifying channel of each part, the bands each part
holds now and the run it unmarks. `apply_baseline` writes exactly that plan under the project
lock. Every read is the caller's: `bind_scope` stands for the member a route or a tool bound."""

from __future__ import annotations

import dataclasses
import statistics
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import me
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.packet import TelemetryPacket
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.findings.measured_bands import MeasuredBand, read_measured
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.baseline_setting import (
    BaselinePlan,
    apply_baseline,
    baseline_fingerprint,
    plan_baseline,
)
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject, RunSummary
from solus_api.livebench.runs.run_signal_reader import ManifestSignalReader
from solus_api.models import DataEvent, Domain, GraphEntity, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project

_BLS_START = datetime(2026, 10, 1, 12, tzinfo=UTC)
_BLS_STEP = timedelta(milliseconds=100)
#: name -> (unit of each sample, values); a unit list shorter than the values repeats its last.
type _BlsChannels = Mapping[str, tuple[Sequence[str | None], Sequence[float]]]


@dataclasses.dataclass(frozen=True)
class _BlsTeam:
    project: uuid.UUID
    team: uuid.UUID
    user: User


async def _bls_team(client: AsyncClient, db: AsyncSession, headers: dict[str, str]) -> _BlsTeam:
    """A project of a fresh team and its member, who consented to data collection."""
    project, team = await _hw_project(client, headers)
    user_id = uuid.UUID((await me(client, headers))["id"])
    await db.execute(update(User).where(User.id == user_id).values(data_collection_consent=True))
    await db.commit()
    user = await db.get(User, user_id, populate_existing=True)
    assert user is not None
    return _BlsTeam(uuid.UUID(project), uuid.UUID(team), user)


async def _bls_entity(db: AsyncSession, project: uuid.UUID, name: str, kind: str) -> GraphEntity:
    row = GraphEntity(
        project_id=project, kind=kind, domain=Domain.ELECTRICAL, origin="manual", name=name
    )
    db.add(row)
    await db.commit()
    return row


def _bls_values(count: int, offset: float = 0.0) -> list[float]:
    return [offset + index for index in range(count)]


def _bls_packets(device: str, channels: _BlsChannels) -> list[TelemetryPacket]:
    """One packet per sample index, 100 ms apart, each carrying every channel that has one."""
    longest = max(len(values) for _, values in channels.values())
    packets = []
    for index in range(longest):
        held = {name: spec for name, spec in channels.items() if index < len(spec[1])}
        units = {name: spec[0][min(index, len(spec[0]) - 1)] for name, spec in held.items()}
        packets.append(
            TelemetryPacket(
                device_id=device,
                timestamp=_BLS_START + index * _BLS_STEP,
                values={name: spec[1][index] for name, spec in held.items()},
                units={name: unit for name, unit in units.items() if unit is not None},
            )
        )
    return packets


async def _bls_recorded(
    db: AsyncSession,
    app: FastAPI,
    team: _BlsTeam,
    subject: RunSubject,
    devices: Mapping[uuid.UUID, tuple[str, _BlsChannels]],
    *,
    status: str = "completed",
    marked: bool = False,
    shift: timedelta = timedelta(0),
) -> RunSummary:
    """A stored run of `subject` whose parts streamed `devices` (part -> device, channels),
    each packet stamped `shift` from when the run started (a replayed log keeps its own time)."""
    info = RunSummary(
        id=uuid.uuid4(),
        subject=subject,
        name=f"Sweep {uuid.uuid4().hex[:8]}",
        origin="live",
        status=status,  # type: ignore[arg-type]
        started_at=_BLS_START,
    )
    record = run_store.new_record(team.project, info, team.user.id)
    db.add(record)
    await db.flush()
    manifest = RunManifest(
        subject=subject,
        started_at=_BLS_START,
        parts=[
            PartEvidence(entity_id=part, name="part", device_id=device)
            for part, (device, _) in devices.items()
        ],
        packets=[
            packet.model_copy(update={"timestamp": packet.timestamp + shift})
            for device, chans in devices.values()
            for packet in _bls_packets(device, chans)
        ],
    )
    final = status != "running"
    store = app.state.artifact_store
    await run_store.save(db, store, record, info, manifest, team.user.id, final=final)
    if marked:
        record.attrs = {**record.attrs, "baseline": True}
        await db.commit()
    return info


def _bls_part_subject(part: uuid.UUID) -> RunSubject:
    return RunSubject(kind="part", root_id=part, part_ids=[part])


def _bls_old_band(run_id: uuid.UUID) -> MeasuredBand:
    return MeasuredBand(lo=-1.0, hi=1.0, n=20, run_id=run_id, measured_at=_BLS_START)


async def _bls_plan(
    db: AsyncSession,
    app: FastAPI,
    project: uuid.UUID,
    user: uuid.UUID,
    run_id: uuid.UUID,
    part_ids: Sequence[uuid.UUID] | None = None,
) -> BaselinePlan:
    return await plan_baseline(
        db,
        ManifestSignalReader(),
        app.state.artifact_store,
        project,
        user,
        run_id,
        part_ids,
        ttl_seconds=app.state.settings.artifact_ttl_seconds,
    )


async def _bls_fresh(db: AsyncSession, entity_id: uuid.UUID) -> GraphEntity:
    row = await db.get(GraphEntity, entity_id, populate_existing=True)
    assert row is not None
    return row


async def _bls_refused(plan: Any) -> tuple[int, str]:
    with pytest.raises(APIError) as refused:
        await plan
    return refused.value.status_code, refused.value.code


# ------------------------------------------------------------------------------------- plan


async def test_a_lone_part_run_plans_a_band_per_qualifying_channel(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    older = await _bls_recorded(db, app, team, _bls_part_subject(part.id), {}, marked=True)
    held = {"a0": _bls_old_band(older.id), "z9": _bls_old_band(older.id)}
    part.attrs = {**part.attrs, "measured": {k: v.model_dump(mode="json") for k, v in held.items()}}
    await db.commit()
    channels: _BlsChannels = {
        "a0": (["V"], _bls_values(25)),
        "a1": (["V"], _bls_values(19)),  # too few samples
        "a2": (["V", "mV"], _bls_values(25)),  # two units
        "a3": ([None], _bls_values(30, 5.0)),  # no unit stated
    }
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:LONE", channels)}
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)

    assert (plan.run.id, plan.subject_key, plan.replaces) == (info.id, str(part.id), (older.id,))
    (planned,) = plan.parts
    assert (planned.part_id, planned.name) == (part.id, "lone board")
    assert sorted(planned.bands) == ["a0", "a3"]
    assert planned.before == held
    cuts = statistics.quantiles(_bls_values(25), n=100, method="inclusive")
    a0 = planned.bands["a0"]
    assert [a0.lo, a0.hi] == pytest.approx([cuts[0], cuts[98]])
    assert a0.hz == pytest.approx(10.0)
    assert (a0.unit, a0.n, a0.run_id, a0.truncated) == ("V", 25, info.id, False)
    assert a0.measured_at == _BLS_START + 24 * _BLS_STEP
    a3 = planned.bands["a3"]
    assert (a3.unit, a3.n) == (None, 30)
    assert a3.hz == pytest.approx(10.0)


async def test_a_truncated_runs_bands_say_so(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db,
        app,
        team,
        _bls_part_subject(part.id),
        {part.id: ("usb:L", channels)},
        status="truncated",
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)

    assert plan.parts[0].bands["a0"].truncated is True
    assert plan.replaces == ()


async def test_a_run_whose_samples_were_stamped_before_it_started_still_plans_its_bands(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25)), "a1": (["A"], _bls_values(25, 1))}
    info = await _bls_recorded(
        db,
        app,
        team,
        _bls_part_subject(part.id),
        {part.id: ("usb:L", channels)},
        shift=-timedelta(days=1),  # a replayed log of yesterday
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)

    (planned,) = plan.parts
    assert sorted(planned.bands) == ["a0", "a1"]
    assert planned.bands["a0"].n == 25
    assert planned.bands["a0"].measured_at == _BLS_START - timedelta(days=1) + 24 * _BLS_STEP


async def test_a_plan_is_refused_for_a_running_run_and_a_run_with_no_band(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    subject = _bls_part_subject(part.id)
    enough: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    running = await _bls_recorded(
        db, app, team, subject, {part.id: ("usb:L", enough)}, status="running"
    )
    few: _BlsChannels = {"a0": (["V"], _bls_values(19)), "a1": (["V", "A"], _bls_values(30))}
    nothing = await _bls_recorded(db, app, team, subject, {part.id: ("usb:L", few)})

    user = team.user.id
    assert await _bls_refused(_bls_plan(db, app, team.project, user, running.id)) == (
        409,
        "run_active",
    )
    assert await _bls_refused(_bls_plan(db, app, team.project, user, nothing.id)) == (
        422,
        "no_band",
    )


async def test_part_ids_outside_the_runs_subject_are_refused(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    other = await _bls_entity(db, team.project, "other board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )

    for named in ([other.id], [part.id, other.id], []):
        assert await _bls_refused(
            _bls_plan(db, app, team.project, team.user.id, info.id, named)
        ) == (422, "validation_error")
    # naming the subject's own part plans it
    assert (await _bls_plan(db, app, team.project, team.user.id, info.id, [part.id])).parts


async def test_a_part_hidden_from_the_caller_is_not_found(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _bls_team(client, db, alice_headers)
    bob = uuid.UUID((await me(client, bob_headers))["id"])
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )
    # the part leaves the graph after its run was saved: the run record itself stays readable
    part.attrs = {**part.attrs, **visibility_attrs(in_graph=False, onboarded_by=team.user.id)}
    await db.commit()

    with bind_scope(GraphReadScope(team.project, viewer_id=team.user.id)):
        assert (await _bls_plan(db, app, team.project, team.user.id, info.id)).parts
    with bind_scope(GraphReadScope(team.project, viewer_id=bob)):
        for named in (None, [part.id]):
            assert await _bls_refused(_bls_plan(db, app, team.project, bob, info.id, named)) == (
                404,
                "not_found",
            )


async def test_another_teams_run_is_not_found(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _bls_team(client, db, alice_headers)
    elsewhere = await _bls_team(client, db, bob_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )

    assert await _bls_refused(
        _bls_plan(db, app, elsewhere.project, elsewhere.user.id, info.id)
    ) == (404, "not_found")


async def test_a_robot_part_deleted_since_the_run_is_left_out_unless_named(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    robot = await _bls_entity(db, team.project, "arm", kinds.PHYSICAL_ROBOT)
    kept = await _bls_entity(db, team.project, "shoulder", kinds.PART)
    gone = await _bls_entity(db, team.project, "elbow", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    subject = RunSubject(kind="robot", root_id=robot.id, part_ids=[kept.id, gone.id])
    devices = {kept.id: ("usb:S", channels), gone.id: ("usb:E", channels)}
    info = await _bls_recorded(db, app, team, subject, devices)
    gone.deleted_at = datetime.now(UTC)
    await db.commit()

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)

    assert [planned.part_id for planned in plan.parts] == [kept.id]
    assert await _bls_refused(
        _bls_plan(db, app, team.project, team.user.id, info.id, [gone.id])
    ) == (404, "not_found")


# ------------------------------------------------------------------------------------ apply


async def test_apply_marks_the_run_writes_the_bands_and_emits_the_event(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    neighbour = await _bls_entity(db, team.project, "other board", kinds.PART)
    older = await _bls_recorded(db, app, team, _bls_part_subject(part.id), {}, marked=True)
    theirs = await _bls_recorded(db, app, team, _bls_part_subject(neighbour.id), {}, marked=True)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25)), "a1": (["A"], _bls_values(25, 1))}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )
    version = (await _bls_fresh(db, part.id)).version
    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)

    written = await apply_baseline(db, team.project, team.user, team.team, plan)
    await db.commit()

    assert written == 1
    marks = {
        run_id: (await _bls_fresh(db, run_id)).attrs.get("baseline")
        for run_id in (info.id, older.id, theirs.id)
    }
    # one baseline per subject key: the part's earlier one is unmarked, the other part's stays
    assert marks == {info.id: True, older.id: None, theirs.id: True}
    stored = await _bls_fresh(db, part.id)
    assert read_measured(stored.attrs) == dict(plan.parts[0].bands)
    assert stored.version == version + 1
    (event,) = await db.scalars(
        select(DataEvent).where(
            DataEvent.event_type == "bench.baseline_set", DataEvent.project_id == team.project
        )
    )
    assert (event.user_id, event.team_id) == (team.user.id, team.team)
    assert event.payload == {
        "run_id": str(info.id),
        "parts": 1,
        "bands": 2,
        "replaced": [str(older.id)],
    }


async def test_apply_refuses_a_part_deleted_since_the_plan_and_writes_nothing(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )
    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)
    part_id = part.id
    part.deleted_at = datetime.now(UTC)
    await db.commit()

    assert await _bls_refused(apply_baseline(db, team.project, team.user, team.team, plan)) == (
        404,
        "not_found",
    )
    await db.rollback()
    assert (await _bls_fresh(db, info.id)).attrs.get("baseline") is None
    assert "measured" not in (await _bls_fresh(db, part_id)).attrs


async def test_a_robot_run_writes_each_part_and_a_second_baseline_keeps_other_channels(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    robot = await _bls_entity(db, team.project, "arm", kinds.PHYSICAL_ROBOT)
    shoulder = await _bls_entity(db, team.project, "shoulder", kinds.PART)
    elbow = await _bls_entity(db, team.project, "elbow", kinds.PART)
    subject = RunSubject(kind="robot", root_id=robot.id, part_ids=[shoulder.id, elbow.id])
    both: _BlsChannels = {"a0": (["V"], _bls_values(25)), "a1": (["V"], _bls_values(25))}
    first = await _bls_recorded(
        db, app, team, subject, {shoulder.id: ("usb:S", both), elbow.id: ("usb:E", both)}
    )
    plan = await _bls_plan(db, app, team.project, team.user.id, first.id)
    assert (plan.subject_key, {p.part_id for p in plan.parts}) == (
        str(robot.id),
        {shoulder.id, elbow.id},
    )
    assert await apply_baseline(db, team.project, team.user, team.team, plan) == 2
    await db.commit()

    only_a0: _BlsChannels = {"a0": (["V"], _bls_values(25, 100.0))}
    second = await _bls_recorded(db, app, team, subject, {shoulder.id: ("usb:S", only_a0)})
    again = await _bls_plan(db, app, team.project, team.user.id, second.id)
    assert ([p.part_id for p in again.parts], again.replaces) == ([shoulder.id], (first.id,))
    assert await apply_baseline(db, team.project, team.user, team.team, again) == 1
    await db.commit()

    bands = read_measured((await _bls_fresh(db, shoulder.id)).attrs)
    assert (bands["a0"].run_id, bands["a1"].run_id) == (second.id, first.id)
    assert bands["a0"].lo >= 100.0
    elbow_bands = read_measured((await _bls_fresh(db, elbow.id)).attrs)
    assert {band.run_id for band in elbow_bands.values()} == {first.id}
    marks = [(await _bls_fresh(db, run.id)).attrs.get("baseline") for run in (first, second)]
    assert marks == [None, True]


async def test_a_part_of_forty_channels_plans_and_writes_the_first_thirty_two(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "lone board", kinds.PART)
    names = [f"c{index:02d}" for index in range(40)]
    channels: _BlsChannels = {name: (["V"], _bls_values(20)) for name in reversed(names)}
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:L", channels)}
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)
    assert list(plan.parts[0].bands) == names[:32]
    await apply_baseline(db, team.project, team.user, team.team, plan)
    await db.commit()

    assert sorted(read_measured((await _bls_fresh(db, part.id)).attrs)) == names[:32]


async def test_a_frame_signature_gets_no_band_and_takes_no_channel_slot(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    """Entry 28: the digest is an identity, not a value; a camera's other measures keep theirs,
    and the 32 slots go to channels a band can hold (the signature sorts first here)."""
    team = await _bls_team(client, db, alice_headers)
    part = await _bls_entity(db, team.project, "bench cam", kinds.PART)
    names = [f"c{index:02d}" for index in range(32)]
    channels: _BlsChannels = {
        "a.frame_signature": (["id"], _bls_values(25, 1000.0)),
        "frame_signature": (["id"], _bls_values(25, 5000.0)),
        **{name: (["%"], _bls_values(20)) for name in names},
    }
    info = await _bls_recorded(
        db, app, team, _bls_part_subject(part.id), {part.id: ("usb:CAM", channels)}
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)
    assert list(plan.parts[0].bands) == names
    await apply_baseline(db, team.project, team.user, team.team, plan)
    await db.commit()

    assert sorted(read_measured((await _bls_fresh(db, part.id)).attrs)) == names


# ------------------------------------------------------------------------------ fingerprint


async def test_the_fingerprint_is_stable_and_follows_bands_parts_and_replaced_runs(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    team = await _bls_team(client, db, alice_headers)
    robot = await _bls_entity(db, team.project, "arm", kinds.PHYSICAL_ROBOT)
    shoulder = await _bls_entity(db, team.project, "shoulder", kinds.PART)
    elbow = await _bls_entity(db, team.project, "elbow", kinds.PART)
    subject = RunSubject(kind="robot", root_id=robot.id, part_ids=[shoulder.id, elbow.id])
    channels: _BlsChannels = {"a0": (["V"], _bls_values(25))}
    info = await _bls_recorded(
        db, app, team, subject, {shoulder.id: ("usb:S", channels), elbow.id: ("usb:E", channels)}
    )

    plan = await _bls_plan(db, app, team.project, team.user.id, info.id)
    printed = baseline_fingerprint(plan)
    replanned = await _bls_plan(db, app, team.project, team.user.id, info.id)
    assert baseline_fingerprint(replanned) == printed
    assert len(printed) == 64

    first = plan.parts[0]
    moved = {"a0": first.bands["a0"].model_copy(update={"hi": first.bands["a0"].hi + 1})}
    banded = dataclasses.replace(
        plan, parts=(dataclasses.replace(first, bands=moved), *plan.parts[1:])
    )
    fewer = dataclasses.replace(plan, parts=plan.parts[:1])
    replaced = dataclasses.replace(plan, replaces=(uuid.uuid4(),))
    others = {baseline_fingerprint(changed) for changed in (banded, fewer, replaced)}
    assert len(others) == 3
    assert printed not in others
