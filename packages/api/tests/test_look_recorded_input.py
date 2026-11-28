"""SOLUSDEV-330 review round 1 (P7 B13 (a), (b)): a recorded look's input and its own finding.

- The request names the device whose scan the look used (`scan_device`, kept in the stored note
  only), findings 1 and 3.
- A recorded look's finding bucket carries the asker: a teammate's look on a camera the recorder
  already raised on makes its OWN row; the recorder's row, its count, last_seen and note, and
  her dismissal stay untouched (finding 8, the look's half).
- No pooled connection sits idle in a transaction across the decoder child (finding 15).
- Only a 404 while building is `not_found`; any other error is `failed`, logged as a warning
  with its code (finding 29).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench.looks import look_recorded
from solus_api.livebench.looks.look_recorded import recorded_look_request
from solus_api.livebench.looks.look_types import (
    DecodedStill,
    DecodeRequest,
    LookRequest,
)
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_look_recorded import (
    _TLRC_CONCERN,
    _TLRC_FROZEN_MS,
    _TLRC_SPREAD_US,
    _TLRC_TTL,
    _TLRC_VIDEO_AT_MS,
    _tlrc_h264_run,
    _tlrc_look,
    _tlrc_request,
    _tlrc_stored,
    _tlrc_us,
    _tlrc_world,
)
from test_look_scheduler import _tlsc_jpeg, _TlscRig, tlsc
from test_recorded_run_reader import _TRD_START

__all__ = ["tlsc"]  # the rig's fixture, used here by name


async def _tlri_row(rig: _TlscRig, finding: uuid.UUID) -> GraphEntity:
    async with rig.maker() as db:
        row = await db.get(GraphEntity, finding, populate_existing=True)
        assert row is not None
        return row


async def test_the_request_names_the_device_whose_scan_the_look_used(
    tlsc: _TlscRig, tmp_path: Path
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    lidars = {r.device_id for r in (await _tlrc_stored(tlsc, world.run_id)).sensors
              if r.kind == "lidar"}  # fmt: skip

    request = await _tlrc_request(tlsc, world.run_id, _TLRC_FROZEN_MS)

    assert isinstance(request, LookRequest) and request.scan is not None
    assert request.scan_device is not None and request.scan_device in lidars


async def test_a_teammate_s_look_on_the_recorder_s_camera_makes_its_own_row(
    tlsc: _TlscRig, tmp_path: Path
) -> None:
    """Alice raises first; Bob's look on the same camera and part is his own row. Alice then
    dismisses hers; Bob's next look bumps his row only, and hers stays dismissed."""
    world = await _tlrc_world(tlsc, tmp_path)
    tlsc.adapter.answer = _TLRC_CONCERN
    hers_value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS)
    hers = await _tlri_row(tlsc, uuid.UUID(hers_value["finding_id"]))

    his_value = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id)
    his_id = uuid.UUID(his_value["finding_id"])
    after = await _tlri_row(tlsc, hers.id)

    assert his_id != hers.id
    assert (after.attrs["count"], after.attrs["last_seen"]) == (1, hers.attrs["last_seen"])
    assert after.attrs["evidence"] == hers.attrs["evidence"]
    async with tlsc.maker() as db:
        row = await db.get(GraphEntity, hers.id, populate_existing=True)
        assert row is not None
        row.attrs = {**row.attrs, "status": "dismissed"}
        await db.commit()
    await tlsc.clock.advance(6)  # the guards' spacing
    again = await _tlrc_look(tlsc, world.run_id, _TLRC_FROZEN_MS, user=tlsc.bob_id)

    assert again["finding_id"] == str(his_id)
    assert (await _tlri_row(tlsc, his_id)).attrs["count"] == 2
    kept = await _tlri_row(tlsc, hers.id)
    assert (kept.attrs["status"], kept.attrs["count"]) == ("dismissed", 1)
    assert kept.attrs["evidence"]["note_id"] == hers.attrs["evidence"]["note_id"]


@dataclass
class _TlriDecoder:
    """A decoder double that records whether the request's session held a transaction."""

    db: AsyncSession
    answer: Any
    in_transaction: list[bool] = field(default_factory=list)

    async def decode(self, request: DecodeRequest) -> Any:
        self.in_transaction.append(self.db.in_transaction())
        return self.answer


async def test_no_transaction_is_open_while_the_decoder_runs(tlsc: _TlscRig) -> None:
    run, camera, _, _ = await _tlrc_h264_run(tlsc)
    at_us = _tlrc_us(_TRD_START) + _TLRC_VIDEO_AT_MS * 1000
    want = (at_us - _TLRC_SPREAD_US, at_us, at_us + _TLRC_SPREAD_US)
    stills = tuple(DecodedStill(t, _tlsc_jpeg((320, 180)), 320, 180) for t in want)

    async with tlsc.maker() as db:
        decoder = _TlriDecoder(db, stills)
        request = await recorded_look_request(
            db, tlsc.app.state.artifact_store, project_id=tlsc.project, team_id=tlsc.team_id,
            viewer_id=tlsc.alice_id, run_id=run, at_ms=_TLRC_VIDEO_AT_MS, part_id=None,
            question=None, decoder=decoder, ttl=_TLRC_TTL,
        )  # fmt: skip

    assert decoder.in_transaction == [False]
    assert isinstance(request, LookRequest) and request.camera.part_id == camera
    assert len(request.stills) == 3 and request.numbers  # the reads after the decode still work


async def test_a_readable_run_whose_manifest_cannot_load_is_failed_and_warned(
    tlsc: _TlscRig, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    world = await _tlrc_world(tlsc, tmp_path)
    async with tlsc.maker() as db:
        entity = await db.get(GraphEntity, world.run_id, populate_existing=True)
        assert entity is not None
        entity.attrs = {k: v for k, v in entity.attrs.items() if k != "checkpoint_id"}
        await db.commit()

    with caplog.at_level(logging.INFO, logger=look_recorded.__name__):
        answer = await _tlrc_request(tlsc, world.run_id, _TLRC_FROZEN_MS)
        unknown = await _tlrc_request(tlsc, uuid.uuid4(), _TLRC_FROZEN_MS)

    assert (answer, unknown) == ("failed", "not_found")
    warned = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warned) == 1 and "checkpoint_unavailable" in warned[0].getMessage()
    assert str(world.run_id) in warned[0].getMessage()
