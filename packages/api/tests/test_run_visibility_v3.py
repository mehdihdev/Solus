"""SOLUSDEV-330 P4-11: a version-3 manifest as its reader may read it (P4 spec 1.8; decision 17).

`without_hidden` drops a dropped device from `devices` and its overview rows, and the revision
rows of hidden subjects; segment rows name no device, so they are kept whole (the reader decodes
only the visible devices). A device listed in `devices` is the run's whatever fell out of the
sample, so it is still its recorder's alone when no part is its. A brain named only in a revision
row is one of the record's `manifest_ids`, so the generic manifest route withholds the run's
manifest from a teammate it is hidden from. Versions 1 and 2 read as before."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, manifest_devices
from solus_api.livebench.runs.recording_types import (
    OverviewRow,
    RecordingSegment,
    RunRevision,
)
from solus_api.models import Domain, GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_run_subject import _hide, _lone_part

_TV3_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TV3_ELBOW, _TV3_SECRET = "arm/elbow", "usb:SECRET-BOARD-0001"
_TV3_LOOSE, _TV3_SILENT = "arm/loose", "usb:SILENT-BOARD-0002"
_TV3_ALICE, _TV3_BOB = uuid.uuid4(), uuid.uuid4()


def _tv3_part(entity_id: uuid.UUID, name: str, device: str) -> dict[str, Any]:
    return {"entity_id": str(entity_id), "name": name, "device_id": device}


def _tv3_packets(device: str) -> list[dict[str, Any]]:
    return [
        {
            "device_id": device,
            "timestamp": _TV3_START + timedelta(milliseconds=100 * n),
            "values": {"position": float(n)},
        }
        for n in range(2)
    ]


def _tv3_row(device: str) -> OverviewRow:
    return OverviewRow(
        device_id=device,
        signal="position",
        count=2,
        first_at=_TV3_START,
        last_at=_TV3_START + timedelta(milliseconds=100),
        min=0.0,
        max=1.0,
        lo=[0.0, None],
        hi=[1.0, None],
    )


def _tv3_segment(index: int) -> RecordingSegment:
    return RecordingSegment(
        artifact_id=uuid.uuid4(),
        index=index,
        from_at=_TV3_START + timedelta(seconds=60 * index),
        to_at=_TV3_START + timedelta(seconds=60 * index + 59),
        message_count=120,
        bytes=8192,
    )


def _tv3_revision(subject: uuid.UUID | None, what: str = "firmware_build") -> RunRevision:
    return RunRevision.model_validate(
        {"what": what, "subject_id": subject, "state": "unknown", "reason": "not recorded"}
    )


def _tv3_manifest(shown: uuid.UUID, secret: uuid.UUID, brain: uuid.UUID) -> RunManifest:
    """A version-3 run of a part the reader may see and one hidden from them, a loose device no
    part is, and a device whose packets all fell out of the sample (listed, never sampled)."""
    return RunManifest.model_validate(
        {
            "subject": {"kind": "parts", "part_ids": [str(shown), str(secret)]},
            "started_at": _TV3_START,
            "parts": [
                _tv3_part(shown, "elbow", _TV3_ELBOW),
                _tv3_part(secret, "gripper", _TV3_SECRET),
            ],
            "packets": [*_tv3_packets(_TV3_ELBOW), *_tv3_packets(_TV3_SECRET)],
            "devices": [_TV3_ELBOW, _TV3_SECRET, _TV3_LOOSE, _TV3_SILENT],
            "overview_bucket_ms": 100,
            "overview": [_tv3_row(_TV3_ELBOW), _tv3_row(_TV3_SECRET), _tv3_row(_TV3_LOOSE)],
            "segments": [_tv3_segment(0), _tv3_segment(1)],
            "revisions": [
                _tv3_revision(shown),
                _tv3_revision(secret, "config_version"),
                _tv3_revision(brain),
                _tv3_revision(None, "code_commit"),
            ],
        }
    )


def _tv3_record(**attrs: Any) -> GraphEntity:
    return GraphEntity(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        kind=run_store.RUN_KIND,
        domain=Domain.PROJECT,
        origin="system",
        name="a run",
        attrs={run_store.RECORDED_BY: str(_TV3_ALICE), **attrs},
    )


def test_without_hidden_drops_a_hidden_parts_device_rows_and_revisions_and_keeps_segments() -> None:
    shown, secret, brain = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    stored = _tv3_manifest(shown, secret, brain)

    read = run_visibility.without_hidden(stored, frozenset({secret, brain}))

    assert read.devices == [_TV3_ELBOW, _TV3_LOOSE, _TV3_SILENT]
    assert [row.device_id for row in read.overview] == [_TV3_ELBOW, _TV3_LOOSE]
    assert [row.subject_id for row in read.revisions] == [shown, None]
    assert read.segments == stored.segments
    assert _TV3_SECRET not in read.model_dump_json()
    assert str(secret) not in read.model_dump_json() and str(brain) not in read.model_dump_json()
    # a copy: the stored manifest still holds everything
    assert len(stored.devices) == 4 and len(stored.overview) == 3 and len(stored.revisions) == 4


def test_without_hidden_drops_the_devices_it_is_handed_and_keeps_every_segment_row() -> None:
    shown, secret, brain = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    stored = _tv3_manifest(shown, secret, brain)

    read = run_visibility.without_hidden(stored, frozenset(), frozenset({_TV3_LOOSE, _TV3_SILENT}))

    assert read.devices == [_TV3_ELBOW, _TV3_SECRET]
    assert [row.device_id for row in read.overview] == [_TV3_ELBOW, _TV3_SECRET]
    assert read.revisions == stored.revisions
    assert read.segments == stored.segments and len(read.segments) == 2


def test_a_device_that_fell_out_of_the_sample_is_still_its_recorders_alone() -> None:
    stored = _tv3_manifest(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    record = _tv3_record(**{run_store.REAL_SESSIONS: True})
    assert _TV3_SILENT not in {packet.device_id for packet in stored.packets}

    assert run_store.unmapped_devices(stored) == {_TV3_LOOSE, _TV3_SILENT}
    held = run_visibility.recorder_only_devices(record, stored, _TV3_BOB)
    assert held == {_TV3_LOOSE, _TV3_SILENT}
    assert run_visibility.recorder_only_devices(record, stored, _TV3_ALICE) == frozenset()
    read = run_visibility.without_hidden(stored, frozenset(), held)
    assert manifest_devices(read) == [_TV3_ELBOW, _TV3_SECRET]
    assert read.segments == stored.segments


def test_versions_one_and_two_read_as_before() -> None:
    shown, secret = uuid.uuid4(), uuid.uuid4()
    for version in (1, 2):
        stored = RunManifest.model_validate(
            {
                "schema_version": version,
                "subject": {"kind": "parts", "part_ids": [str(shown), str(secret)]},
                "started_at": _TV3_START,
                "parts": [
                    _tv3_part(shown, "elbow", _TV3_ELBOW),
                    _tv3_part(secret, "gripper", _TV3_SECRET),
                ],
                "packets": [
                    *_tv3_packets(_TV3_ELBOW),
                    *_tv3_packets(_TV3_SECRET),
                    *_tv3_packets(_TV3_LOOSE),
                ],
            }
        )
        record = _tv3_record(**{run_store.REAL_SESSIONS: True})

        assert run_store.unmapped_devices(stored) == {_TV3_LOOSE}
        assert run_visibility.recorder_only_devices(record, stored, _TV3_BOB) == {_TV3_LOOSE}
        read = run_visibility.without_hidden(stored, frozenset({secret}))
        assert {packet.device_id for packet in read.packets} == {_TV3_ELBOW, _TV3_LOOSE}
        assert (read.devices, read.overview, read.revisions, read.segments) == ([], [], [], [])


async def test_a_brain_named_only_in_a_revision_row_withholds_the_raw_manifest(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """A lone part in the graph, recorded by Alice; its brain is hers alone and is named only in
    the snapshot's firmware row. Bob reads the run, but not its saved manifest as it is stored."""
    team = await _team(client, alice_headers, bob_headers)
    part = await _lone_part(db, team.project_id, "lone board", _TV3_ELBOW)
    brain = await _lone_part(db, team.project_id, "brain", "usb:BRAIN-0001")
    await _hide(db, team.alice_id, brain.id)
    subject = {"kind": "part", "root_id": str(part.id), "part_ids": [str(part.id)]}
    info = RunSummary.model_validate(
        {
            "id": str(uuid.uuid4()),
            "subject": subject,
            "name": "Brain sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _TV3_START,
        }
    )
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _TV3_START,
            "parts": [_tv3_part(part.id, "lone board", _TV3_ELBOW)],
            "devices": [_TV3_ELBOW],
            "revisions": [_tv3_revision(brain.id)],
        }
    )
    record = run_store.new_record(team.project_id, info, team.alice_id)
    db.add(record)
    await db.flush()
    await run_store.save(
        db, app.state.artifact_store, record, info, manifest, team.alice_id, final=True
    )

    named = run_store.manifest_ids(record)
    assert named is not None and brain.id in named
    raw = team.url("artifacts", str(info.artifact_id))
    assert (await client.get(raw, headers=alice_headers)).status_code == 200
    assert (await client.get(raw, headers=bob_headers)).status_code == 404
    assert (await client.get(f"{raw}/content", headers=bob_headers)).status_code == 404
    detail = await client.get(team.url("bench", "runs", str(info.id)), headers=bob_headers)
    assert detail.status_code == 200, detail.text
    assert str(brain.id) not in detail.text
