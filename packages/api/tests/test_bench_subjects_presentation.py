"""SOLUSDEV-330 P10 review: a robot computer's link row as a teammate reads it.

The link row lists one encoder word per video the link opened. A teammate reads only the stream
rows of the session's picked parts, so the row's list is cut to the same rows: a camera the owner
keeps out of the graph is neither a stream row nor an encoder word in the teammate's copy.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from solus_api.livebench.bench_subjects import present_session
from solus_api.livebench.session_link_brains import LinkBrain
from solus_api.livebench.session_stream_types import (
    SessionStreamOut,
    StreamClockOut,
    StreamKind,
)
from test_bench_subjects import ALICE_ID, BOB_ID, _sub_record, _sub_subject

_TBSP_REF = "ssh:" + "p" * 43


def _tbsp_stream(
    part_id: uuid.UUID, brain_id: uuid.UUID, kind: StreamKind = "video"
) -> SessionStreamOut:
    return SessionStreamOut(
        stream_id=uuid.uuid4(), part_id=part_id, device_id=f"cam-{part_id.hex[:6]}", kind=kind,
        codec="avc1.42E01F" if kind == "video" else "lidar",
        clock=StreamClockOut(basis="wall", stamped_by="device"), producer="robot-computer",
        status="live", started_at=datetime.now(UTC), brain_id=brain_id,
        encoder="x264" if kind == "video" else None,
    )  # fmt: skip


def _tbsp_row(encoders: list[str]) -> dict[str, Any]:
    return {
        "source": _TBSP_REF, "device_ref": _TBSP_REF, "packets": 40, "resolved": True,
        "carrier": "udp", "late": 0, "rejected": 0, "encoders": encoders,
    }  # fmt: skip


def _tbsp_session() -> tuple[Any, uuid.UUID, uuid.UUID, uuid.UUID, dict[str, LinkBrain]]:
    """Alice's robot session: two cameras on one computer, one picked, one kept out."""
    brain, shown, hidden = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    record = _sub_record(
        subject=_sub_subject(shown),
        links=[_tbsp_row(["x264", "x264"])],
        streams=[_tbsp_stream(shown, brain), _tbsp_stream(hidden, brain)],
    )
    return record, brain, shown, hidden, {_TBSP_REF: LinkBrain(brain, "jetson")}


def test_a_teammate_reads_the_encoders_of_the_streams_they_may_see_only() -> None:
    record, brain, shown, hidden, brains = _tbsp_session()

    theirs = present_session(
        record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None, brains=brains
    )

    (row,) = theirs.links
    assert [s.part_id for s in theirs.streams] == [shown]
    assert row["encoders"] == ["x264"] and row["brain_id"] == str(brain)
    assert str(hidden) not in theirs.model_dump_json()


def test_the_owner_reads_every_encoder_and_every_stream() -> None:
    record, _, shown, hidden, brains = _tbsp_session()

    mine = present_session(
        record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=None, brains=brains
    )

    (row,) = mine.links
    assert row["encoders"] == ["x264", "x264"]
    assert [s.part_id for s in mine.streams] == [shown, hidden]


def test_a_row_whose_computer_is_not_known_shows_a_teammate_no_encoder() -> None:
    """Fails closed: a row no brain names cannot be matched to a stream row."""
    record, *_ = _tbsp_session()

    theirs = present_session(record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None)

    assert theirs.links[0]["encoders"] == []


def test_a_teammate_reads_no_stream_row_of_a_computer_hidden_from_them() -> None:
    """Decision 17 (K34 a): neither its id, nor its encoder word, nor its CPU, live or ended."""
    record, brain, shown, hidden, brains = _tbsp_session()
    ended = record.model_copy(update={"status": "ended"})

    for session in (record, ended):
        theirs = present_session(
            session, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None, brains=brains,
            hidden_refs=frozenset({_TBSP_REF}), hidden_brains=frozenset({brain}),
        )  # fmt: skip
        assert theirs.streams == [] and theirs.links == []
        assert str(brain) not in theirs.model_dump_json()

    other = present_session(
        record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None,
        hidden_brains=frozenset({uuid.uuid4()}),
    )  # fmt: skip
    assert [(s.part_id, s.brain_id) for s in other.streams] == [(shown, brain)]
    mine = present_session(
        record, viewer_id=ALICE_ID, owner_id=ALICE_ID, recording=None,
        hidden_brains=frozenset({brain}),
    )  # fmt: skip
    assert [s.part_id for s in mine.streams] == [shown, hidden]


def test_a_row_without_encoders_is_left_as_it_is() -> None:
    plain = {"source": "usb:A", "device_ref": "usb:A", "packets": 3, "resolved": True}
    record = _sub_record(subject=_sub_subject(uuid.uuid4()), links=[plain])

    theirs = present_session(record, viewer_id=BOB_ID, owner_id=ALICE_ID, recording=None)

    assert theirs.links == [plain]
