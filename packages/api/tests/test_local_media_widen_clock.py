"""SOLUSDEV-330 P5 review round 2 (R9 to R11): a camera joined to a `local_media` session by a
widen is stamped by the host, as one of its start is (docs/api/bench-sessions.md LM2, LM5).

The person starts camera A, then A and B of the same robot: the session widens. B's stream row,
its link and the clock row of a run recorded afterwards read `stamped_by` `host` (state `host`
on a wall basis), never `unknown` / `as_sent`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from test_local_media import (  # noqa: F401 — `tlm` is a fixture
    _TLM_WAIT,
    _tlm_ingested,
    _tlm_measures,
    _tlm_open,
    _tlm_packet,
    _tlm_robot,
    _tlm_until,
    _TlmRig,
    tlm,
)


def _lwc_link(record: dict[str, Any], key: str) -> dict[str, Any]:
    (link,) = [link for link in record["links"] if link["source"] == key]
    clock: dict[str, Any] = link["clock"]
    return clock


async def _lwc_stopped_clocks(rig: _TlmRig, run_id: str) -> dict[str, str]:
    stopped = await rig.client.post(rig.url("runs", run_id, "stop"), headers=rig.headers)
    assert stopped.status_code == 200, stopped.text
    await rig.app.state.write_ups.settled(uuid.UUID(run_id), _TLM_WAIT)
    detail = await rig.client.get(rig.url("runs", run_id), headers=rig.headers)
    assert detail.status_code == 200, detail.text
    clocks = detail.json()["data"]["manifest"]["clocks"]
    return {row["device_id"]: row["stamped_by"] for row in clocks}


async def test_a_camera_joined_by_a_widen_reads_host_live_and_in_a_later_run(
    tlm: _TlmRig,  # noqa: F811 — the imported fixture
    db: AsyncSession,
) -> None:
    (cam_a, key_a), (cam_b, key_b) = await _tlm_robot(tlm, 2)
    session_id = await tlm.started(cam_a)
    conn = tlm.conn(session_id)
    conn.feed(_tlm_measures(key_a, 2))
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 2, "camera A's packets")

    widened = await tlm.start(cam_a, cam_b)
    assert widened.status_code == 200, widened.text
    conn.open_stream(_tlm_open(cam_b), datetime.now(UTC))
    conn.feed(_tlm_measures(key_b, 2))
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 4, "camera B's packets")

    record = await tlm.read(session_id)
    (stream,) = [row for row in record["streams"] if row["device_id"] == key_b]
    assert stream["clock"]["stamped_by"] == "host"
    for key in (key_a, key_b):
        clock = _lwc_link(record, key)
        assert (clock["stamped_by"], clock["state"], clock["basis"]) == ("host", "host", "wall")
    rows = tlm.app.state.bench_sessions.clocks_of(tlm.team.project_id, session_id)
    assert {row.device_id: row.stamped_by for row in rows} == {key_a: "host", key_b: "host"}

    run = await tlm.client.post(
        tlm.url("runs"), headers=tlm.headers, json={"session_ids": [str(session_id)], "name": "ab"}
    )
    assert run.status_code == 201, run.text
    later = datetime.now(UTC)  # seq 2 goes on from each camera's 0 and 1: no new segment
    conn.feed([_tlm_packet(key, later, 2, brightness=50.0) for key in (key_a, key_b)])
    await _tlm_until(lambda: _tlm_ingested(tlm, session_id) == 6, "both cameras' run packets")

    assert await _lwc_stopped_clocks(tlm, run.json()["data"]["id"]) == {
        key_a: "host",
        key_b: "host",
    }
