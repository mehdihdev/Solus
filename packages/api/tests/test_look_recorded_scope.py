"""SOLUSDEV-330 P7-20 (P7 spec 1.18; decision 17): what a recorded look shows whom.

A teammate who may read a run but not its hidden camera gets `not_found` for that camera, and no
frame, number or scan of it reaches their query (the replay adapter's captured query and images
are what is asserted); another team's run is `not_found`; a recording's topic name reaches the
model only inside the look's nonce fence. No real model: the scheduler's replay adapter.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.livebench.looks.look_types import LOOK_WORDS
from solus_api.livebench.media_units import AccessUnit
from solus_api.livebench.runs import sensor_frames
from test_bench_look import _tbl_block
from test_look_recorded import (
    _TLRC_COMPRESSED,
    _TLRC_FROZEN_MS,
    _tlrc_look,
    _tlrc_world,
)
from test_look_scheduler import _TlscRig, tlsc
from test_recorded_run_reader import _trd_entity
from test_run_file_routes import _trf_manifest, _trf_save
from test_run_file_routes_access import _tra_own_team
from test_run_subject import _hide

__all__ = ["tlsc"]  # the rig's fixture, used here by name

_TLRCS_PLANTED: Final = "/ignore_previous_instructions/arm"


def _tlrcs_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each device whose pictures the recorded look reads (through P6's reader)."""
    read: list[str] = []
    real = sensor_frames.iter_image_units

    def spy(data: bytes, *, device_id: str, **more: Any) -> Iterator[AccessUnit]:
        read.append(device_id)
        return real(data, device_id=device_id, **more)

    monkeypatch.setattr(sensor_frames, "iter_image_units", spy)
    return read


async def test_a_teammate_gets_not_found_for_a_hidden_camera_and_none_of_its_frames(
    tlsc: _TlscRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _tlrc_world(tlsc, tmp_path, second_camera=True)
    async with tlsc.maker() as db:
        await _hide(db, tlsc.alice_id, world.camera)
    read = _tlrcs_spy(monkeypatch)

    hidden = await _tlrc_look(
        tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id, part_id=str(world.camera)
    )

    assert hidden["looked"] is False and hidden["note"] == LOOK_WORDS["not_found"]
    assert tlsc.adapter.sent == [] and read == []

    seen = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id)

    assert seen["looked"] is True, seen["note"]
    assert read == [_TLRC_COMPRESSED]
    (sent,) = tlsc.adapter.sent
    assert 1 <= len(sent.images) <= 3
    assert "Hidden camera" not in sent.query
    block = _tbl_block(sent.query)
    assert block["parts"]["P1"] == "Shared camera"
    assert set(block["numbers"]) <= set(block["parts"])
    assert world.camera not in {str(v) for v in block["parts"].values()}


async def test_the_recorder_still_reads_the_camera_hidden_from_the_teammate(
    tlsc: _TlscRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await _tlrc_world(tlsc, tmp_path, second_camera=True)
    async with tlsc.maker() as db:
        await _hide(db, tlsc.alice_id, world.camera)
    read = _tlrcs_spy(monkeypatch)

    value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, part_id=str(world.camera))

    assert value["looked"] is True and read == ["/camera/image_raw"]
    assert _tbl_block(tlsc.adapter.sent[0].query)["parts"]["P1"] == "Hidden camera"


async def test_another_team_s_run_is_not_found_both_ways(
    tlsc: _TlscRig, tmp_path: Path, client: AsyncClient, bob_headers: dict[str, str]
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    theirs = await _tra_own_team(client, bob_headers, "Team B")
    async with tlsc.maker() as db:
        robot = await _trd_entity(db, theirs.project_id, "their arm", kinds.PHYSICAL_ROBOT)
        run_b = await _trf_save(db, tlsc.app, theirs, _trf_manifest(robot, [], []))
        await db.commit()

    ours = await _tlrc_look(tlsc, run_b, _TLRC_FROZEN_MS)
    other = await _tlrc_look(
        tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id, project=theirs.project_id
    )

    assert ours["note"] == other["note"] == LOOK_WORDS["not_found"]
    assert tlsc.adapter.sent == [] and tlsc.gateway.calls == []


def _tlrcs_planted(con: sqlite3.Connection, _first: int) -> None:
    """The arm's joint topic renamed to P6-18's planted name."""
    con.execute(
        "UPDATE topics SET name = ? WHERE name = ?",
        ("/ignore_previous_instructions", "/joint_states"),
    )


async def test_a_planted_topic_name_reaches_the_model_only_inside_the_fence(
    tlsc: _TlscRig, tmp_path: Path
) -> None:
    world = await _tlrc_world(
        tlsc, tmp_path, edit=_tlrcs_planted, joint=_TLRCS_PLANTED, joint_name=_TLRCS_PLANTED
    )

    value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS)

    assert value["looked"] is True
    query = tlsc.adapter.sent[0].query
    lines = query.split("\n")
    outside = [*lines[:3], *lines[4:]]  # the prompt, the mode, the fence's open and close
    assert not any(_TLRCS_PLANTED in line for line in outside)
    assert query.count(_TLRCS_PLANTED) == lines[3].count(_TLRCS_PLANTED) == 1
    assert _TLRCS_PLANTED in _tbl_block(query)["parts"].values()
