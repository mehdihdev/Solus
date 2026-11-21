"""SOLUSDEV-326 P6-T7 phase review: the survey writer's bookkeeping (caps count live rows, deleted
names revive, generated names get no entity, what is left out is counted) and what a scan of some
roots records of the code."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import test_ssh_hosts as base
from solus_api.graph.edges import retire_edge
from solus_api.hardware.ssh_host_survey import (
    SURVEY_EVENT,
    ParsedSurvey,
    SurveyNode,
    record_code,
    record_survey,
)
from solus_api.models import DataEvent, GraphEntity, utcnow
from sqlalchemy import select
from test_ssh_host_survey import _edges, _ros, _survey, _survey_once
from test_ssh_hosts import World, _connect

world, keys, _identity = base.world, base.keys, base._identity  # noqa: SLF001
pytestmark = pytest.mark.usefixtures("_identity")

# --- the survey writer's bookkeeping (phase review, tenancy-data #1) ------------------------------


async def _soft_delete(w: World, names: set[str]) -> None:
    """What a person (or a release) does: soft-delete survey entities and retire their edges."""
    ids = set()
    for entity in await _ros(w.db, w.project.id, w.owner.id):
        if entity.name in names:
            entity.deleted_at = utcnow()
            ids.add(entity.id)
    for edge in await _edges(w.db, w.project.id):
        if {edge.src_id, edge.dst_id} & ids:
            retire_edge(edge)
    await w.db.commit()


def _nodes(*names: str) -> ParsedSurvey:
    return _survey(nodes=[SurveyNode(name=n) for n in names], topics=[])


async def test_the_caps_count_live_rows_only_and_a_deleted_name_is_revived(
    world: World, keys: dict[str, tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.hardware import ssh_host_survey as mod

    monkeypatch.setattr(mod, "MAX_BRAIN_ENTITIES", 4)
    brain = await _connect(world, keys)
    await _survey_once(world, brain, _nodes("/n1", "/n2", "/n3", "/n4"))
    await record_survey(world.db, world.project.id, world.owner, brain, _nodes("/n5"))
    assert {e.name for e in await _ros(world.db, world.project.id, world.owner.id)} == {
        "/n1", "/n2", "/n3", "/n4"
    }  # fmt: skip
    await _soft_delete(world, {"/n1", "/n2"})  # a person frees room
    dropped = await record_survey(
        world.db, world.project.id, world.owner, brain, _nodes("/n1", "/n5", "/n6")
    )
    await world.db.commit()
    names = {e.name for e in await _ros(world.db, world.project.id, world.owner.id)}
    assert names == {"/n1", "/n3", "/n4", "/n5"} and dropped == 1  # /n1 revived, /n6 left out


async def test_a_reconnected_computer_revives_its_deleted_entities_and_edges(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _survey_once(world, brain)
    before = {e.id for e in await _edges(world.db, world.project.id)}
    await _soft_delete(world, {"/drive", "/odom", "/cmd_vel"})
    assert await _ros(world.db, world.project.id, world.owner.id) == []
    assert await _edges(world.db, world.project.id) == []
    await _survey_once(world, brain)
    assert {e.name for e in await _ros(world.db, world.project.id, world.owner.id)} == {
        "/drive", "/odom", "/cmd_vel"
    }  # fmt: skip
    assert {e.id for e in await _edges(world.db, world.project.id)} == before


async def test_edges_left_out_at_the_brains_cap_are_counted(
    world: World, keys: dict[str, tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.hardware import ssh_host_survey as mod

    monkeypatch.setattr(mod, "MAX_BRAIN_EDGES", 1)
    brain = await _connect(world, keys)
    dropped = await record_survey(world.db, world.project.id, world.owner, brain, _survey())
    await world.db.commit()
    assert len(await _edges(world.db, world.project.id)) == 1 and dropped == 1


async def test_what_was_left_out_at_a_cap_is_returned_and_carried_by_the_event(
    world: World, keys: dict[str, tuple[str, str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.hardware import ssh_host_survey as mod

    world.owner.data_collection_consent = True
    monkeypatch.setattr(mod, "MAX_BRAIN_ENTITIES", 2)
    brain = await _connect(world, keys)
    dropped = await record_survey(
        world.db, world.project.id, world.owner, brain, _nodes("/a", "/b", "/c")
    )
    await world.db.commit()
    assert dropped == 1
    events = list(
        await world.db.scalars(select(DataEvent).where(DataEvent.event_type == SURVEY_EVENT))
    )
    assert events[0].payload["dropped"] == 1


GENERATED = [
    "/launch_ros_4242",
    "/ns/launch_ros_7",
    "/transform_listener_impl_5581c5b2e4a0",
    "/static_transform_publisher_AbCdEf0123456789",
    "/rqt_gui_py_node_77",
    "/rqt_gui_cpp_node_8",
]
KEPT_LOOKALIKES = [
    "/launch_ros_x",
    "/launch_ros_",
    "/transform_listener_impl_xyz",
    "/static_transform_publisher_short",
    "/rqt_gui_node_1",
    "/my_launch_ros_12",
]


async def test_generated_node_names_are_not_recorded_but_look_alikes_are(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    names = [*GENERATED, *KEPT_LOOKALIKES, "/drive"]
    dropped = await record_survey(world.db, world.project.id, world.owner, brain, _nodes(*names))
    await world.db.commit()
    recorded = {e.name for e in await _ros(world.db, world.project.id, world.owner.id)}
    assert recorded == {*KEPT_LOOKALIKES, "/drive"} and dropped == 0  # not a cap: not counted


# --- what a scan of some roots records of the code (phase review, tenancy-data #0, critic #9) -----


def _row(path: str, kind: str = "repo", **over: Any) -> dict[str, Any]:
    return {"path": path, "kind": kind, "remote": "https://github.com/o/r.git", **over}


async def _scan(
    world: World, brain: uuid.UUID, rows: list[Any], roots: list[str]
) -> list[dict[str, Any]]:
    await record_code(world.db, world.project.id, world.owner, brain, rows, roots=roots)
    await world.db.commit()
    row = await world.db.get(GraphEntity, brain, populate_existing=True)
    assert row is not None
    code: list[dict[str, Any]] = row.attrs.get("code", [])
    return code


async def test_a_narrower_scan_keeps_the_code_of_the_other_roots(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(
        world, brain, [_row("/home/pi/a/x"), _row("/home/pi/b/y")], ["/home/pi/a", "/home/pi/b"]
    )
    code = await _scan(world, brain, [_row("/home/pi/b/z")], ["/home/pi/b"])
    assert sorted(c["path"] for c in code) == ["/home/pi/a/x", "/home/pi/b/z"]


async def test_an_empty_scan_of_one_root_clears_only_that_root(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(
        world, brain, [_row("/home/pi/a"), _row("/home/pi/b")], ["/home/pi/a", "/home/pi/b"]
    )
    code = await _scan(world, brain, [], ["/home/pi/a"])
    assert [c["path"] for c in code] == ["/home/pi/b"]


async def test_a_root_is_a_folder_not_a_name_prefix(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(world, brain, [_row("/home/pi/ab"), _row("/home/pi/a/x")], ["/home/pi"])
    code = await _scan(world, brain, [], ["/home/pi/a/"])  # a trailing slash is still that folder
    assert [c["path"] for c in code] == ["/home/pi/ab"]


async def test_every_scan_replaces_the_stored_unit_and_process_rows(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    units = [_row("/opt/robot", "unit", remote=None), _row("/opt/old", "process", remote=None)]
    await _scan(world, brain, [_row("/home/pi/a"), *units], ["/home/pi/a"])
    code = await _scan(world, brain, [_row("/opt/new", "unit", remote=None)], ["/home/pi/b"])
    assert sorted((c["kind"], c["path"]) for c in code) == [
        ("repo", "/home/pi/a"), ("unit", "/opt/new")
    ]  # fmt: skip


async def test_the_newest_scan_wins_a_path_clash(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(world, brain, [_row("/home/pi/a", branch="old")], ["/home/pi/a"])
    # a scan of another root that reports the same path (a link or a bind mount)
    code = await _scan(world, brain, [_row("/home/pi/a", branch="new")], ["/home/pi/b"])
    assert [(c["path"], c["branch"]) for c in code] == [("/home/pi/a", "new")]


async def test_a_full_new_scan_makes_the_kept_rows_of_other_roots_give_way(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(world, brain, [_row("/home/pi/a/old")], ["/home/pi/a"])
    fresh = [_row(f"/home/pi/b/r{i}") for i in range(64)]
    code = await _scan(world, brain, fresh, ["/home/pi/b"])
    assert len(code) == 64 and all(c["path"].startswith("/home/pi/b/") for c in code)
    partial = [_row(f"/home/pi/b/s{i}") for i in range(60)]
    code = await _scan(world, brain, [_row("/home/pi/a/keep")], ["/home/pi/a"])
    code = await _scan(world, brain, partial, ["/home/pi/b"])
    assert len(code) == 61 and "/home/pi/a/keep" in [c["path"] for c in code]


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"remote": "git@nas:robot.git"}, "remote"),
        ({"remote": "/srv/git/robot.git"}, "remote"),
        ({"remote": "ssh://git@10.0.0.2:2222/robot.git"}, "remote"),
        ({"branch": "release+hotfix"}, "branch"),
        ({"branch": "fix/#123"}, "branch"),
        ({"branch": "user@topic"}, "branch"),
        ({"branch": "v1.2=rc"}, "branch"),
    ],
)
async def test_a_row_whose_remote_or_branch_fails_is_kept_with_that_field_null(
    world: World, keys: dict[str, tuple[str, str, str]], over: dict[str, Any], field: str
) -> None:
    brain = await _connect(world, keys)
    row = _row("/home/pi/a", **{"branch": "main", "commit": "0123456789ab", "dirty": True, **over})
    [kept] = await _scan(world, brain, [row], ["/home/pi"])
    assert kept["path"] == "/home/pi/a" and kept["kind"] == "repo"
    assert kept["commit"] == "0123456789ab" and kept["dirty"] is True
    assert kept.get(field) is None  # the failing field is left out of the record
    if field == "remote":
        assert kept["branch"] == "main"
    else:
        assert kept["remote"] == "https://github.com/o/r.git"


async def test_a_bad_path_or_kind_still_drops_the_row_and_a_token_remote_is_never_kept(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    token = "https://github.com/ghp_" + "a" * 36 + "/r.git"
    rows = [
        _row("relative"),
        _row("/home/pi/k", "weird"),
        _row("/home/pi/t", remote=token),
        _row("/home/pi/u", remote="ssh://x/" + "github_pat_" + "b" * 30 + "/r.git"),
        _row("/home/pi/ok"),
    ]
    code = await _scan(world, brain, rows, ["/home/pi"])
    assert [c["path"] for c in code] == ["/home/pi/ok"]


async def test_a_revived_row_is_a_fresh_record_and_a_live_row_keeps_its_attrs(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _survey_once(world, brain, _nodes("/n1", "/n2"))
    for entity in await _ros(world.db, world.project.id, world.owner.id):
        entity.attrs = {**entity.attrs, "note": "old tenure"}
    await world.db.commit()
    await _soft_delete(world, {"/n1"})
    await record_survey(world.db, world.project.id, world.owner, brain, _nodes("/n1", "/n2"))
    await world.db.commit()
    notes = {
        e.name: e.attrs.get("note") for e in await _ros(world.db, world.project.id, world.owner.id)
    }
    assert notes == {"/n1": None, "/n2": "old tenure"}


async def test_a_stored_row_outside_the_approved_folders_is_dropped_by_the_next_scan(
    world: World, keys: dict[str, tuple[str, str, str]]
) -> None:
    brain = await _connect(world, keys)
    await _scan(world, brain, [_row("/home/pi/a/x"), _row("/home/pi/b/y")], ["/home/pi"])
    await record_code(
        world.db, world.project.id, world.owner, brain, [_row("/home/pi/c/z")],
        roots=["/home/pi/c"], approved=["/home/pi/b", "/home/pi/c"],
    )  # fmt: skip
    await world.db.commit()
    row = await world.db.get(GraphEntity, brain, populate_existing=True)
    assert row is not None
    assert sorted(c["path"] for c in row.attrs["code"]) == ["/home/pi/b/y", "/home/pi/c/z"]
