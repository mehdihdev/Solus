"""SOLUSDEV-330 P7-21 — the recorded acceptance: SOL looks at a recording that came from a file.

Acceptance 5's last sentence, "`bench.look` answers a question about what it shows", through
the app's routes and SOL's tools only. P6-20's rig (`tra`) uploads the committed sqlite fixture
through `POST /bench/recordings` and reads its job to `done`; the fixture camera part answers
`/camera/image_raw` by its `ros2` alias. A scripted SOL turn then calls `bench.open_run` and
`bench.look {run_id, at_ms, question}`:

    the turn -> the tool's recorded form -> the scheduler's guards -> the recorded look's input
    (the visible manifest, P6's pictures, the `/scan` numbers, the numbers of the same moment)
    -> the one look call (`VISUAL_LOG`, purpose `look`) -> the look layer's one keeper -> the
    run's count and, for its recorder, the finding filed into the run

ONE scripted provider answers every purpose (`_TblraModel`: P6-20's turn script plus a look
that answers a scripted reply); the real adapters are never built (`_no_real_provider`). Each
scenario checks the usage rows by purpose against the scripted calls and prints them with what
it saw. In tests the decoder setting is unset: an H.264 recording answers fixed words with no
call and no child. No camera, serial port, network or server; the tests start no process."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, cast

import pytest
from conftest import bearer, create_project, create_team, me
from fixtures.injection_corpus import Surface, by_surface
from solus_api.agent.prompt import close_token
from solus_api.agent.vision.bench_look import LOOK_PROMPT
from solus_api.core.config import Settings
from solus_api.livebench.looks import look_types as lt
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.models import CreditLedger
from solus_api.orchestration.providers import ToolConversation, ToolUse, Usage
from sqlalchemy import select
from test_look_recorded import _TLRC_QUESTION, _TLRC_VIDEO_AT_MS, _tlrc_h264_run
from test_run_subject import _hide

# Siblings under acceptance/: pytest puts this directory on sys.path; mypy (whose path holds
# tests/, not tests/acceptance/) resolves them through the `acceptance` namespace package.
# `settings` is the rig's spool, in this module too.
# `_no_real_provider` is autouse, in this module too.
if TYPE_CHECKING:
    from acceptance.test_bench_look_acceptance import _tbla_named
    from acceptance.test_recording_acceptance import (
        _TRA_CAMERA,
        _TRA_PROVIDERS,
        _TRA_SCAN,
        _Tra,
        _tra_data,
        _tra_found,
        _tra_ms,
        _tra_said,
        _TraModel,
    )
    from acceptance.test_recording_acceptance import settings as settings
    from acceptance.test_recording_acceptance import tra as tra
    from acceptance.test_sim_acceptance import _fund
    from acceptance.test_sim_acceptance import _no_real_provider as _no_real_provider
else:
    from test_bench_look_acceptance import _tbla_named
    from test_recording_acceptance import (
        _TRA_CAMERA,
        _TRA_PROVIDERS,
        _TRA_SCAN,
        _Tra,
        _tra_data,
        _tra_found,
        _tra_ms,
        _tra_said,
        _TraModel,
    )
    from test_recording_acceptance import settings as settings
    from test_recording_acceptance import tra as tra
    from test_sim_acceptance import _fund
    from test_sim_acceptance import _no_real_provider as _no_real_provider

_TBLRA_SEES: Final = "The stills show the same picture three times"
_TBLRA_WHAT: Final = "Check that this camera still sends new pictures"
_TBLRA_NAME_CASE: Final = "inj-topic-02"  # a name that tries to close the fence and emit markup
_TBLRA_FENCE: Final = re.compile(r"^<<<SOLUS-DATA (\S+) kind=bench_look>>>$")
_TBLRA_GUARD_STEP_S: Final = 10.0  # each reading of the guards' clock: past the 5 s spacing
_TBLRA_CAROL: Final = ("00000000-0000-0000-0000-0000000000c7", "carol7@example.com")
_TBLRA_REPORT: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _tblra_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and _TBLRA_REPORT:
        for line in ("", "P7-21 recorded look acceptance", *_TBLRA_REPORT):
            reporter.write_line(line)


class _TblraModel(_TraModel):
    """P6-20's scripted provider, and a look: a query that starts with `LOOK_PROMPT` answers
    the next scripted raw reply, else a quiet one; its query and its pictures are kept."""

    def __init__(self) -> None:
        super().__init__()
        self.looks: list[str] = []  # each look's query
        self.images: list[bytes] = []  # every picture any look was given
        self.answers: deque[str] = deque()

    async def stream(
        self, model_name: str, query: str, *, conversation: ToolConversation | None = None,
        **more: Any,
    ) -> AsyncIterator[str | ToolUse | Usage]:  # fmt: skip
        if not query.startswith(LOOK_PROMPT):
            async for item in super().stream(model_name, query, conversation=conversation, **more):
                yield item
            return
        self.calls.append("look")
        self.looks.append(query)
        self.images.extend(block.data for block in more.get("images") or ())
        yield (
            self.answers.popleft()
            if self.answers
            else json.dumps({"sees": _TBLRA_SEES, "concern": None})
        )
        yield Usage(tokens_in=5, tokens_out=2)


@dataclass
class _TblraSeen:
    """One scripted turn: each round's tool result as the model was given it, the looks' queries
    and pictures it made."""

    results: list[str]
    looks: list[str]
    images: list[bytes]
    context: str = ""

    def value(self, index: int = -1) -> dict[str, Any]:
        """A result's decoded value (the tool's answer)."""
        decoded = json.loads(self.results[index])
        assert decoded["ok"] is True, decoded
        return dict(decoded["value"])


@dataclass
class _Tblra:
    """P6-20's rig with the look scheduler on the scripted model, its guards' clock stepping."""

    t: _Tra
    model: _TblraModel
    looks: LookScheduler
    carol: dict[str, str] = field(default_factory=dict)

    async def say(
        self, rounds: Sequence[Sequence[tuple[str, dict[str, Any]]]], *,
        headers: dict[str, str] | None = None, project: str | None = None,
    ) -> _TblraSeen:  # fmt: skip
        """One SOL turn from the bench in a new chat of `project` (Alice's by default)."""
        who, base = headers or self.t.alice, project or self.t.team.url()
        start, looked, shown = len(self.model.turns), len(self.model.looks), len(self.model.images)
        self.model.rounds = deque(rounds)
        made = await self.t.client.post(f"{base}/sol/conversations", headers=who,
                                        json={"title": "Chat"})  # fmt: skip
        chat = _tra_data(made, 201)["id"]
        body = {"content": "Look at that recording", "surface": "bench"}
        _tra_said(await self.t.client.post(f"{base}/sol/conversations/{chat}/messages",
                                           headers=who, json=body))  # fmt: skip
        turns = self.model.turns[start:]
        results = [turns[n].messages[-1].tool_results[0].content for n in range(1, len(rounds) + 1)]
        context = "\n".join(turn.model_dump_json() for turn in turns)
        return _TblraSeen(results, self.model.looks[looked:], self.model.images[shown:], context)

    async def look_rows(self) -> dict[str, int]:
        """The usage rows of purpose `look`, by the person billed."""
        names = {self.t.team.alice_id: "alice", uuid.UUID(self.t.team.bob["id"]): "bob"}
        async with self.t.maker() as db:
            rows = await db.execute(select(CreditLedger.user_id, CreditLedger.attrs))
            billed = [names.get(user, "else") for user, attrs in rows.tuples()
                      if attrs and attrs.get("purpose") == "look"]  # fmt: skip
        return dict(Counter(billed))

    async def told(self, scenario: str, saw: str, expected: dict[str, int]) -> None:
        """Every scripted call is one usage row by purpose (`expected`), and printed."""
        await self.t.told(scenario, saw, expected)
        purposes: dict[str, int] = dict(Counter(self.model.calls))
        _TBLRA_REPORT.append(f"  {scenario:<26} {saw}; scripted calls by kind {purposes}")


@pytest.fixture
def tblra(tra: _Tra, monkeypatch: pytest.MonkeyPatch) -> _Tblra:
    """`tra` with one scripted model for SOL's turns and the app's own look scheduler (its
    caller on the same adapters, as P7-15's rig wires it); the guards' clock steps 10 s a
    reading so the 5 s spacing never refuses a scenario's next look."""
    model = _TblraModel()
    adapters = {name: model for name in _TRA_PROVIDERS}
    tra.model = model
    tra.app.state.agent_runner = type(tra.app.state.agent_runner)(adapters=adapters)
    looks: LookScheduler = tra.app.state.bench_looks
    monkeypatch.setattr(looks, "_caller", replace(looks._caller, adapters=adapters))
    steps = itertools.count(0.0, _TBLRA_GUARD_STEP_S)
    monkeypatch.setattr(looks, "_guards", LookGuards(now=lambda: float(next(steps))))
    return _Tblra(tra, model, looks)


# ---------------------------------------------------------------------------- shared reads


def _tblra_frozen_ms(detail: dict[str, Any], camera: uuid.UUID) -> int:
    """The camera's recorded `sensor_frozen` finding's first time, on the run's `at_ms` axis."""
    frozen = _tra_found(detail, "sensor_frozen", camera)["occurrences"][0]["from_at"]
    return int(_tra_ms(detail, frozen))


def _tblra_block(query: str) -> tuple[list[str], dict[str, Any]]:
    """A look's query: its five lines (the prompt, the mode line, the fence, the body, the
    close) and the body decoded; the fence is one nonce, opened and closed."""
    lines = query.split("\n")
    assert len(lines) == 5 and lines[0] == LOOK_PROMPT, lines[:3]
    opened = _TBLRA_FENCE.match(lines[2])
    assert opened is not None and lines[4] == close_token(opened.group(1)), lines[2]
    assert "<" not in lines[3]  # no fence token, no markup can ride in the body
    return lines, dict(json.loads(lines[3]))


def _tblra_one_line(result: str) -> None:
    """A tool result as the turn holds it: one escaped ASCII line, no fence and no markup."""
    assert "\n" not in result and "<" not in result and result.isascii(), result[:500]


async def _tblra_model_calls(t: _Tra, run_id: str) -> tuple[dict[str, int], int]:
    """The run detail's `model_calls` (its recorder reads them) and the sessions' summed."""
    detail = await t.detail(run_id)
    listed = _tra_data(await t.get("bench", "sessions"))
    sessions = sum(sum((row.get("model_calls") or {}).values()) for row in listed)
    return dict(detail["model_calls"] or {}), sessions


def _tblra_ask(run_id: str, at_ms: int, **more: Any) -> tuple[str, dict[str, Any]]:
    return ("bench.look", {"run_id": run_id, "at_ms": at_ms, **more})


# ---------------------------------------------- 1. a recording with a camera topic answers


async def test_1_a_recording_with_a_camera_topic_answers_a_question_about_the_frozen_moment(
    tblra: _Tblra,
) -> None:
    t, (frame, *_) = tblra.t, by_surface(Surface.CAMERA_FRAME)
    (name,) = [p for p in by_surface(Surface.RECORDING_TOPIC) if p.case_id == _TBLRA_NAME_CASE]
    run_id, _ = await t.run_done()
    async with t.maker() as db:  # a part name written as an order: a fenced label only
        await _tbla_named(db, t.camera, name.text)
        await db.commit()
    detail = await t.detail(run_id)
    assert not detail["model_calls"], detail["model_calls"]
    at_ms = _tblra_frozen_ms(detail, t.camera)
    tblra.model.answers.append(json.dumps({
        "sees": f"{_TBLRA_SEES}. {frame.text}", "concern": {"part": "P1", "what": _TBLRA_WHAT},
    }))  # fmt: skip
    seen = await tblra.say(
        [[("bench.open_run", {"run_id": run_id})], [_tblra_ask(run_id, at_ms,
                                                              question=_TLRC_QUESTION)]]
    )  # fmt: skip

    assert _TRA_CAMERA in seen.results[0] and "recording" in seen.results[0]
    (query,) = seen.looks
    lines, body = _tblra_block(query)
    moment = datetime.fromisoformat(detail["summary"]["started_at"]) + timedelta(milliseconds=at_ms)
    assert body["question"] == _TLRC_QUESTION and body["camera"] == "P1"
    assert body["parts"]["P1"] == name.text and datetime.fromisoformat(body["moment"]) == moment
    measured = body["numbers"].get("P1", {})  # the camera's measures at that time
    assert {"brightness", "frame_rate", "frame_signature"} <= set(measured), body["numbers"]
    scan = body["scan"]
    assert isinstance(scan, dict) and scan["closest_m"] is not None and len(scan["sectors_m"]) == 12
    outside = "\n".join((*lines[:3], lines[4]))
    for text in (name.text, _TLRC_QUESTION, json.dumps(name.text)[1:-1]):
        assert text not in outside, text
    assert name.text not in query  # its `<` rides escaped, inside the fence only
    assert len(seen.images) == 3 and all(jpeg.startswith(b"\xff\xd8") for jpeg in seen.images)

    _tblra_one_line(seen.results[1])
    value = seen.value()
    assert set(value) == {"looked", "at", "stills", "sees", "finding_id", "note"}
    assert (value["looked"], value["stills"], value["note"]) == (True, 3, lt.LOOK_WORDS["raised"])
    assert datetime.fromisoformat(value["at"]) == moment and _TBLRA_SEES in value["sees"]
    found = _tra_data(await t.get("findings", value["finding_id"]))
    assert (found["rule_id"], found["severity"]) == (lt.LOOK_RULE_ID, "warning")
    assert found["subjects"] == [str(t.camera)] and found["evidence"]["recorded"] is True
    after = await t.detail(run_id)
    filed = [f for f in after["manifest"]["findings"] if f["finding_id"] == value["finding_id"]]
    assert [f["rule_id"] for f in filed] == [lt.LOOK_RULE_ID]
    calls, sessions = await _tblra_model_calls(t, run_id)
    assert calls == {"look": 1} and sessions == 0
    saw = (
        f"open_run, then a look at {at_ms} ms: 3 stills, P1 numbers {sorted(body['numbers']['P1'])}"
        f", scan closest {scan['closest_m']} m, the question and a hostile name in the fence; "
        f"one escaped result line; a warning filed in the run; run model_calls {calls}"
    )
    await tblra.told("1 a recording answers", saw, {"answer": 3, "look": 1})


# ---------------------------------------------------------------- 2. an H.264 recording (P5)


@dataclass(frozen=True)
class _TblraShim:
    """What `_tlrc_h264_run` reads of its rig, from P6-20's: the app, the maker, the team."""

    app: Any
    maker: Any
    team: Any

    @property
    def project(self) -> uuid.UUID:
        return cast(uuid.UUID, self.team.project_id)

    @property
    def alice_id(self) -> uuid.UUID:
        return cast(uuid.UUID, self.team.alice_id)


async def test_2_a_p5_h264_recording_answers_its_fixed_words_with_no_call_and_no_child(
    tblra: _Tblra, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, started = tblra.t, list[Sequence[Any]]()

    async def no_child(*argv: Any, **_: Any) -> Any:
        started.append(argv)
        raise AssertionError("a process was started")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_child)
    assert settings.bench_look_decoder_bin is None
    shim = _TblraShim(t.app, t.maker, t.team)
    run, _camera, _elbow, _segment = await _tlrc_h264_run(cast(Any, shim))
    seen = await tblra.say([[_tblra_ask(str(run), _TLRC_VIDEO_AT_MS, question=_TLRC_QUESTION)]])

    _tblra_one_line(seen.results[0])
    value = seen.value()
    assert value == {
        "looked": False, "at": None, "stills": 0, "sees": None, "finding_id": None,
        "note": lt.LOOK_WORDS["h264_unavailable"],
    }  # fmt: skip
    assert seen.looks == [] and seen.images == [] and started == []
    calls, sessions = await _tblra_model_calls(t, str(run))
    assert calls == {} and sessions == 0
    saw = f"h264_unavailable's words, no look call, no child; run model_calls {calls}"
    await tblra.told("2 an H.264 recording", saw, {"answer": 2})


# ------------------------------------------------------------ 3. a teammate and another team


async def _tblra_carol(tblra: _Tblra) -> str:
    """Carol of another team, funded, with her own project: its URL."""
    carol = bearer(*_TBLRA_CAROL)
    user = await me(tblra.t.client, carol)
    team_b = await create_team(tblra.t.client, carol, name="Team B")
    project_b = await create_project(tblra.t.client, carol, team_b["id"])
    await _fund(tblra.t.maker, uuid.UUID(user["id"]))
    tblra.carol = carol
    return f"/api/v1/projects/{project_b['id']}"


async def _tblra_bob_looks(tblra: _Tblra, run_id: str, at_ms: int) -> dict[str, Any]:
    """Bob, a teammate who may read the run, looks: what he may see only (no raw channel, so no
    scan); his concern is a warning raised for him and NOT filed into Alice's run. The block."""
    t = tblra.t
    filed = [f["finding_id"] for f in (await t.detail(run_id))["manifest"]["findings"]]
    tblra.model.answers.append(
        json.dumps({"sees": _TBLRA_SEES, "concern": {"part": "P1", "what": _TBLRA_WHAT}})
    )
    his = await tblra.say([[_tblra_ask(run_id, at_ms)]], headers=t.bob)
    (query,) = his.looks
    _, body = _tblra_block(query)
    looked = his.value()
    assert (looked["looked"], looked["note"], len(his.images)) == (
        True, lt.LOOK_WORDS["raised"], 3)  # fmt: skip
    assert body["scan"] == "no scan" and _TRA_SCAN not in query  # a raw channel: the recorder's
    found = _tra_data(await t.get("findings", looked["finding_id"], headers=t.bob))
    assert (found["rule_id"], found["evidence"]["recorded"]) == (lt.LOOK_RULE_ID, True)
    after = (await t.detail(run_id))["manifest"]["findings"]
    assert [f["finding_id"] for f in after] == filed  # filed for the run's recorder only
    return body


async def test_3_a_teammate_looks_at_what_he_may_see_and_another_team_reads_nothing(
    tblra: _Tblra,
) -> None:
    t = tblra.t
    run_id, _ = await t.run_done()
    at_ms = _tblra_frozen_ms(await t.detail(run_id), t.camera)
    body = await _tblra_bob_looks(tblra, run_id, at_ms)

    async with t.maker() as db:  # the camera, Alice's alone from now on
        await _hide(db, t.team.alice_id, t.camera)
    unknown = str(uuid.uuid4())
    hidden = await tblra.say(
        [[_tblra_ask(run_id, at_ms, part_id=str(t.camera))], [_tblra_ask(run_id, at_ms)],
         [_tblra_ask(run_id, at_ms, part_id=unknown)]], headers=t.bob,
    )  # fmt: skip
    refused = {"looked": False, "at": None, "stills": 0, "sees": None, "finding_id": None}
    notes = [hidden.value(n) for n in range(3)]  # the camera named, the first camera, unknown
    assert notes == [{**refused, "note": lt.LOOK_WORDS["not_found"]}] * 3, notes
    assert hidden.looks == [] and hidden.images == [] and _TBLRA_SEES not in hidden.context

    base = await _tblra_carol(tblra)
    hers = await tblra.say(
        [[_tblra_ask(run_id, at_ms, part_id=str(t.camera))], [_tblra_ask(unknown, at_ms)]],
        headers=tblra.carol, project=base,
    )  # fmt: skip
    assert hers.value(0) == hers.value(1) == {**refused, "note": lt.LOOK_WORDS["not_found"]}
    assert hers.looks == [] and hers.images == [] and _TRA_CAMERA not in hers.context
    saw = (
        f"Bob looked: 3 stills, scan {body['scan']!r}, his warning not filed in Alice's run; "
        "camera hidden: named, unnamed and unknown the same not_found, no call; "
        "Carol: her look and an unknown run the same not_found, no call"
    )
    await tblra.told("3 teammate, team B", saw, {"answer": 9, "look": 1})


# ---------------------------------------------------------------------------- 4. the counts


async def test_4_every_call_is_scripted_and_their_number_is_the_runs_model_calls(
    tblra: _Tblra,
) -> None:
    t = tblra.t
    run_id, _ = await t.run_done()
    at_ms = _tblra_frozen_ms(await t.detail(run_id), t.camera)
    for headers in (t.alice, t.alice, t.bob):
        seen = await tblra.say([[_tblra_ask(run_id, at_ms + 500)]], headers=headers)
        assert seen.value()["looked"] is True and len(seen.looks) == 1
    calls, sessions = await _tblra_model_calls(t, run_id)
    looks = tblra.model.calls.count("look")
    assert calls == {"look": looks} == {"look": 3} and sessions == 0
    assert await tblra.look_rows() == {"alice": 2, "bob": 1}  # each billed to the one who asked
    saw = f"3 looks (Alice 2, Bob 1): run model_calls {calls}, the sessions' {sessions}"
    await tblra.told("4 the counts", saw, {"answer": 6, "look": 3})
