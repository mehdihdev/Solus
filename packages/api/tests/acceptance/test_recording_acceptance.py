"""SOLUSDEV-330 P6-20 — the P6 server acceptance: a ROS 2 bag on the bench, through the routes.

Every scenario drives the app as the desktop does. Alice's project holds the fake arm (its first
part answers `/joint_states/arm` by `external_ref`), the P5 fixture camera part made through
`POST /hardware/entities` (answering `/camera/image_raw` by a `ros2` alias, a 25 % brightness
limit set through onboarding's config route, `user` provenance) and a lone manual part `wheel
left joint`. The committed sqlite fixture is uploaded through `POST /bench/recordings` and read
to `done` through the job read:

    the upload route -> the job runner -> the converter child (argv only, started by the
    product) -> the filing -> the offline judging (the one window evaluator, SIGNAL_RULES) ->
    the run detail, the topics read, the frames and scans routes, `bench.open_run`

then read by Alice, her teammate Bob and Carol of another team through the findings, entity,
search, activity and SOL routes (1.14a's readers). Hostile files are SMALL on disk and only CLAIM
a huge size: the product's own bounds stop them. ONE scripted provider (`_TraModel`) answers every
model purpose; the real adapters are never built (`_no_real_provider`); each scenario checks the
usage rows by purpose against the scripted calls and prints them with what it saw. No camera,
serial port, network or server; the tests start no process themselves."""

from __future__ import annotations

import asyncio
import io
import json
import time
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from conftest import bearer, create_project, create_team, me
from fastapi import FastAPI
from fixtures.camera_part import camera_part
from fixtures.fake_arm import FakeArm, seed_fake_arm
from fixtures.fake_systems import FakeSolSystems
from httpx import AsyncClient, Response
from PIL import Image
from solus_api.agent.runtime import LlmRunner
from solus_api.core.config import Settings
from solus_api.graph.findings import count_findings_by_severity
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.sensor_frames import read_image_frames_body, read_scans_body
from solus_api.livebench.runs.store import RunRead
from solus_api.models import Artifact, CreditLedger, GraphEntity, ToolConfirmation
from solus_api.orchestration import gateway
from solus_api.orchestration.providers import ToolConversation, ToolUse, Usage
from solus_api.routers import sol, sol_bench_notice
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bounded_mcap import _TBM_GIB4, _tbm_file, _tbm_inner, _tbm_nested, _TbmChunk
from test_bounded_sqlite import _TBS_RECURSIVE_VIEW, _TBS_TOPICS, _tbs_compiled, _tbs_make
from test_convert_child import _TCC_SECOND, _TCC_T0, _tcc_floats
from test_in_graph import _Team, _team
from test_intake_route import _tir_consent, _tir_hold, _tir_post, _tir_read, _tir_spool
from test_intake_route_bounds import _TirbBody
from test_recording_judge import _trj_part
from test_recording_no_part_writer import (
    trnpw_ended,
    trnpw_snapshot,
    trnpw_spool_empty,
    trnpw_watching,
)
from test_run_subject import _hide
from test_sim_acceptance import _fund  # type: ignore[import-not-found]  # not on mypy's path
from test_sim_acceptance import _no_real_provider as _no_real_provider  # autouse, this module too

_TRA_TESTS: Final = Path(__file__).parents[1]
_TRA_DB3: Final = _TRA_TESTS / "fixtures" / "recordings" / "bench_sqlite.db3"
_TRA_DB3_ZSTD: Final = _TRA_TESTS / "fixtures" / "recordings" / "bench_sqlite_filezstd.db3.zstd"
_TRA_WIRE: Final = _TRA_TESTS / "fixtures" / "bench_wire" / "run_detail_part.json"
_TRA_ARM: Final = "/joint_states/arm"
_TRA_WHEEL: Final = "/joint_states/wheel_left_joint"
_TRA_CAMERA: Final = "/camera/image_raw"
_TRA_SCAN: Final = "/scan"
_TRA_WHEEL_NAME: Final = "wheel left joint"
_TRA_ASK: Final = "What is on the bench?"
_TRA_WAIT_S: Final = 180.0
_TRA_MAX_FILE: Final = 8 * 1024 * 1024  # no hostile file on disk is larger
_TRA_PROVIDERS: Final = ("anthropic", "openai", "google")
#: the fixture's rates (tests/fixtures/recordings/README.md), each within 20 %
_TRA_RATES: Final = {"/battery/voltage": 10.0, "/imu/data": 100.0, "/scan": 10.0, _TRA_WHEEL: 50.0}
#: each hostile file: the upload's status and error code, or the job's end, reason and limit
_TRA_REFUSED: Final = {
    "zstd chunk claiming 4 GiB": ("failed", "unreadable", None),
    "zstd chunk nesting a 4 GiB chunk": ("failed", "unreadable", None),
    "recursive view messages": ("failed", "unreadable", None),
    "dbstat virtual messages": ("failed", "unreadable", None),
    "PNG named .mcap": (415, "not_a_recording", None),
    "file-compressed .db3.zstd": (415, "not_a_recording", None),
}
_TRA_REPORT: list[str] = []
type _TraRound = Sequence[str | tuple[str, dict[str, Any]]]


@pytest.fixture(scope="session", autouse=True)
def _tra_print_recording_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and _TRA_REPORT:
        for line in ("", "P6-20 recording acceptance", *_TRA_REPORT):
            reporter.write_line(line)


class _TraModel:
    """The one scripted provider: a SOL round pops the next scripted round, else `Done.`;
    anything else `{}`. Every call is counted and every prompt it was given is kept."""

    def __init__(self) -> None:
        self.calls: list[str] = []  # "turn" or "text", one a call
        self.prompts: list[str] = []
        self.turns: list[ToolConversation] = []
        self.rounds: deque[_TraRound] = deque()

    async def stream(
        self, model_name: str, query: str, *, conversation: ToolConversation | None = None,
        **_: Any,
    ) -> AsyncIterator[str | ToolUse | Usage]:  # fmt: skip
        self.calls.append("turn" if conversation is not None else "text")
        self.prompts.append(
            query + ("" if conversation is None else conversation.model_dump_json())
        )
        if conversation is None:
            yield "{}"
        else:
            self.turns.append(conversation)
            for item in self._round(conversation):
                yield item
        yield Usage(tokens_in=5, tokens_out=2)

    def _round(self, conversation: ToolConversation) -> list[str | ToolUse]:
        if conversation.tool_choice == "none" or not self.rounds:
            return ["Done."]
        return [
            item if isinstance(item, str)
            else ToolUse(id=f"tu_{len(self.calls)}_{n}", name=item[0].replace(".", "_"),
                         args=item[1])
            for n, item in enumerate(self.rounds.popleft())
        ]  # fmt: skip


async def _tra_open_gate(*_args: Any, **_kwargs: Any) -> None:
    """The per-minute turn gate, open: it counts real seconds per user for the whole process."""


def _tra_data(response: Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text[:2000]
    return response.json()["data"]


def _tra_said(answer: Response) -> None:
    assert answer.status_code == 200 and "event: message" in answer.text, answer.text[:2000]


@dataclass
class _Tra:
    """Alice's project with the fake arm, the camera part and the wheel part; the app's own job
    runner, the real SOL runner on the scripted model; Bob a teammate."""

    app: FastAPI
    client: AsyncClient
    maker: async_sessionmaker[AsyncSession]
    team: _Team
    model: _TraModel
    arm: FakeArm
    alice: dict[str, str]
    bob: dict[str, str]
    joint: uuid.UUID = field(default_factory=uuid.uuid4)
    camera: uuid.UUID = field(default_factory=uuid.uuid4)
    wheel: uuid.UUID = field(default_factory=uuid.uuid4)

    @property
    def pid(self) -> uuid.UUID:
        return self.team.project_id

    async def get(self, *path: str, headers: dict[str, str] | None = None, **query: Any) -> Any:
        answer = await self.client.get(
            self.team.url(*path), params=query or None, headers=headers or self.alice
        )
        return answer

    async def imported(
        self, body: bytes, name: str, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """One upload through the route, its job read to its end, the spool empty after it."""
        who = headers or self.alice
        job = _tra_data(await _tir_post(self.client, self.team, who, body, name=name), 202)
        ended = await trnpw_ended(self.client, self.team, who, job["import_id"], _TRA_WAIT_S)
        await trnpw_spool_empty(self.app)
        return ended

    async def run_done(self) -> tuple[str, str]:
        """The sqlite fixture imported by Alice: the run id and the import id."""
        job = await self.imported(_TRA_DB3.read_bytes(), _TRA_DB3.name)
        assert (job["state"], job["format"]) == ("done", "ros2_db3"), job
        return str(job["run_id"]), str(job["import_id"])

    async def detail(self, run_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        return dict(_tra_data(await self.get("bench", "runs", run_id, headers=headers)))

    async def topics(self, run_id: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
        return dict(_tra_data(await self.get("bench", "runs", run_id, "topics", headers=headers)))

    async def limit(self, part_id: uuid.UUID, **values: float) -> None:
        """The person's click: the keys into `component.limits.values`, provenance `user`, through
        onboarding's config route with the version read as If-Match."""
        url = self.team.url("hardware", "entities", str(part_id), "config")
        read = _tra_data(await self.client.get(url, headers=self.alice))
        config, component = read["config"], read["config"]["component"]
        held = (component.get("limits") or {}).get("values", {})
        provenance = {
            **config["provenance"],
            **{f"component.limits.values.{name}": {"by": "user"} for name in values},
        }
        limits = {"values": {**held, **values}}
        body = {**config, "component": {**component, "limits": limits}, "provenance": provenance}
        headers = {**self.alice, "If-Match": str(read["version"])}
        _tra_data(await self.client.put(url, headers=headers, json={"config": body}))

    async def say(
        self, rounds: Sequence[_TraRound], body: dict[str, Any], *,
        headers: dict[str, str] | None = None, chat: str | None = None,
    ) -> tuple[Response, str]:  # fmt: skip
        """One SOL turn (`body` is the message), in `chat` or a new one: the answer, the chat."""
        who = headers or self.alice
        self.model.rounds = deque(rounds)
        chats = self.team.url("sol", "conversations")
        if chat is None:
            made = await self.client.post(chats, headers=who, json={"title": "Chat"})
            chat = str(_tra_data(made, 201)["id"])
        answer = await self.client.post(f"{chats}/{chat}/messages", headers=who, json=body)
        return answer, chat

    async def live_turn(self, headers: dict[str, str] | None = None) -> str:
        """A typed live turn on the bench naming the camera part: every prompt text it sent."""
        before = len(self.model.prompts)
        body = {"content": _TRA_ASK, "surface": "bench", "mentions": [str(self.camera)]}
        answer, _ = await self.say([], body, headers=headers)
        _tra_said(answer)
        assert len(self.model.prompts) > before
        return "\n".join(self.model.prompts[before:])

    async def ledger(self) -> dict[str, int]:
        """The gateway's usage rows by purpose."""
        async with self.maker() as db:
            rows = await db.scalars(select(CreditLedger.attrs))
            return dict(Counter(str(a["purpose"]) for a in rows if a and "purpose" in a))

    async def told(self, scenario: str, saw: str, expected: dict[str, int]) -> None:
        """Every scripted call is one usage row; the rows by purpose are `expected`."""
        async with asyncio.timeout(10):
            while sum((await self.ledger()).values()) < len(self.model.calls):
                await asyncio.sleep(0.05)
        purposes = await self.ledger()
        made = len(self.model.calls)
        assert purposes == expected and sum(purposes.values()) == made, (purposes, made)
        _TRA_REPORT.append(f"  {scenario:<26} {saw}; model calls by purpose {purposes or '{}'}")

    async def counts(self) -> dict[str, int]:
        async with self.maker() as db:
            return dict(await count_findings_by_severity(db, self.pid))


async def _tra_parts(t: _Tra) -> None:
    """The fake arm's first part answers `/joint_states/arm`; the camera its `ros2` alias, with
    25 % brightness (the person's limit); `wheel left joint` a lone manual part."""
    t.camera, _ = await camera_part(t.client, t.pid, t.alice)
    async with t.maker() as db:
        joint = await db.get(GraphEntity, t.arm.parts[0])
        camera = await db.get(GraphEntity, t.camera)
        assert joint is not None and camera is not None
        joint.external_ref = _TRA_ARM
        alias = [{"provider": ROS2_ALIAS_TAG, "device_id": _TRA_CAMERA}]
        camera.attrs = {**camera.attrs, "sim_aliases": alias}
        t.wheel = (await _trj_part(db, t.team, _TRA_WHEEL_NAME, None)).id
        await db.commit()
    t.joint = t.arm.parts[0]
    await t.limit(t.camera, brightness_min_pct=25)


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"bench_recording_import_spool_dir": tmp_path / "imports"})


@pytest.fixture
async def tra(
    app: FastAPI, client: AsyncClient, engine: AsyncEngine, alice_headers: dict[str, str],
    bob_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_Tra]:  # fmt: skip
    model = _TraModel()
    app.state.agent_runner = LlmRunner(adapters={name: model for name in _TRA_PROVIDERS})
    app.state.sol_systems = FakeSolSystems()
    monkeypatch.setattr(sol, "check_frequency_cap", _tra_open_gate)
    monkeypatch.setattr(gateway, "check_frequency_cap", _tra_open_gate)
    for table in ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings"):
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    team = await _team(client, alice_headers, bob_headers)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    for headers in (alice_headers, bob_headers):
        await _tir_consent(client, headers)
    for user in (team.alice_id, uuid.UUID(team.bob["id"])):
        await _fund(maker, user)
    async with maker() as db:
        arm = await seed_fake_arm(db, team.project_id, user_id=None)
        await db.commit()
    rig = _Tra(app, client, maker, team, model, arm, alice_headers, bob_headers)
    await _tra_parts(rig)
    try:
        yield rig
    finally:
        await app.state.bench_recordings.aclose()


# ---------------------------------------------------------------------------- shared reads


def _tra_rows(detail: dict[str, Any], kind: str, device: str) -> list[dict[str, Any]]:
    rows = [r for r in detail["manifest"]["sensors"] if r["kind"] == kind and r["segment"]]
    return [row for row in rows if row["device_id"] == device]


def _tra_found(detail: dict[str, Any], rule: str, subject: uuid.UUID) -> dict[str, Any]:
    """The run's one finding of `rule` on `subject`, as its manifest lists it."""
    (found,) = [
        row
        for row in detail["manifest"]["findings"]
        if row["rule_id"] == rule and row["subjects"][:1] == [str(subject)]
    ]
    return dict(found)


def _tra_ms(detail: dict[str, Any], at: str) -> int:
    started = datetime.fromisoformat(detail["summary"]["started_at"])
    return (datetime.fromisoformat(at) - started) // timedelta(milliseconds=1)


async def _tra_recorded(t: _Tra, run_id: str) -> dict[str, dict[str, Any]]:
    """The camera's frozen and dark findings of the run, each read by id (the by-id read)."""
    detail = await t.detail(run_id)
    found = {
        "frozen": _tra_found(detail, "sensor_frozen", t.camera),
        "dark": _tra_found(detail, "sensor_out_of_range", t.camera),
    }
    return {
        name: dict(_tra_data(await t.get("findings", row["finding_id"])))
        for name, row in found.items()
    }


def _tra_none_of(text: str, findings: dict[str, dict[str, Any]]) -> None:
    """`text` holds neither finding's id nor its headline (raw or JSON-escaped)."""
    for row in findings.values():
        headline = str(row["headline"])
        for needle in (str(row["id"]), headline, json.dumps(headline)[1:-1]):
            assert needle not in text, needle


async def _tra_live_reads(
    t: _Tra, findings: dict[str, dict[str, Any]], headers: dict[str, str]
) -> str:
    """Every list a live reader goes through, as `headers` reads it, and a search for each
    headline: the answers, joined."""
    reads = [
        await t.get("findings", headers=headers),
        await t.get("findings", headers=headers, robot=str(t.camera)),
        await t.get("findings", headers=headers, subject=str(t.camera)),
        await t.get("findings", headers=headers, status="dismissed"),
        await t.get("entities", headers=headers, type="finding"),
        await t.get("entities", str(t.camera), "relations", headers=headers),
        await t.get("graph", headers=headers, root=str(t.camera)),
        *[await t.get("search", headers=headers, q=r["headline"][:200]) for r in findings.values()],
    ]
    failed = [(read.url.path, read.status_code, read.text[:200]) for read in reads]
    assert all(read.status_code == 200 for read in reads), [row for row in failed if row[1] != 200]
    return "\n".join(read.text for read in reads)


async def _tra_badge(t: _Tra, headers: dict[str, str] | None = None) -> int:
    """The Workspace card's badge of the camera: `GET /findings?status=open` rows naming it."""
    listed = _tra_data(await t.get("findings", headers=headers, status="open"))
    return sum(1 for row in listed if str(t.camera) in row["subjects"])


async def _tra_notice(t: _Tra, event: str, ref: str, **extra: Any) -> tuple[Response, str]:
    body = {"notice": {"kind": "bench", "event": event, "ref": ref}, **extra}
    return await t.say([], body)


def _tra_wire(detail: dict[str, Any]) -> None:
    """The run detail decodes by the desktop wire fixtures' rules: the keys of P5's part detail,
    a summary and a manifest that load back through the strict models, no `source`."""
    wire = json.loads(_TRA_WIRE.read_text())
    # the route adds the run's model ledger for a reader of the whole run: an import made none
    assert not detail["model_calls"], detail["model_calls"]
    assert set(detail) - {"model_calls"} == set(wire)
    assert set(detail["manifest"]) == set(wire["manifest"])
    assert RunRead.model_validate(detail["summary"]).model_dump(mode="json") == detail["summary"]
    manifest = RunManifest.model_validate(detail["manifest"]).model_dump(mode="json")
    assert manifest == detail["manifest"]
    assert "source" not in detail["recording"]


async def _tra_picture(t: _Tra, run_id: str, detail: dict[str, Any], at: str) -> tuple[int, int]:
    """The camera's picture at `at` through the frames route: its codec and its capture ms."""
    ms = _tra_ms(detail, at)
    rows = [
        row for row in _tra_rows(detail, "camera", _TRA_CAMERA) if row["segment"]["from_at"] <= at
    ]
    path = ("bench", "runs", run_id, "sensors", rows[-1]["artifact_id"], "frames")
    answer = await t.get(*path, from_ms=ms)
    assert answer.status_code == 200, answer.text[:500]
    codec, _, units = read_image_frames_body(answer.content)
    (unit,) = units
    with Image.open(io.BytesIO(unit.payload)) as picture:
        assert picture.size == (48, 36)
    started = datetime.fromisoformat(detail["summary"]["started_at"])
    captured = datetime(1970, 1, 1, tzinfo=started.tzinfo) + timedelta(microseconds=unit.capture_us)
    return codec, (captured - started) // timedelta(milliseconds=1)


async def _tra_scan(t: _Tra, run_id: str, detail: dict[str, Any]) -> int:
    """The one `/scan` scan at or before 2 s through the scans route: its range count."""
    (row, *_) = _tra_rows(detail, "lidar", _TRA_SCAN)
    path = ("bench", "runs", run_id, "sensors", row["artifact_id"], "scans")
    answer = await t.get(*path, from_ms=2000)
    assert answer.status_code == 200, answer.text[:500]
    kind, truncated, scans = read_scans_body(answer.content)
    (scan,) = scans
    assert (kind, truncated) == (1, False)
    return int.from_bytes(scan.message[8:12], "little")


# ---------------------------------------------------------------- 1. a bag in existing windows


async def test_1_a_ros2_bag_replays_in_the_windows_of_existing_parts(tra: _Tra) -> None:
    run_id, _ = await tra.run_done()
    read = await tra.topics(run_id)
    mapped = {c["device_id"]: c["part_id"] for c in read["channels"] if c["part_id"]}
    assert mapped == {_TRA_ARM: str(tra.joint), _TRA_CAMERA: str(tra.camera)}
    raw = {c["device_id"]: c for c in read["channels"] if not c["part_id"]}
    assert {"/battery/voltage", "/cmd_vel", "/diagnostics", "/imu/data", _TRA_SCAN} <= set(raw)
    assert _TRA_WHEEL in raw and all(c["type"] and c["rate_hz"] for c in raw.values())
    for device, rate in _TRA_RATES.items():
        assert abs(raw[device]["rate_hz"] - rate) <= rate * 0.2, (device, raw[device])
    assert read["candidates"][_TRA_WHEEL] == [_TRA_WHEEL_NAME]
    detail = await tra.detail(run_id)
    _tra_wire(detail)
    frozen = _tra_found(detail, "sensor_frozen", tra.camera)["occurrences"][0]
    codec, at_ms = await _tra_picture(tra, run_id, detail, frozen["from_at"])
    assert codec in (1, 2) and abs(at_ms - _tra_ms(detail, frozen["from_at"])) <= 1000
    ranges = await _tra_scan(tra, run_id, detail)
    assert ranges == 360
    saw = (
        f"{len(mapped)} mapped, {len(raw)} raw; picture codec {codec} at {at_ms} ms in the "
        f"frozen stretch; /scan {ranges} ranges"
    )
    await tra.told("1 a bag replays", saw, {})


# --------------------------------------------------------- 2. frozen and dark, recorded only


async def test_2_frozen_and_dark_trip_their_checks_and_no_live_reader_shows_them(
    tra: _Tra,
) -> None:
    counts, badge = await tra.counts(), await _tra_badge(tra)
    run_id, _ = await tra.run_done()
    detail, recorded = await tra.detail(run_id), await _tra_recorded(tra, run_id)
    started = datetime.fromisoformat(detail["summary"]["started_at"])
    for name, rule, (lo, hi) in (
        ("frozen", "sensor_frozen", (3, 9)),
        ("dark", "sensor_out_of_range", (7, 13)),
    ):  # frames 20-39 and 40-59 (the fixture's README), a window's slack
        evidence = recorded[name]["evidence"]
        assert (evidence["recorded"], evidence["session_id"]) == (True, run_id)
        for seen in _tra_found(detail, rule, tra.camera)["occurrences"]:
            assert started + timedelta(seconds=lo) <= datetime.fromisoformat(seen["from_at"])
            assert datetime.fromisoformat(seen["to_at"]) <= started + timedelta(seconds=hi)
    assert recorded["dark"]["evidence"]["quantity"] == "brightness"
    _tra_none_of(await _tra_live_reads(tra, recorded, tra.alice), recorded)
    assert (await tra.counts(), await _tra_badge(tra)) == (counts, badge)
    _tra_none_of(await tra.live_turn(), recorded)
    unknown, _ = await _tra_notice(tra, "finding", str(uuid.uuid4()))
    for row in recorded.values():
        refused, _ = await _tra_notice(tra, "finding", str(row["id"]))
        assert refused.status_code == unknown.status_code == 422
        assert refused.json() == unknown.json()
    rows = await _tra_open_run(tra, run_id)
    assert {"sensor_frozen", "sensor_out_of_range"} <= rows.get(str(tra.camera), set())
    assert {str(r["id"]) for r in recorded.values()} <= {
        f["finding_id"] for f in detail["manifest"]["findings"]
    }
    for row in recorded.values():
        url = tra.team.url("findings", str(row["id"]), "resolve")
        answer = await tra.client.post(url, headers=tra.alice, json={"note": "fixed"})
        assert (answer.status_code, answer.json()["error"]["code"]) == (409, "conflict")
    activity = await tra.client.get(f"/api/v1/teams/{tra.team.team}/activity", headers=tra.alice)
    errors = await tra.get("entities", type="solus_error")
    assert activity.status_code == errors.status_code == 200
    _tra_none_of(activity.text + errors.text + await tra.live_turn(), recorded)
    saw = (
        f"{len(detail['manifest']['findings'])} recorded findings; none in 7 lists, 2 searches, "
        "the counts, the badge, 2 live turns, the feed or .solus; notices 422 as unknown; "
        "resolve 409"
    )
    # the two live turns (one round each) and the Guide turn of `bench.open_run` (two rounds)
    await tra.told("2 frozen and dark", saw, {"answer": 4})


async def _tra_open_run(t: _Tra, run_id: str) -> dict[str, set[str]]:
    """A Guide turn that calls `bench.open_run`: its findings rows' rules by first subject."""
    start = len(t.model.turns)
    body = {"content": "Open that recording", "surface": "bench"}
    answer, _ = await t.say([[("bench.open_run", {"run_id": run_id})]], body)
    _tra_said(answer)
    (result,) = t.model.turns[start + 1].messages[-1].tool_results
    text = json.loads(result.content)["value"]["text"]  # one JSON value a line: head, then rows
    rows = [json.loads(line) for line in text.splitlines()]
    found: dict[str, set[str]] = {}
    for row in (row["finding"] for row in rows if "finding" in row):
        found.setdefault(str(row["subjects"][0]), set()).add(str(row["rule_id"]))
    return found


# ------------------------------------------------------------------------ 3. mapping is a card


async def _tra_map_by_card(t: _Tra, run_id: str) -> tuple[str, dict[str, Any]]:
    """The `opened` notice turn: `bench.open_run`, then `bench.map_channel` for the wheel joint
    onto the wheel part; the card parks; Alice approves it; the re-judge maps the channel; the
    turn resumes. Answers the `bench.open_run` result SOL was given and the approval's result."""
    start = len(t.model.turns)
    mapping = {"run_id": run_id, "device_id": _TRA_WHEEL, "part_id": str(t.wheel)}
    rounds = [[("bench.open_run", {"run_id": run_id})], [("bench.map_channel", mapping)]]
    notice = {"notice": {"kind": "bench", "event": "opened", "ref": run_id}, "action_mode": "do"}
    answer, chat = await t.say(rounds, notice)
    _tra_said(answer)
    opened = t.model.turns[start + 1].messages[-1].model_dump_json()
    async with t.maker() as db:
        (parked,) = (await db.scalars(select(ToolConfirmation))).all()
    assert (parked.tool, str(parked.status)) == ("bench.map_channel", "pending")
    assert await _tra_aliases(t) == []  # nothing is written until the person approves
    url = t.team.url("sol", "confirmations", str(parked.id))
    approved = _tra_data(await t.client.post(url, headers=t.alice, json={"decision": "approve"}))
    async with asyncio.timeout(60):
        while (await _tra_channel(t, run_id, _TRA_WHEEL))["part_id"] != str(t.wheel):
            await asyncio.sleep(0.1)
    resume = {"resume_confirmation_id": str(parked.id), "action_mode": "do"}
    _tra_said((await t.say([], resume, chat=chat))[0])
    return opened, dict(approved)


async def _tra_channel(t: _Tra, run_id: str, device: str) -> dict[str, Any]:
    (channel,) = [c for c in (await t.topics(run_id))["channels"] if c["device_id"] == device]
    return dict(channel)


async def _tra_aliases(t: _Tra) -> list[Any]:
    async with t.maker() as db:
        part = await db.get(GraphEntity, t.wheel, populate_existing=True)
        assert part is not None
        return list(part.attrs.get("sim_aliases") or [])


async def test_3_mapping_one_raw_channel_is_a_card_the_person_approves(tra: _Tra) -> None:
    run_id, _ = await tra.run_done()
    opened, approved = await _tra_map_by_card(tra, run_id)
    assert _TRA_WHEEL in opened and "looks_like" in opened and _TRA_WHEEL_NAME in opened
    assert approved["ok"] is True, approved
    assert approved["value"] == {
        "run_id": run_id, "part_id": str(tra.wheel), "mapped": True, "judging": True,
    }  # fmt: skip
    assert await _tra_aliases(tra) == [{"provider": ROS2_ALIAS_TAG, "device_id": _TRA_WHEEL}]
    detail = await tra.detail(run_id)
    assert str(tra.wheel) in {part["entity_id"] for part in detail["manifest"]["parts"]}
    saw = (
        "open_run saw the wheel joint raw with looks_like; the card parked; approved; re-judged; "
        f"the run's ledger {detail['model_calls']}"
    )
    # the notice turn's three rounds (open_run, map_channel, the close) and the resume after it
    await tra.told("3 mapping is a card", saw, {"answer": 4})


# --------------------------------------------------------------------- 4. no part was created


async def test_4_no_part_was_created_but_the_one_alias_the_approval_wrote(tra: _Tra) -> None:
    before, edges = await trnpw_snapshot(tra.maker, tra.pid)
    with trnpw_watching() as watch:  # the upload, the conversion, the filing and the judging
        run_id, _ = await tra.run_done()
    assert watch.touched == [] and watch.bulk == [] and watch.seen["new", "finding"] >= 2
    detail = await tra.detail(run_id)
    frozen = _tra_found(detail, "sensor_frozen", tra.camera)["occurrences"][0]
    await _tra_picture(tra, run_id, detail, frozen["from_at"])  # scenario 1's reads write nothing
    await _tra_scan(tra, run_id, detail)
    await _tra_map_by_card(tra, run_id)  # the approval is the one writer
    after, edges_after = await trnpw_snapshot(tra.maker, tra.pid)
    assert set(after) == set(before) and edges_after == edges
    changed = [entity for entity in before if after[entity] != before[entity]]
    assert changed == [tra.wheel], changed
    kind, version, name, ref, attrs, deleted = before[tra.wheel]
    alias = {"provider": ROS2_ALIAS_TAG, "device_id": _TRA_WHEEL}
    expected = {**attrs, "sim_aliases": [*(attrs.get("sim_aliases") or []), alias]}
    assert after[tra.wheel] == (kind, version + 1, name, ref, expected, deleted)
    saw = (
        f"{len(before)} part-kind rows and {edges} edges: identical but the wheel part's one "
        f"alias; {watch.flushes} flushes watched, no part row touched"
    )
    await tra.told("4 no part was created", saw, {"answer": 4})  # scenario 3's card turn


# -------------------------------------------------------------------------- 5. hostile files


def _tra_hostile(tmp_path: Path) -> list[tuple[str, str, bytes]]:
    """Each hostile file (label, the name it is sent as, its bytes), built small in `tmp_path`."""
    png = io.BytesIO()
    Image.new("RGB", (16, 16), (200, 30, 30)).save(png, "PNG")
    files = [
        ("zstd chunk claiming 4 GiB", "bomb.mcap",
         _tbm_file([_TbmChunk(_tbm_inner(), "zstd", declared=_TBM_GIB4)])),
        ("zstd chunk nesting a 4 GiB chunk", "nested.mcap",
         _tbm_file([_TbmChunk(_tbm_nested("zstd"), "zstd")])),
        ("recursive view messages", "view.db3",
         _tbs_make(tmp_path, _TBS_TOPICS, _TBS_RECURSIVE_VIEW, name="view.db3").read_bytes()),
        ("PNG named .mcap", "x.mcap", png.getvalue()),
        ("file-compressed .db3.zstd", "bench_sqlite.db3", _TRA_DB3_ZSTD.read_bytes()),
    ]  # fmt: skip
    if _tbs_compiled("ENABLE_DBSTAT_VTAB"):
        statement = "CREATE VIRTUAL TABLE messages USING dbstat"
        stat = _tbs_make(tmp_path, _TBS_TOPICS, statement, name="stat.db3").read_bytes()
        files.insert(3, ("dbstat virtual messages", "stat.db3", stat))
    return files


async def _tra_refusal(t: _Tra, name: str, body: bytes) -> tuple[Any, str, str | None]:
    answer = await _tir_post(t.client, t.team, t.alice, body, name=name)
    if answer.status_code != 202:
        return answer.status_code, str(answer.json()["error"]["code"]), None
    job = await trnpw_ended(t.client, t.team, t.alice, answer.json()["data"]["import_id"])
    assert job["run_id"] is None, job
    return str(job["state"]), str(job["reason"]), job["limit"]


async def _tra_left(t: _Tra) -> tuple[int, list[str]]:
    """The project's artifact rows and the spool's entries (after the job let go of them)."""
    await trnpw_spool_empty(t.app)
    async with t.maker() as db:
        rows = await db.scalar(select(func.count()).select_from(Artifact))
    spool = _tir_spool(t.app)
    return int(rows or 0), sorted(p.name for p in spool.iterdir()) if spool.exists() else []


async def test_5_each_hostile_file_is_refused_with_its_reason_and_leaves_nothing(
    tra: _Tra, tmp_path: Path
) -> None:
    seen: dict[str, tuple[Any, str, str | None]] = {}
    for label, name, body in _tra_hostile(tmp_path):
        assert len(body) < _TRA_MAX_FILE
        started = time.monotonic()
        seen[label] = await _tra_refusal(tra, name, body)
        took = time.monotonic() - started
        assert (await tra.client.get("/healthz")).status_code == 200
        assert await _tra_left(tra) == (0, []), label
        _TRA_REPORT.append(f"  {'5 ' + label:<36} {len(body)} B: {seen[label]} in {took:.1f} s")
    expected = {k: v for k, v in _TRA_REFUSED.items() if k in seen}
    assert seen == expected
    await tra.told("5 hostile files", f"{len(seen)} refused, /healthz 200 after each", {})


async def test_5_a_bag_ten_years_long_is_cut_at_six_hours_and_judged_within_its_bound(
    tra: _Tra, tmp_path: Path
) -> None:
    async with tra.maker() as db:
        await _trj_part(db, tra.team, "battery", None, external_ref="/battery/voltage")
        await db.commit()
    ten_years = 10 * 365 * 24 * 3600 * _TCC_SECOND
    # a sample near the 6 h mark too, so the judging walks the whole kept span, second by second
    near_cut = _TCC_T0 + (it.MAX_RECORDING_SECONDS - 60) * _TCC_SECOND
    times = [_TCC_T0, near_cut, _TCC_T0 + ten_years]
    bag = _tcc_floats(tmp_path / "ten.mcap", times).read_bytes()
    started = time.monotonic()
    job = await tra.imported(bag, "ten.mcap")
    took = time.monotonic() - started
    assert job["state"] == "done", job
    read = await tra.topics(str(job["run_id"]))
    assert (read["stop"], read["judged"]) == ("duration_limit", "done")
    assert read["duration_ms"] == (near_cut - _TCC_T0) // 1_000_000  # the far message is cut
    assert took < it.JUDGE_WALL_SECONDS
    saw = (
        f"cut at {read['duration_ms']} ms ({read['stop']}), judged {read['judged']} in {took:.1f} s"
    )
    await tra.told("5 ten years apart", saw, {})


# ------------------------------------------------------------- 6. a teammate and another team


def _tra_unknown(part: str) -> str:
    """A path part: an id becomes an id no one has; a word stays."""
    try:
        uuid.UUID(part)
    except ValueError:
        return part
    return str(uuid.uuid4())


async def _tra_carol(t: _Tra, run_id: str, import_id: str, finding: str) -> list[int]:
    """Carol of another team reads each route of the run as she reads an unknown id: one 404."""
    carol = bearer("00000000-0000-0000-0000-0000000000c6", "carol6@example.com")
    await me(t.client, carol)
    team_b = await create_team(t.client, carol, name="Team B")
    project_b = await create_project(t.client, carol, team_b["id"])
    detail = await t.detail(run_id)
    camera = _tra_rows(detail, "camera", _TRA_CAMERA)[0]["artifact_id"]
    lidar = _tra_rows(detail, "lidar", _TRA_SCAN)[0]["artifact_id"]
    paths = [
        ("bench", "runs", run_id), ("bench", "runs", run_id, "topics"),
        ("bench", "runs", run_id, "sensors", camera, "frames"),
        ("bench", "runs", run_id, "sensors", lidar, "scans"),
        ("bench", "recordings", import_id), ("findings", finding),
    ]  # fmt: skip
    codes = []
    for path in paths:
        hers = await t.get(*path, headers=carol, from_ms=0)
        unknown = await t.get(*map(_tra_unknown, path), headers=carol, from_ms=0)
        assert hers.json() == unknown.json(), path
        codes.append(hers.status_code)
    own = await t.client.get(f"/api/v1/projects/{project_b['id']}/findings", headers=carol)
    assert _tra_data(own) == []
    return codes


async def test_6_a_teammate_sees_what_decision_17_allows_and_another_team_reads_nothing(
    tra: _Tra,
) -> None:
    async with tra.maker() as db:  # the arm's joint part is Alice's alone; its robot is not
        await _hide(db, tra.team.alice_id, tra.joint)
    counts = await tra.counts()
    run_id, import_id = await tra.run_done()
    recorded = await _tra_recorded(tra, run_id)
    his = await tra.get("bench", "runs", run_id, headers=tra.bob)
    topics = await tra.get("bench", "runs", run_id, "topics", headers=tra.bob)
    assert his.status_code == topics.status_code == 200
    assert [c["device_id"] for c in topics.json()["data"]["channels"]] == [_TRA_CAMERA]
    assert topics.json()["data"]["candidates"] == {}
    for secret in (str(tra.joint), _TRA_ARM, _TRA_WHEEL, "/battery/voltage", _TRA_SCAN):
        assert secret not in his.text and secret not in topics.text, secret
    job = await _tir_read(tra.client, tra.team, tra.bob, import_id)
    unknown = await _tir_read(tra.client, tra.team, tra.bob, str(uuid.uuid4()))
    assert job.status_code == unknown.status_code == 404 and job.json() == unknown.json()
    _tra_none_of(await _tra_live_reads(tra, recorded, tra.bob), recorded)
    assert await tra.counts() == counts and await _tra_badge(tra, tra.bob) == 0
    _tra_none_of(await tra.live_turn(tra.bob), recorded)
    residual = [(await tra.get("findings", str(r["id"]), headers=tra.bob)).status_code
                for r in recorded.values()]  # fmt: skip
    assert residual == [200, 200]  # decision 17's by-id residual (P6 spec 1.14a), pinned
    codes = await _tra_carol(tra, run_id, import_id, str(recorded["frozen"]["id"]))
    assert codes == [404] * len(codes)
    saw = (
        f"Bob: the run without the hidden joint, channels [{_TRA_CAMERA}], job 404, no recorded "
        f"finding in any list or his live turn; residual: GET /findings/{{id}} {residual}; "
        f"Carol: {codes}"
    )
    await tra.told("6 teammate, team B", saw, {"answer": 1})  # Bob's live turn


# ---------------------------------------------------------------------------- 7. upload bounds


async def test_7_a_second_upload_while_one_converts_is_409_and_a_512_mib_claim_is_413(
    tra: _Tra,
) -> None:
    await tra.app.state.bench_recordings.aclose()
    _tir_hold(tra.app)  # conversions that never end; the fixture closes the runner
    body = _TRA_DB3.read_bytes()
    job = _tra_data(await _tir_post(tra.client, tra.team, tra.alice, body, name="a.db3"), 202)
    async with asyncio.timeout(30):
        while (await _tir_read(tra.client, tra.team, tra.alice, job["import_id"])).json()["data"][
            "state"
        ] != "converting":
            await asyncio.sleep(0.05)
    second = await _tir_post(tra.client, tra.team, tra.alice, body, name="b.db3")
    assert (second.status_code, second.json()["error"]["code"]) == (409, "import_in_flight")
    big = _TirbBody(it.MCAP_MAGIC + bytes(it.IMPORT_MIN_BYTES), 4 * it.IMPORT_READ_CHUNK_BYTES)
    answer = await _tir_post(tra.client, tra.team, tra.bob, big, length=it.IMPORT_MAX_BYTES + 1)
    assert (answer.status_code, answer.json()["error"]["code"]) == (413, "payload_too_large")
    assert big.sent == 0
    saw = "a second upload while converting 409 import_in_flight; 512 MiB + 1 is 413, 0 bytes read"
    await tra.told("7 upload bounds", saw, {})
