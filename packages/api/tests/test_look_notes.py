"""SOLUSDEV-330 P7-10: the one reader of a look's note and stills (P7 spec 1.11, "The one reader").

`read_look_note` and `read_look_still` answer None for every refusal of 1.11's ordered list
(the finding unknown, another project's, not `sol_look`; the camera hidden from the viewer; for a
recorded look, the run unreadable; the artifact not the note's or a still's, of another kind or
deleted), each before a byte of a look's artifact is read. The bytes are read in the system view
only (the generic read of both kinds is refused outside it). A stored note that does not parse is
None. Outside a turn the reader binds a scope whose `viewer_id` is the viewer. Never raises.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import (
    GraphReadScope,
    bind_scope,
    current_scope,
    resolve_scope,
    system_view,
)
from solus_api.livebench.looks import look_notes
from solus_api.livebench.looks.look_evidence import keep_look
from solus_api.livebench.looks.look_notes import read_look_note, read_look_still
from solus_api.livebench.looks.look_types import (
    LookConcern,
    LookRequest,
    LookResult,
    LookStill,
    OfferedPart,
)
from solus_api.models import Artifact, ArtifactStorage, Domain, GraphEntity
from solus_api.services.artifacts import fetch_artifact_bytes
from solus_api.storage import ArtifactStore
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_run_file_routes import _trf_manifest, _trf_save
from test_run_subject import _hide

_TLN_MOMENT: Final = datetime(2026, 11, 22, 10, 0, 0, tzinfo=UTC)
_TLN_SEES: Final = "A belt hangs loose near the wrist"
_TLN_WHAT: Final = "Check the wrist belt tension"
_TLN_TTL: Final = 3600


def _tln_jpeg(index: int) -> bytes:
    return b"\xff\xd8\xff\xe0" + bytes([index]) * 900 + b"\xff\xd9"


class _TlnSpy:
    """The app's store, recording every key read."""

    def __init__(self, inner: ArtifactStore) -> None:
        self.inner, self.read = inner, list[str]()
        self.backend: ArtifactStorage = inner.backend

    async def put(self, key: str, data: bytes) -> None:
        await self.inner.put(key, data)

    async def get(self, key: str) -> bytes:
        self.read.append(key)
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)


@dataclass
class _TlnBench:
    """Alice's project: a robot, its camera and a motor; Bob is her teammate."""

    team: _Team
    robot: uuid.UUID
    camera: uuid.UUID
    motor: uuid.UUID
    store: _TlnSpy

    @property
    def project(self) -> uuid.UUID:
        return self.team.project_id

    @property
    def alice(self) -> uuid.UUID:
        return self.team.alice_id

    @property
    def bob(self) -> uuid.UUID:
        return uuid.UUID(self.team.bob["id"])


@dataclass(frozen=True)
class _TlnLook:
    finding: uuid.UUID
    note: uuid.UUID
    stills: tuple[uuid.UUID, ...]

    @property
    def keys(self) -> set[str]:
        return {str(self.note), *(str(s) for s in self.stills)}


async def _tln_part(db: AsyncSession, project: uuid.UUID, kind: str, name: str) -> uuid.UUID:
    row = GraphEntity(project_id=project, kind=kind, domain=Domain.ELECTRICAL, name=name)
    db.add(row)
    await db.commit()
    return row.id


async def _tln_bench(
    client: AsyncClient, db: AsyncSession, app: FastAPI, alice: dict[str, str], bob: dict[str, str]
) -> _TlnBench:
    team = await _team(client, alice, bob)
    robot = await _tln_part(db, team.project_id, kinds.PHYSICAL_ROBOT, "look rig")
    camera = await _tln_part(db, team.project_id, "camera", "wrist_cam")
    motor = await _tln_part(db, team.project_id, "motor", "elbow motor")
    return _TlnBench(team, robot, camera, motor, _TlnSpy(app.state.artifact_store))


def _tln_request(bench: _TlnBench, bucket: uuid.UUID, **over: Any) -> LookRequest:
    cam = OfferedPart("P1", bench.camera, "wrist_cam")
    motor = OfferedPart("P2", bench.motor, "elbow motor")
    at_us = int(_TLN_MOMENT.timestamp() * 1_000_000)
    stills = tuple(
        LookStill(at_us=at_us + n * 100_000, jpeg=_tln_jpeg(n), width=640, height=360)
        for n in range(3)
    )
    request = LookRequest(
        project_id=bench.project, team_id=uuid.UUID(bench.team.team), billed_user=bench.alice,
        bucket=bucket, recorded=False, recording_run=None, camera=cam, offered=(cam, motor),
        moment=_TLN_MOMENT, stills=stills, numbers={}, scan=None, question=None,
        trigger="finding", root_id=bench.robot,
    )  # fmt: skip
    return replace(request, **over)


async def _tln_kept(db: AsyncSession, bench: _TlnBench, request: LookRequest) -> _TlnLook:
    """A look kept as `keep_look` keeps it: its finding, its note and its stills."""
    result = LookResult("raised", _TLN_SEES, LookConcern(part="P2", what=_TLN_WHAT), 3, True)
    finding = await keep_look(db, bench.store, request, result, look_id=uuid.uuid4())
    assert finding is not None
    row = await db.get(GraphEntity, finding, populate_existing=True)
    assert row is not None
    evidence = row.attrs["evidence"]
    stills = tuple(uuid.UUID(s) for s in evidence["still_ids"])
    return _TlnLook(finding, uuid.UUID(evidence["note_id"]), stills)


async def _tln_live(db: AsyncSession, bench: _TlnBench) -> _TlnLook:
    return await _tln_kept(db, bench, _tln_request(bench, uuid.uuid4()))


async def _tln_run(db: AsyncSession, app: FastAPI, bench: _TlnBench) -> uuid.UUID:
    run = await _trf_save(db, app, bench.team, _trf_manifest(bench.robot, [], []))
    await db.commit()
    return run


async def _tln_recorded(db: AsyncSession, app: FastAPI, bench: _TlnBench) -> _TlnLook:
    run = await _tln_run(db, app, bench)
    return await _tln_kept(db, bench, _tln_request(bench, run, recorded=True))


async def _tln_note(
    db: AsyncSession, bench: _TlnBench, look: _TlnLook, viewer: uuid.UUID, **over: Any
) -> Any:
    ask: dict[str, Any] = {
        "project_id": bench.project, "viewer_id": viewer, "finding_id": look.finding,
        "ttl": _TLN_TTL, **over,
    }  # fmt: skip
    return await read_look_note(db, bench.store, **ask)


async def _tln_still(
    db: AsyncSession, bench: _TlnBench, look: _TlnLook, viewer: uuid.UUID, artifact: uuid.UUID,
    **over: Any,
) -> bytes | None:  # fmt: skip
    ask: dict[str, Any] = {
        "project_id": bench.project, "viewer_id": viewer, "finding_id": look.finding,
        "artifact_id": artifact, "ttl": _TLN_TTL, **over,
    }  # fmt: skip
    data: bytes | None = await read_look_still(db, bench.store, **ask)
    return data


async def _tln_evidence(db: AsyncSession, finding: uuid.UUID, **values: Any) -> None:
    row = await db.get(GraphEntity, finding, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, "evidence": {**row.attrs["evidence"], **values}}
    await db.commit()


@pytest.fixture
async def tln(
    client: AsyncClient,
    db: AsyncSession,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> _TlnBench:
    return await _tln_bench(client, db, app, alice_headers, bob_headers)


async def test_the_owner_reads_the_note_and_each_still(db: AsyncSession, tln: _TlnBench) -> None:
    look = await _tln_live(db, tln)

    note = await _tln_note(db, tln, look, tln.alice)
    stills = [await _tln_still(db, tln, look, tln.alice, s) for s in look.stills]

    assert note is not None and note.finding_id == look.finding and note.camera_id == tln.camera
    assert (note.sees, note.what, note.trigger) == (_TLN_SEES, _TLN_WHAT, "finding")
    assert [s.artifact_id for s in note.stills] == list(look.stills)
    assert stills == [_tln_jpeg(n) for n in range(3)]


async def test_a_teammate_reads_a_look_at_a_camera_they_see_and_a_recorded_look_of_a_run_they_read(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> None:
    live = await _tln_live(db, tln)
    recorded = await _tln_recorded(db, app, tln)

    assert await _tln_note(db, tln, live, tln.bob) is not None
    note = await _tln_note(db, tln, recorded, tln.bob)
    assert note is not None and note.finding_id == recorded.finding
    assert await _tln_still(db, tln, recorded, tln.bob, recorded.stills[0]) == _tln_jpeg(0)


# ---------------------------------------------------------------- the refusals, in order


_TlnCase = Callable[[AsyncSession, FastAPI, _TlnBench], Awaitable[tuple[bool | None, Any]]]


async def _tln_unknown(db: AsyncSession, app: FastAPI, tln: _TlnBench) -> tuple[bool | None, Any]:
    look = await _tln_live(db, tln)
    return None, replace(look, finding=uuid.uuid4())


async def _tln_other_project(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> tuple[bool | None, Any]:
    look = await _tln_live(db, tln)
    return None, (look, {"project_id": uuid.uuid4()})


async def _tln_other_rule(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> tuple[bool | None, Any]:
    look = await _tln_live(db, tln)
    row = await db.get(GraphEntity, look.finding, populate_existing=True)
    assert row is not None
    row.attrs = {**row.attrs, "rule_id": "stream_gap"}
    await db.commit()
    return None, look


async def _tln_hidden_camera(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> tuple[bool | None, Any]:
    look = await _tln_live(db, tln)
    await _hide(db, tln.alice, tln.camera)
    return True, look


async def _tln_hidden_run(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> tuple[bool | None, Any]:
    look = await _tln_recorded(db, app, tln)
    await _hide(db, tln.alice, tln.robot)
    return True, look


async def _tln_wrong_kind(
    db: AsyncSession, app: FastAPI, tln: _TlnBench
) -> tuple[bool | None, Any]:
    """The evidence's note id names a still and its still ids the note: no note is read from a
    still's row, and no still from the note's."""
    look = await _tln_live(db, tln)
    await _tln_evidence(db, look.finding, note_id=str(look.stills[0]), still_ids=[str(look.note)])
    return None, _TlnLook(look.finding, look.stills[0], (look.note, *look.stills))


async def _tln_deleted(db: AsyncSession, app: FastAPI, tln: _TlnBench) -> tuple[bool | None, Any]:
    look = await _tln_live(db, tln)
    for artifact_id in (look.note, *look.stills):
        row = await db.get(Artifact, artifact_id, populate_existing=True)
        assert row is not None
        row.deleted_at = datetime.now(UTC)
    await db.commit()
    return None, look


_TLN_CASES: Final[dict[str, _TlnCase]] = {
    "unknown": _tln_unknown,
    "other_project": _tln_other_project,
    "other_rule": _tln_other_rule,
    "hidden_camera": _tln_hidden_camera,
    "hidden_run": _tln_hidden_run,
    "wrong_kind": _tln_wrong_kind,
    "deleted": _tln_deleted,
}


@pytest.mark.parametrize(
    ("case", "reason"),
    [("unknown", "finding"), ("other_project", "finding"), ("other_rule", "finding"),
     ("hidden_camera", "camera"), ("hidden_run", "run"), ("wrong_kind", "artifact"),
     ("deleted", "artifact")],
)  # fmt: skip
async def test_each_refusal_answers_none_before_a_byte_of_the_look_is_read(
    db: AsyncSession, app: FastAPI, tln: _TlnBench, caplog: pytest.LogCaptureFixture,
    case: str, reason: str,
) -> None:  # fmt: skip
    teammate, made = await _TLN_CASES[case](db, app, tln)
    look, over = made if isinstance(made, tuple) else (made, {})
    viewer = tln.bob if teammate else tln.alice
    tln.store.read.clear()

    with caplog.at_level(logging.INFO, logger=look_notes.__name__):
        note = await _tln_note(db, tln, look, viewer, **over)
        still = await _tln_still(db, tln, look, viewer, look.stills[0], **over)

    assert (note, still) == (None, None)
    assert not set(tln.store.read) & look.keys
    refusals = [r.getMessage() for r in caplog.records if r.name == look_notes.__name__]
    assert len(refusals) == 2 and all(m.endswith(f"reason={reason}") for m in refusals)


async def test_an_artifact_that_is_not_the_looks_answers_none_unread(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_live(db, tln)
    other = await _tln_live(db, tln)
    tln.store.read.clear()

    asked = [look.note, uuid.uuid4(), other.stills[0]]
    answers = [await _tln_still(db, tln, look, tln.alice, artifact) for artifact in asked]

    assert answers == [None, None, None]
    assert not set(tln.store.read) & (look.keys | other.keys)


async def test_the_bytes_are_read_in_the_system_view_and_refused_outside_it(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_live(db, tln)
    ask: dict[str, Any] = {
        "project_id": tln.project, "requester_id": tln.alice, "ttl_seconds": _TLN_TTL,
        "max_bytes": 1 << 20,
    }  # fmt: skip

    with bind_scope(await resolve_scope(db, tln.project, tln.alice)):
        for artifact in (look.note, look.stills[0]):
            with pytest.raises(APIError) as refused:
                await fetch_artifact_bytes(db, tln.store, artifact_id=artifact, **ask)
            assert refused.value.status_code == 404
        with system_view():
            _, data = await fetch_artifact_bytes(db, tln.store, artifact_id=look.stills[0], **ask)
        still = await _tln_still(db, tln, look, tln.alice, look.stills[0])

    assert data == still == _tln_jpeg(0)


@pytest.mark.parametrize(
    "stored",
    [b"{not json", b"[]", b'{"version": 1}', b"\xff\xfe"],
)
async def test_a_stored_note_that_does_not_parse_is_none_and_logged(
    db: AsyncSession, tln: _TlnBench, caplog: pytest.LogCaptureFixture, stored: bytes
) -> None:
    look = await _tln_live(db, tln)
    await tln.store.put(str(look.note), stored)

    with caplog.at_level(logging.INFO, logger=look_notes.__name__):
        note = await _tln_note(db, tln, look, tln.alice)

    assert note is None
    assert str(look.finding) in caplog.text and "unparsed" in caplog.text


async def test_a_note_with_an_extra_key_or_another_findings_id_is_none(
    db: AsyncSession, tln: _TlnBench
) -> None:
    look = await _tln_live(db, tln)
    body = json.loads(await tln.store.get(str(look.note)))

    await tln.store.put(str(look.note), json.dumps({**body, "extra": 1}).encode())
    extra = await _tln_note(db, tln, look, tln.alice)
    await tln.store.put(
        str(look.note), json.dumps({**body, "finding_id": str(uuid.uuid4())}).encode()
    )
    stranger = await _tln_note(db, tln, look, tln.alice)
    await tln.store.put(str(look.note), json.dumps(body).encode())

    assert (extra, stranger) == (None, None)
    assert await _tln_note(db, tln, look, tln.alice) is not None


async def test_a_stored_still_that_is_not_a_jpeg_is_none(db: AsyncSession, tln: _TlnBench) -> None:
    look = await _tln_live(db, tln)
    await tln.store.put(str(look.stills[1]), b"<svg onload=1>")

    assert await _tln_still(db, tln, look, tln.alice, look.stills[1]) is None
    assert await _tln_still(db, tln, look, tln.alice, look.stills[0]) == _tln_jpeg(0)


async def test_outside_a_turn_the_reader_binds_the_viewers_scope(
    db: AsyncSession, tln: _TlnBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no scope bound, or the system view bound, the reader resolves the viewer's scope; a
    turn's scope bound as that member is used as it is."""
    look = await _tln_live(db, tln)
    await _tln_hide_bob(db, tln)
    seen: list[uuid.UUID | None] = []
    resolved: list[uuid.UUID] = []
    real = resolve_scope

    async def resolving(session: AsyncSession, project: uuid.UUID, user: uuid.UUID) -> Any:
        resolved.append(user)
        return await real(session, project, user)

    first = look_notes._ln_finding

    async def finding(session: AsyncSession, project: uuid.UUID, finding_id: uuid.UUID) -> Any:
        seen.append(current_scope(project).viewer_id)  # the scope the checks run under
        return await first(session, project, finding_id)

    monkeypatch.setattr(look_notes, "resolve_scope", resolving)
    monkeypatch.setattr(look_notes, "_ln_finding", finding)

    bare = await _tln_note(db, tln, look, tln.bob)
    with bind_scope(GraphReadScope(tln.project)):
        system = await _tln_note(db, tln, look, tln.bob)
    turn = await resolve_scope(db, tln.project, tln.bob)
    resolved.clear()
    with bind_scope(turn):
        in_turn = await _tln_note(db, tln, look, tln.bob)
        assert current_scope(tln.project) is turn

    assert (bare, system, in_turn) == (None, None, None)
    assert resolved == [] and seen == [tln.bob, tln.bob, tln.bob]
    assert await _tln_note(db, tln, look, tln.alice) is not None


async def _tln_hide_bob(db: AsyncSession, tln: _TlnBench) -> None:
    await _hide(db, tln.alice, tln.camera)


class _TlnBroken(_TlnSpy):
    async def get(self, key: str) -> bytes:
        raise RuntimeError("store down: secret detail")


async def test_the_reader_never_raises(
    db: AsyncSession, tln: _TlnBench, caplog: pytest.LogCaptureFixture
) -> None:
    look = await _tln_live(db, tln)
    broken = _TlnBroken(tln.store.inner)

    with caplog.at_level(logging.WARNING, logger=look_notes.__name__):
        note = await read_look_note(
            db, broken, project_id=tln.project, viewer_id=tln.alice, finding_id=look.finding,
            ttl=_TLN_TTL,
        )  # fmt: skip
        still = await read_look_still(
            db, broken, project_id=tln.project, viewer_id=tln.alice, finding_id=look.finding,
            artifact_id=look.stills[0], ttl=_TLN_TTL,
        )  # fmt: skip

    assert (note, still) == (None, None)
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text
