"""SOLUSDEV-330 P5-19 — the P5 server acceptance: a camera on this computer, through the routes.

Every scenario drives the app as the desktop does: a camera part made through
`POST /hardware/entities` (P5-11's fixture), a `local_media` session through `POST /bench/sessions`,
the media socket (P5-15) carrying the app's measure packets and synthetic access units, Record and
Stop through `/bench/runs`, the limits set through onboarding's config route, and the reads a
member, a teammate and another team make:

    the socket -> the session's pump -> the one ingest -> the window evaluator (the real rules) ->
    raise_finding -> the narrator; the socket -> the run's video sink -> filed video segments ->
    the checkpoint -> the run detail, the frames route, the write-up and the stopped notice

The evaluators are real (`SIGNAL_RULES`) and ticked by the test. Measures are stamped on a clock of
their own, 5 Hz from the present on, so seconds of stretches are sent at once: it runs ahead of the
wall (`MEDIA_CLOCK_AHEAD_SECONDS` patched in `session_stream_types`; a session's first packet is
within 5 s of its arrival, so the session clock reads it `host`, as sent) and the evaluators' `now`
follows it, moved on by `ahead` so a stream's silence needs no real wait. No camera, no device, no
server, no network.

Model calls: ONE scripted provider adapter answers every purpose (the narrator, the write-up, the
SOL runner); each scenario counts the gateway's ledger rows by purpose, checks they are the
adapter's calls, all billed to the owner, and prints them with what it saw.
"""

from __future__ import annotations

import asyncio
import functools
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import anyio.from_thread
import pytest
from conftest import ALICE, BOB, bearer
from fastapi import FastAPI
from fixtures.fake_systems import FakeSolSystems
from httpx import Response
from solus_api.agent.finding_narration import Narrator
from solus_api.agent.runtime import LlmRunner
from solus_api.graph import kinds
from solus_api.graph.codec import to_wire
from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench import session_stream_types as sst
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.findings.measure_limits import MEASURE_SET_IN
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.runs import capture as capture_module
from solus_api.livebench.runs import run_video_recorder
from solus_api.livebench.runs.capture import Capture
from solus_api.livebench.runs.video_frames import read_frames_body
from solus_api.livebench.sessions import SessionManager, SessionView
from solus_api.models import (
    Artifact,
    CreditLedger,
    DataEvent,
    GraphEntity,
    ToolConfirmation,
    utcnow,
)
from solus_api.orchestration import gateway
from solus_api.orchestration.providers import Usage
from solus_api.routers import sol, sol_bench_notice
from solus_api.services.artifacts import RUN_SENSOR_TOOL
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import TestClient, WebSocketTestSession
from test_media_socket import TmsRig, _tms_setup, _tms_teardown, _tms_unit, tms_closed
from test_media_socket import tms_next as tms_next
from test_media_socket_bounds import _tmsb_two_cameras
from test_run_subject import _hide, _lone_part
from test_sessions import FakeConn
from test_sim_acceptance import _fund  # type: ignore[import-not-found]  # not on mypy's path
from test_sim_acceptance import _no_real_provider as _no_real_provider  # autouse, this module too
from test_sol_bench_notice_write_up import _tnw_open_gate, _tnw_said

_BCA_ALICE: Final = bearer(**ALICE)
_BCA_BOB: Final = bearer(**BOB)
_BCA_CAROL: Final = bearer(sub="00000000-0000-0000-0000-0000000000c5", email="carol@example.com")
_BCA_PERIOD: Final = timedelta(milliseconds=200)  # the app's measure tap, 5 Hz
_BCA_FPS: Final = 15  # frames a second; a key unit every second (ruling 2)
_BCA_FRAME: Final = timedelta(microseconds=66_667)
_BCA_AHEAD: Final = timedelta(seconds=120)  # how far ahead of the wall the socket takes a time
_BCA_UNITS: Final = {
    "brightness": "%",
    "frame_rate": "Hz",
    "frame_signature": "id",
    "scene_change": "%",
}
_BCA_SAVED: Final = "Session saved. I wrote this from what the session had: {parts}."
_BCA_PROVIDERS: Final = ("anthropic", "openai", "google")
_BCA_REPORT: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _bca_print_camera_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None or not _BCA_REPORT:
        return
    for line in ("", "P5-19 camera acceptance", *_BCA_REPORT):
        reporter.write_line(line)


class _BcaModel:
    """The one scripted provider adapter: every purpose, a reply no reader parses (the fixed lines
    stand, nothing is annotated); every call counted."""

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, model_name: str, query: str, **_: Any) -> AsyncIterator[str | Usage]:
        self.calls += 1
        yield "{}"
        yield Usage(tokens_in=5, tokens_out=2)

    def adapters(self) -> dict[str, Any]:
        return {name: self for name in _BCA_PROVIDERS}


class _BcaJudge(WindowEvaluator):
    """The real evaluator, keeping the ticker task the session starts (its sleep never wakes)."""

    task: asyncio.Task[None] | None = None

    def start(self, view: SessionView) -> asyncio.Task[None]:
        self.task = super().start(view)
        return self.task


async def _bca_never(seconds: float) -> None:
    await asyncio.Event().wait()


def _bca_poll(done: Callable[[], bool], what: str, seconds: float = 10.0) -> None:
    """Wait on the test's thread (routes may be called) until `done`."""
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _bca_data(response: Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()["data"]


@dataclass
class _BcaRig:
    """The media socket's rig (P5-15) with real evaluators, the narrator and one scripted model."""

    rig: TmsRig
    model: _BcaModel
    narrator: Narrator
    judges: dict[uuid.UUID, tuple[_BcaJudge, SessionView]] = field(default_factory=dict)
    stamp: datetime = field(default_factory=utcnow)  # the next measure's time
    ahead: timedelta = timedelta(0)
    sent: dict[uuid.UUID, int] = field(default_factory=dict)
    seq: int = 0

    def judge(self, view: SessionView) -> _BcaJudge:
        state = self.rig.app.state
        built = _BcaJudge(
            state.telemetry_plumbing._buffer,
            state.sessionmaker,
            state.envelope_cache,
            SIGNAL_RULES,
            state.bench_events,
            on_raised=self.narrator.bound(view),
            artifacts=state.artifact_store,
            artifact_ttl_seconds=state.settings.artifact_ttl_seconds,
            now=lambda: max(utcnow(), self.stamp) + self.ahead,
            sleep=_bca_never,
        )
        self.judges[view.session_id] = (built, view)
        return built

    def measures(
        self,
        ws: WebSocketTestSession,
        session_id: uuid.UUID,
        count: int,
        *,
        key: str | None = None,
        brightness: float = 50.0,
        rate: float = 15.0,
        signature: int | None = None,
    ) -> list[datetime]:
        """One `packets` frame of `count` measure packets at 5 Hz on the measure clock (a changing
        signature unless one is given), and wait until the session ingested them."""
        stamps = [self.stamp + _BCA_PERIOD * n for n in range(count)]
        assert stamps[-1] - utcnow() < _BCA_AHEAD  # within the socket's patched clock window
        packets = []
        for n, at in enumerate(stamps):
            values = {
                "brightness": brightness,
                "frame_rate": rate,
                "frame_signature": float(self.seq + n if signature is None else signature),
                "scene_change": 2.0,
            }
            packet = TelemetryPacket(
                device_id=key or self.rig.key,
                timestamp=at,
                values=values,
                units=_BCA_UNITS,
                seq=self.seq + n,
            )
            packets.append(to_wire(packet))
        self.stamp, self.seq = stamps[-1] + _BCA_PERIOD, self.seq + count
        ws.send_json({"type": "packets", "packets": packets})
        self.sent[session_id] = self.sent.get(session_id, 0) + count
        total = self.sent[session_id]
        self.rig.until(lambda: self.rig.ingested(session_id) == total, "the measures")
        return stamps

    def tick(self, session_id: uuid.UUID) -> list[uuid.UUID]:
        judge, view = self.judges[session_id]
        return self.rig.call(lambda: judge.tick(view))

    def checks(self, session_id: uuid.UUID) -> dict[str, Any]:
        url = self.rig.url("sessions", str(session_id), "checks")
        (part,) = _bca_data(self.rig.client.get(url, headers=_BCA_ALICE))["parts"]
        return dict(part)

    def limit(self, part_id: uuid.UUID, **values: float) -> None:
        """The person's click: the keys into `component.limits.values`, provenance `user`, through
        onboarding's config route with the version read as If-Match."""
        client, url = self.rig.client, self.rig.team.url("hardware", "entities", str(part_id))
        read = _bca_data(client.get(f"{url}/config", headers=_BCA_ALICE))
        config, component = read["config"], read["config"]["component"]
        held = (component.get("limits") or {}).get("values", {})
        provenance = {
            **config["provenance"],
            **{f"component.limits.values.{name}": {"by": "user"} for name in values},
        }
        limits = {"values": {**held, **values}}
        body = {**config, "component": {**component, "limits": limits}, "provenance": provenance}
        headers = {**_BCA_ALICE, "If-Match": str(read["version"])}
        _bca_data(client.put(f"{url}/config", headers=headers, json={"config": body}))

    def findings(
        self, session_id: uuid.UUID, rule_id: str
    ) -> list[tuple[uuid.UUID, dict[str, Any]]]:
        """The session's findings of `rule_id` (their bucket is the session): id and evidence."""

        async def read(db: AsyncSession) -> list[tuple[uuid.UUID, dict[str, Any]]]:
            rows = await db.scalars(
                select(GraphEntity).where(
                    GraphEntity.project_id == self.rig.project_id,
                    GraphEntity.kind == kinds.FINDING,
                )
            )
            return [
                (row.id, dict(row.attrs["evidence"]))
                for row in rows
                if row.attrs.get("rule_id") == rule_id
                and row.attrs["evidence"].get("session_id") == str(session_id)
            ]

        return self.rig.db(read)

    def count(self, model: Any, *where: Any) -> int:
        async def read(db: AsyncSession) -> int:
            return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)

        return self.rig.db(read)

    def ledger(self) -> dict[str, int]:
        """The gateway's usage rows by purpose; each is the owner's."""

        async def read(db: AsyncSession) -> list[tuple[uuid.UUID | None, dict[str, Any]]]:
            rows = await db.execute(select(CreditLedger.user_id, CreditLedger.attrs))
            return [(user, dict(attrs)) for user, attrs in rows.tuples() if "purpose" in attrs]

        rows = self.rig.db(read)
        assert {user for user, _ in rows} <= {self.rig.team.alice_id}  # billed to the owner
        purposes: dict[str, int] = {}
        for _, attrs in rows:
            purposes[attrs["purpose"]] = purposes.get(attrs["purpose"], 0) + 1
        return purposes

    def told(self, scenario: str, saw: str, expected: dict[str, int]) -> None:
        """The scenario's calls by purpose: the scripted adapter's, as the ledger counts them. A
        call's usage row is committed after the adapter answered, so each is waited for."""
        _bca_poll(lambda: sum(self.ledger().values()) >= self.model.calls, "the usage rows")
        purposes = self.ledger()
        assert purposes == expected and sum(purposes.values()) == self.model.calls, purposes
        _BCA_REPORT.append(f"  {scenario:<26} {saw}; model calls by purpose {purposes or '{}'}")

    def run(self, run_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        detail = self.rig.client.get(self.rig.url("runs", run_id), headers=headers or _BCA_ALICE)
        return dict(_bca_data(detail))

    def frames(self, run_id: str, artifact: str, query: str, headers: dict[str, str]) -> Response:
        url = self.rig.url("runs", run_id, "sensors", artifact, "frames")
        answer: Response = self.rig.client.get(url + query, headers=headers)
        return answer

    def stop_run(self, run_id: str) -> None:
        _bca_data(self.rig.client.post(self.rig.url("runs", run_id, "stop"), headers=_BCA_ALICE))

    def written(self, run_id: str) -> dict[str, Any]:
        _bca_poll(lambda: self.run(run_id)["write_up"]["state"] == "written", "the write-up")
        return dict(self.run(run_id)["write_up"])

    def notice(self, run_id: str) -> str:
        """Alice's `stopped` notice of the run, in a chat of her own."""
        client, chats = self.rig.client, self.rig.team.url("sol", "conversations")
        chat = _bca_data(client.post(chats, headers=_BCA_ALICE, json={"title": "Chat"}), 201)
        body = {"notice": {"kind": "bench", "event": "stopped", "ref": run_id}}
        url = f"{chats}/{chat['id']}/messages"
        return _tnw_said(client.post(url, headers=_BCA_ALICE, json=body))


async def _bca_teardown(app: FastAPI, narrator: Narrator) -> None:
    await narrator.aclose()
    await _tms_teardown(app)


@pytest.fixture
def bca(
    make_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[_BcaRig]:
    # the measure clock and 90 s of video sent in seconds (the module docstring)
    monkeypatch.setattr(sst, "MEDIA_CLOCK_AHEAD_SECONDS", _BCA_AHEAD.total_seconds())
    app = make_app(
        artifact_local_root=str(tmp_path / "artifacts"),
        bench_recording_spool_dir=tmp_path / "spool",
    )
    model = _BcaModel()
    complete = functools.partial(gateway.complete, adapters=model.adapters())
    monkeypatch.setattr(app.state.write_ups, "complete", complete)
    app.state.agent_runner = LlmRunner(adapters=model.adapters())
    app.state.sol_systems = FakeSolSystems()
    monkeypatch.setattr(sol, "check_frequency_cap", _tnw_open_gate)
    for table in ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings"):
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    # the debounce short; at most one call a robot every 60 s, as the app's own narrator
    narrator = Narrator(
        complete, app.state.sessionmaker, app.state.secret_store, None, None, debounce_seconds=0.05
    )
    with anyio.from_thread.start_blocking_portal() as portal:
        client = TestClient(app)
        client.portal = portal
        team, camera, key = portal.call(_tms_setup, app)
        portal.call(_fund, app.state.sessionmaker, team.alice_id)
        manager: SessionManager = app.state.bench_sessions
        real = manager._evaluator_factory
        assert real is not None
        rig = TmsRig(app, client, portal, team, camera, key, real)
        bench = _BcaRig(rig, model, narrator)
        monkeypatch.setattr(manager, "_evaluator_factory", bench.judge)
        try:
            yield bench
        finally:
            portal.call(_bca_teardown, app, narrator)


def _bca_units(ws: WebSocketTestSession, start: datetime, count: int) -> None:
    """`count` access units at 15 fps from `start`, a key unit every second."""
    for n in range(count):
        ws.send_bytes(_tms_unit(start + _BCA_FRAME * n, key=n % _BCA_FPS == 0))


def _bca_recording(bca: _BcaRig, ws: WebSocketTestSession, session_id: uuid.UUID) -> str:
    """Measures first (a run records what resolved), then Record: `record` on."""
    bca.measures(ws, session_id, 2)
    run_id = bca.rig.record(session_id)
    assert tms_next(ws, 1.0) == {"type": "record", "on": True}
    return run_id


def _bca_taken(bca: _BcaRig, session_id: uuid.UUID, units: int) -> None:
    conn = bca.rig.conn(session_id)
    bca.rig.until(lambda: conn.streams.rows()[-1].units == units, f"{units} units taken")


def _bca_cameras(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in run["manifest"]["sensors"] if row["kind"] == "camera"]


# ---------------------------------------------------------------------------- 1. no limits


def test_1_one_camera_with_no_limits_names_the_limits_it_needs(bca: _BcaRig) -> None:
    rig = bca.rig
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        rig.opened(ws)
        bca.measures(ws, session_id, 10)  # two seconds at 5 Hz
        bca.tick(session_id)
        part = bca.checks(session_id)

    unmet = {(row["rule_id"], row["name"]): row for row in part["unmet"]}
    for quantity, key in (
        ("brightness", "brightness_min_pct"),
        ("frame_rate", "frame_rate_min_hz"),
    ):
        row = unmet["sensor_out_of_range", f"{quantity}.limit"]
        assert row["set_in"] == MEASURE_SET_IN[quantity] and key in row["set_in"]
    # only the two limit rows: the actuator rules read no channel a camera has, so they are set
    # aside (P5b, decision 33) and list nothing
    assert set(unmet) == {
        ("sensor_out_of_range", "brightness.limit"),
        ("sensor_out_of_range", "frame_rate.limit"),
    }
    assert part["set_aside"] == 11
    camera_rules = {"sensor_out_of_range", "sensor_frozen"}
    channels = {row["name"]: row["unit"] for row in part["channels"]}
    assert channels == {"brightness": "%", "frame_rate": "Hz", "frame_signature": "id",
                        "scene_change": "%"}  # fmt: skip
    assert all(channels.values())  # the Units chip: every channel carries its unit
    names = sorted(name for rule, name in unmet if rule in camera_rules)
    saw = f"camera rules unmet {names}; {part['set_aside']} rules set aside"
    bca.told("1 one camera, no limits", saw, {})


# ---------------------------------------------------------------------------- 2. limits


def _bca_judged(part: dict[str, Any]) -> dict[str, bool]:
    return {f"{ref['quantity']}.{ref['slot']}": ref["judged"] for ref in part["references"]}


def test_2_limits_set_by_the_person_judge_dark_slow_and_frozen_pictures(bca: _BcaRig) -> None:
    rig = bca.rig
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        rig.opened(ws)
        bca.measures(ws, session_id, 15)
        bca.tick(session_id)

        bca.limit(rig.camera, brightness_min_pct=25)
        bca.measures(ws, session_id, 15)
        bca.tick(session_id)
        part = bca.checks(session_id)
        assert _bca_judged(part)["brightness.limit"] is True
        unmet = {row["name"] for row in part["unmet"] if row["rule_id"] == "sensor_out_of_range"}
        assert unmet == {"frame_rate.limit"}  # per quantity: the stated one is judged

        bca.measures(ws, session_id, 15, brightness=10.0)  # dark, the picture moving
        bca.tick(session_id)
        ((dark, first),) = bca.findings(session_id, "sensor_out_of_range")
        assert (first["quantity"], first["side"], first["causes"]) == ("brightness", "lower", [])
        rig.until(lambda: bca.model.calls == 1, "the narrator's call")

        bca.limit(rig.camera, frame_rate_min_hz=10)
        bca.measures(ws, session_id, 15, brightness=10.0, rate=5.0)  # dark and slow
        bca.tick(session_id)
        ((same, latest),) = bca.findings(session_id, "sensor_out_of_range")
        assert same == dark and latest["quantity"] == "frame_rate"
        assert [row["quantity"] for row in latest["breaches"]] == ["frame_rate", "brightness"]

        bca.measures(ws, session_id, 15, signature=777)  # the same picture, bright and fast
        bca.tick(session_id)
        ((frozen, still),) = bca.findings(session_id, "sensor_frozen")
        assert (still["quantity"], still["causes"], still.get("also")) == (
            "frame_signature",
            [],
            None,
        )

        bca.measures(ws, session_id, 15, brightness=10.0, signature=777)  # frozen and dark
        bca.tick(session_id)
        ((again, both),) = bca.findings(session_id, "sensor_frozen")
        ((_, kept),) = bca.findings(session_id, "sensor_out_of_range")
        assert again == frozen and both["also"] == ["sensor_out_of_range"]
        assert kept["quantity"] == "frame_rate"  # not raised on its own while frozen

    updated = bca.count(DataEvent, DataEvent.event_type == "hardware.config_updated")
    assert updated == 2 and bca.count(ToolConfirmation) == 0  # once a save, no card
    manager: SessionManager = rig.app.state.bench_sessions
    assert manager.model_calls(rig.project_id, session_id) == {"narrator": 1}
    saw = "out_of_range brightness then frame_rate (one row), frozen with also"
    bca.told("2 limits by the person", saw, {"narration": 1})


# ---------------------------------------------------------------------------- 3. the stream ends


def test_3_a_stream_that_ends_while_the_session_lives_raises_a_gap(bca: _BcaRig) -> None:
    rig = bca.rig
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        stream_id = rig.opened(ws)["stream_id"]
        bca.measures(ws, session_id, 15)
        bca.tick(session_id)
        ws.close(4000, "capture ended")  # the camera stopped; the session lives
    rig.until(lambda: rig.conn(session_id).streams.rows()[0].status == "ended", "the end")

    ticks = 0
    while not bca.findings(session_id, "stream_gap") and ticks < 3:
        bca.ahead, ticks = bca.ahead + timedelta(seconds=1), ticks + 1
        bca.tick(session_id)
    ((_, gap),) = bca.findings(session_id, "stream_gap")
    assert gap["channel"] in _BCA_UNITS and rig.session(session_id)["status"] == "active"
    row = rig.row(session_id, stream_id)
    assert (row["status"], row["end_reason"]) == ("ended", "closed")  # ended, not removed
    rig.stop(session_id)
    assert rig.row(session_id, stream_id)["end_reason"] == "closed"  # the stop keeps it
    rig.until(lambda: bca.model.calls == 1, "the narrator's call")

    bca.ahead = timedelta(0)
    second = rig.start()  # the last camera off the bench: its session stops first
    with rig.socket(second) as ws:
        last = rig.opened(ws)["stream_id"]
        bca.measures(ws, second, 15)
        bca.tick(second)
        rig.stop(second)
        assert tms_closed(ws) == 1000
    judge, _ = bca.judges[second]
    assert judge.task is not None and judge.task.done()  # cancelled before any await
    assert rig.row(second, last)["end_reason"] == "session_ended"
    assert bca.findings(second, "stream_gap") == []
    bca.told("3 the stream ends", f"gap after {ticks} ticks; a stop first: none", {"narration": 1})


def test_3_a_camera_taken_off_on_purpose_raises_no_gap_and_is_judged_again(bca: _BcaRig) -> None:
    rig = bca.rig
    session_id = rig.start()
    for close in ((1000, None), (4000, "capture ended")):  # on purpose, then the camera stopped
        with rig.socket(session_id) as ws:  # the second: no new start, the session lives
            rig.opened(ws)
            bca.measures(ws, session_id, 15)
            bca.tick(session_id)
            ws.close(*close)  # read by the socket before the client's own exit closes it again
            rig.until(lambda: rig.conn(session_id).streams.rows()[-1].status == "ended", "end")
        for _ in range(3):
            bca.ahead += timedelta(seconds=1)
            bca.tick(session_id)
        gaps = len(bca.findings(session_id, "stream_gap"))
        assert gaps == (0 if close[0] == 1000 else 1), close  # at rest, then judged again
    rig.until(lambda: bca.model.calls == 1, "the narrator's call")
    bca.told("3 taken off on purpose", "1000: no gap; 4000 after it: the gap", {"narration": 1})


# ---------------------------------------------------------------------------- 4. Record to Stop


def _bca_key_at(start: datetime, from_ms: int, units: int) -> datetime:
    """The last key unit at or before `from_ms` after `start` of `_bca_units`."""
    target = start + timedelta(milliseconds=from_ms)
    keys = [start + _BCA_FRAME * n for n in range(0, units, _BCA_FPS)]
    return max(at for at in keys if at <= target)


def _bca_said(write_up: dict[str, Any]) -> str:
    blocks = write_up["blocks"].values()
    return " ".join(line["text"] for lines in blocks for line in lines or ()).lower()


def test_4_record_to_stop_files_the_video_and_reads_it_back(
    bca: _BcaRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # a segment a key unit
    rig, units = bca.rig, 90 * _BCA_FPS  # about 90 s at 15 fps, sent in a few seconds
    bca.limit(rig.camera, brightness_min_pct=25)
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        rig.opened(ws)
        run_id = _bca_recording(bca, ws, session_id)
        start = datetime.fromisoformat(bca.run(run_id)["summary"]["started_at"])
        _bca_units(ws, start, units)
        bca.stamp = max(bca.stamp, start + timedelta(milliseconds=1300))
        bca.measures(ws, session_id, 4, brightness=10.0)  # dark, past the second key unit
        bca.tick(session_id)
        ((_, dark),) = bca.findings(session_id, "sensor_out_of_range")
        rig.until(lambda: bca.model.calls == 1, "the narrator's call")
        _bca_taken(bca, session_id, units)
        bca.stop_run(run_id)
        assert tms_next(ws, 2.0) == {"type": "record", "on": False}
    write_up, run = bca.written(run_id), bca.run(run_id)

    cameras = sorted(_bca_cameras(run), key=lambda row: row["segment"]["from_at"])
    assert len(cameras) == 90 and all(row["device_id"] == rig.key for row in cameras)
    segment = cameras[0]["segment"]
    assert (segment["codec"], segment["producer"]) == (sst.MEDIA_CODEC, sst.MEDIA_PRODUCER)
    assert (segment["width"], segment["height"]) == (640, 360)
    assert sum(row["segment"]["frame_count"] for row in cameras) == units
    recording, ids = run["recording"], [uuid.UUID(row["artifact_id"]) for row in cameras]
    stored = rig.db(lambda db: _bca_sizes(db, ids))
    assert recording["sensor_bytes"] == sum(stored) and recording["sensor_dropped"] == 0

    seen = datetime.fromisoformat(dark["window_end"])
    from_ms = (seen - start) // timedelta(milliseconds=1)
    holding = [row for row in cameras if datetime.fromisoformat(row["segment"]["from_at"]) <= seen]
    answer = bca.frames(run_id, holding[-1]["artifact_id"], f"?from_ms={from_ms}", _BCA_ALICE)
    assert answer.status_code == 200, answer.text
    (unit,) = read_frames_body(answer.content)[1]
    assert unit.key and unit.capture_us == _bca_us(_bca_key_at(start, from_ms, units))

    assert not [word for word in ("video", "camera") if word in _bca_said(write_up)]
    said = bca.notice(run_id)
    assert said.startswith(_BCA_SAVED.format(parts="1 part, 1 camera"))
    manager: SessionManager = rig.app.state.bench_sessions
    assert manager.model_calls(rig.project_id, session_id) == {"narrator": 1}
    assert rig.db(lambda db: _bca_run_calls(db, run_id)) == {"narrator": 1, "summary": 1}
    saw = f"{len(cameras)} segments, {recording['sensor_bytes']} bytes, key at {from_ms} ms"
    bca.told("4 record to stop", saw, {"narration": 2})  # the narrator's and the summary's


async def _bca_run_calls(db: AsyncSession, run_id: str) -> dict[str, int]:
    """The run's model ledger: its sessions' calls while it recorded, and its write-up's."""
    record = await db.get(GraphEntity, uuid.UUID(run_id))
    assert record is not None
    return dict(record.attrs.get("model_calls") or {})


def _bca_us(at: datetime) -> int:
    return (at - datetime(1970, 1, 1, tzinfo=at.tzinfo)) // timedelta(microseconds=1)


async def _bca_sizes(db: AsyncSession, ids: list[uuid.UUID]) -> list[int]:
    rows = await db.scalars(select(Artifact).where(Artifact.id.in_(ids)))
    found = list(rows)
    assert len(found) == len(ids)
    assert all(row.retained and row.source_tool == RUN_SENSOR_TOOL for row in found)
    return [row.size_bytes or 0 for row in found]


# ---------------------------------------------------------------------------- 5. who reads it


def _bca_ids(response: Response) -> set[str]:
    return {str(row["id"]) for row in _bca_data(response)}


def test_5_a_teammate_and_another_team_read_none_of_a_hidden_camera(bca: _BcaRig) -> None:
    """A robot holding two cameras, one kept out of the graph by Alice: its session names the
    hidden part, so it is hidden from Bob whole; the run's root is not, so he reads the run
    without that camera and with the video totals of only the camera he sees (P5b, decision
    34; `run_visibility.video_sight`). A lone hidden
    camera's run would be unknown to him whole (P4: a run with a hidden root)."""
    rig, team = bca.rig, bca.rig.team
    secret, secret_key = rig.call(lambda: _tmsb_two_cameras(rig))  # rig.camera: the other one
    rig.db(lambda db: _hide(db, team.alice_id, secret))
    session_id = rig.start(rig.camera, secret)
    with rig.socket(session_id) as one, rig.socket(session_id) as two:
        rig.opened(one, secret)
        rig.opened(two)
        bca.measures(one, session_id, 2, key=secret_key)
        bca.measures(two, session_id, 2)
        run_id = rig.record(session_id)
        for ws in (one, two):
            assert tms_next(ws, 1.0) == {"type": "record", "on": True}
            _bca_units(ws, utcnow(), 2 * _BCA_FPS)
        streams = rig.conn(session_id).streams
        rig.until(lambda: [row.units for row in streams.rows()] == [30, 30], "units taken")
        bca.stop_run(run_id)
    hers, his = bca.run(run_id), bca.run(run_id, _BCA_BOB)
    by_key = {row["device_id"]: row["artifact_id"] for row in _bca_cameras(hers)}
    assert set(by_key) == {rig.key, secret_key} and hers["recording"]["sensor_bytes"] > 0

    client, sessions = rig.client, rig.url("sessions")
    assert str(session_id) not in _bca_ids(client.get(sessions, headers=_BCA_BOB))
    for path in (str(session_id), f"{session_id}/checks"):  # its stream rows with it
        assert client.get(f"{sessions}/{path}", headers=_BCA_BOB).status_code == 404
    assert {row["device_id"] for row in _bca_cameras(his)} == {rig.key}
    recording = his["recording"]  # one camera of two: that camera's own totals (decision 34)
    ids = [uuid.UUID(row["artifact_id"]) for row in _bca_cameras(his)]
    shown_bytes = sum(rig.db(lambda db: _bca_sizes(db, ids)))
    assert recording["sensor_bytes"] == shown_bytes
    assert 0 < shown_bytes < hers["recording"]["sensor_bytes"]
    assert (recording["sensor_dropped"], recording["sensor_gaps"]) == (0, [])
    assert (recording["sensor_stopped_at"], recording["sensor_stop_reason"]) == (None, None)
    assert "sensor_devices" not in recording
    secret_frames = bca.frames(run_id, by_key[secret_key], "?from_ms=0", _BCA_BOB)
    shown_frames = bca.frames(run_id, by_key[rig.key], "?from_ms=0", _BCA_BOB)
    assert (secret_frames.status_code, shown_frames.status_code) == (404, 200)

    codes = [
        client.get(rig.url("runs", run_id), headers=_BCA_CAROL).status_code,
        client.get(f"{sessions}/{session_id}", headers=_BCA_CAROL).status_code,
        bca.frames(run_id, by_key[rig.key], "?from_ms=0", _BCA_CAROL).status_code,
    ]
    with rig.socket(session_id) as ws:
        rig.auth(ws, headers=_BCA_CAROL)
        refused = tms_closed(ws)
    assert codes == [404, 404, 404] and refused == 4404
    bca.written(run_id)
    bca.told("5 teammate and team B", "hidden: absent or 404; totals withheld", {"narration": 1})


# ---------------------------------------------------------------------------- 6. no camera


async def _bca_board_session(rig: TmsRig, conn: FakeConn) -> tuple[uuid.UUID, str]:
    """A real session of a lone board (no camera), Alice's, on a tap the test drives."""
    ref = "usb:BCA-BOARD-0001"
    async with rig.app.state.sessionmaker() as db:
        part = await _lone_part(db, rig.project_id, "drive board", ref)

    async def opener() -> FakeConn:
        return conn

    manager: SessionManager = rig.app.state.bench_sessions
    record = await manager.start(
        rig.project_id, mode="real", provider="robot", label="drive board", open_conn=opener,
        robot_entity_id=part.id, owner_user_id=rig.team.alice_id, evaluate=False,
        subject=BenchSubject(kind="part", root_id=part.id, name="drive board"),
        started_via="bench", device_refs=[ref],
    )  # fmt: skip
    return record.id, ref


async def _bca_drive(conn: FakeConn, ref: str, count: int) -> None:
    for k in range(count):
        values, units = {"board.position": float(k)}, {"board.position": "deg"}
        await conn.drive(TelemetryPacket(device_id=ref, timestamp=utcnow(), values=values,
                                         units=units, seq=k))  # fmt: skip


def test_6_a_session_with_no_camera_has_no_streams_and_its_run_no_sensors(bca: _BcaRig) -> None:
    rig, conn = bca.rig, FakeConn()
    session_id, ref = rig.call(lambda: _bca_board_session(rig, conn))
    rig.call(lambda: _bca_drive(conn, ref, 3))
    rig.until(lambda: rig.ingested(session_id) == 3, "the board's packets")
    run_id = rig.record(session_id)
    rig.call(lambda: _bca_drive(conn, ref, 5))
    bca.stop_run(run_id)
    bca.written(run_id)

    assert rig.session(session_id)["streams"] == []
    run = bca.run(run_id)
    assert run["manifest"]["sensors"] == [] and run["recording"]["sensor_bytes"] == 0
    bca.told("6 no camera", "no streams, no sensors", {"narration": 1})  # the summary


# ---------------------------------------------------------------------------- 7. lost with video


async def _bca_lose(captures: Any, capture: Capture) -> None:
    """The process is gone: the capture leaves with no final save, its heartbeat with it."""
    captures.active.pop(capture.info.id)
    capture.left.set()
    assert capture.task is not None and capture.heartbeat is not None
    capture.task.cancel()
    await asyncio.gather(capture.task, capture.heartbeat, return_exceptions=True)


async def _bca_unlisted(db: AsyncSession, project: uuid.UUID, listed: set[str]) -> list[int]:
    rows = await db.scalars(
        select(Artifact).where(
            Artifact.project_id == project,
            Artifact.source_tool == RUN_SENSOR_TOOL,
            Artifact.retained.is_(True),
        )
    )
    return [row.size_bytes or 0 for row in rows if str(row.id) not in listed]


def test_7_a_lost_run_with_video_closes_interrupted_at_its_last_listed_video(
    bca: _BcaRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(capture_module, "LOST_AFTER_SECONDS", 1)
    monkeypatch.setattr(run_video_recorder, "SEGMENT_MAX_BYTES", 1)  # a segment a key unit
    rig, captures = bca.rig, bca.rig.app.state.bench_runs
    session_id = rig.start()
    with rig.socket(session_id) as ws:
        rig.opened(ws)
        run_id = _bca_recording(bca, ws, session_id)
        capture = captures.active[uuid.UUID(run_id)]
        recorder = capture.recorder
        assert recorder is not None
        started = datetime.fromisoformat(bca.run(run_id)["summary"]["started_at"])
        at = max(started, utcnow() - timedelta(milliseconds=300))  # at the wall: no clamp
        for n in range(3):  # three key units: segments 0 and 1 close, 2 stays open
            ws.send_bytes(_tms_unit(at + timedelta(milliseconds=100 * n)))
        rig.until(lambda: len(recorder.sensors()) == 2, "two segments filed")
        rig.call(lambda: captures.persist(capture, final=False))  # the last checkpoint lists them
        rig.call(lambda: _bca_lose(captures, capture))
        assert tms_next(ws, 2.0) == {"type": "record", "on": False}
        rig.until(lambda: len(recorder.sensors()) == 3, "the open segment filed after the loss")

    pin = rig.url("runs", run_id, "pin")
    _bca_poll(lambda: rig.client.post(pin, headers=_BCA_ALICE).status_code == 200, "the pin")
    run = bca.run(run_id)
    summary, recording, cameras = run["summary"], run["recording"], _bca_cameras(run)
    last = max(datetime.fromisoformat(row["segment"]["to_at"]) for row in cameras)
    assert summary["status"] == "interrupted" and len(cameras) == 2
    assert datetime.fromisoformat(summary["ended_at"]) >= last
    assert recording["sensor_stop_reason"] == "interrupted"
    for row in cameras:
        assert bca.frames(run_id, row["artifact_id"], "?from_ms=0", _BCA_ALICE).status_code == 200
    unlisted = rig.db(
        lambda db: _bca_unlisted(db, rig.project_id, {row["artifact_id"] for row in cameras})
    )
    listed = rig.db(lambda db: _bca_sizes(db, [uuid.UUID(row["artifact_id"]) for row in cameras]))
    assert len(unlisted) == 1  # R4: filed after the last checkpoint, retained, no route serves it
    assert recording["sensor_bytes"] == sum(listed) + sum(unlisted)  # counted, never deleted
    rig.call(recorder.abort)  # the lost process's writer threads
    bca.written(run_id)
    saw = f"interrupted; {len(unlisted)} video artifact retained but unlisted"
    bca.told("7 lost with video", saw, {"narration": 1})  # the lost close's write-up
