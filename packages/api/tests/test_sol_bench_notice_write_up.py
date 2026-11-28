"""SOLUSDEV-330 P4-18: the stopped notice answered from the session's write-up (P4 spec 1.18,
ruling 10, `docs/wireflows/live-bench.md` §12 state 7).

A `stopped` bench notice for a run whose write-up is written is answered from it, as its reader is
shown it, with no model call: the saved line, at most three what_happened lines, the first
findings line with its time, the comparison sentence when one is shown, and in Guide mode the two
Guide sentences. A notice that arrives while the write-up is still being written waits for it, up
to `PRESET_WAIT_SECONDS`; one still writing then goes to the model as before. Every other event
is unchanged. The REAL `LlmRunner` runs against a scripted model whose calls are counted.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fixtures.fake_systems import FakeSolSystems
from httpx import AsyncClient, Response
from solus_api.agent.runtime import LlmRunner
from solus_api.graph import kinds
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunFinding
from solus_api.livebench.runs.recording_types import FindingOccurrence
from solus_api.livebench.runs.write_up import writing_stamp
from solus_api.livebench.runs.write_up_plan import GUIDE_LINES
from solus_api.models import DataEvent, GraphEntity, SolMode, utcnow
from solus_api.orchestration.providers import Usage
from solus_api.routers import sol, sol_bench_notice, sol_bench_preset
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_bench_run_tools import _BRT_SECRET, _brt_entity
from test_run_subject import _hide
from test_sol import _create_conversation
from test_write_up import _twu_attrs, _twu_file, _twu_finding, _twu_mode, _twu_part, _TwuRig
from test_write_up import twu as twu

_TNW_SAVED = "Session saved. I wrote this from what the session had: {parts}."
_TNW_COMPARED = "There is an earlier session, so I compared them."
_TNW_CHIP = "Open the session from its chip to see the timeline."
_TNW_MARKUP = "**x** [y](http://z)"
_TNW_SECOND = timedelta(seconds=1)


class _TnwModel:
    """Plays every provider: one prose answer, no tool call. Counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def stream(self, model_name: str, query: str, **_: Any) -> AsyncIterator[str | Usage]:
        self.calls += 1
        yield "Noted."
        yield Usage(tokens_in=5, tokens_out=2)


@dataclass
class _TnwRig:
    rig: _TwuRig
    app: FastAPI
    client: AsyncClient
    db: AsyncSession
    model: _TnwModel
    headers: dict[str, dict[str, str]]
    chats: dict[str, str]

    async def post(self, event: str, ref: uuid.UUID, who: str = "alice") -> Response:
        url = f"{self.rig.team.url('sol', 'conversations', self.chats[who])}/messages"
        body = {"notice": {"kind": "bench", "event": event, "ref": str(ref)}}
        return await self.client.post(url, headers=self.headers[who], json=body)

    async def written(self, run_id: uuid.UUID) -> dict[str, Any]:
        """Write the run up as Alice with no model (the fixed lines): the stored write-up."""
        await self.rig.write(self.rig.writer(None), run_id)
        return dict((await _twu_attrs(self.db, run_id))["write_up"])

    async def notices_on_the_run(self, run_id: uuid.UUID) -> int | None:
        calls = (await _twu_attrs(self.db, run_id)).get("model_calls") or {}
        return calls.get("notice")

    async def events(self) -> list[dict[str, Any]]:
        stored = select(DataEvent).where(DataEvent.event_type == "bench.notice_sent")
        rows = await self.db.scalars(stored.order_by(DataEvent.created_at))
        return [dict(row.payload) for row in rows.all()]


@pytest.fixture
async def tnw(
    twu: _TwuRig,
    app: FastAPI,
    client: AsyncClient,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_TnwRig]:
    """The write-up rig, the REAL runner on a counted scripted model, both members' chats, the
    notice tables empty, the per-minute turn gate open, and the app's writer with no provider."""
    model = _TnwModel()
    adapters = {"anthropic": model, "openai": model, "google": model}
    app.state.agent_runner = LlmRunner(adapters=adapters)
    app.state.sol_systems = FakeSolSystems()
    monkeypatch.setattr(app.state.write_ups, "complete", None)
    monkeypatch.setattr(sol, "check_frequency_cap", _tnw_open_gate)
    for table in ("_bn_windows", "_bn_once", "_bn_caps", "_bn_ceilings"):
        monkeypatch.setattr(sol_bench_notice, table, sol_bench_notice._BnTable())
    chats = {
        "alice": (await _create_conversation(client, alice_headers, twu.team.project))["id"],
        "bob": (await _create_conversation(client, bob_headers, twu.team.project))["id"],
    }
    headers = {"alice": alice_headers, "bob": bob_headers}
    yield _TnwRig(twu, app, client, db, model, headers, chats)


async def _tnw_open_gate(*_args: Any, **_kwargs: Any) -> None:
    """The per-minute turn gate, open: it counts real seconds per user for the whole process."""


def _tnw_said(answer: Response) -> str:
    """The text of the turn's one assistant message frame."""
    assert answer.status_code == 200, answer.text
    said = []
    for frame in answer.text.split("\n\n"):
        lines = frame.split("\n")
        if lines[0] == "event: message" and len(lines) > 1:
            said.append(json.loads(lines[1].removeprefix("data: "))["content"])
    assert len(said) == 1, answer.text
    return str(said[0])


def _tnw_timed(finding: RunFinding) -> RunFinding:
    """The finding with one occurrence, a second long from its first sighting: a time to show."""
    seen = FindingOccurrence(from_at=finding.first_seen, to_at=finding.first_seen + _TNW_SECOND)
    return finding.model_copy(update={"occurrences": [seen]})


def _tnw_texts(write_up: dict[str, Any], block: str) -> list[str]:
    """A stored block's lines, without its Guide line."""
    lines = write_up["blocks"][block] or []
    return [line["text"] for line in lines if line["text"] != GUIDE_LINES[block]]


async def _tnw_writing(db: AsyncSession, run_id: uuid.UUID) -> None:
    """Stamp the run's write-up `writing`, as the stop's final save does."""
    row = await db.get(GraphEntity, run_id, populate_existing=True)
    assert row is not None
    stamp = writing_stamp("expert", utcnow()).model_dump(mode="json")
    row.attrs = {**row.attrs, run_store.WRITE_UP: stamp}
    await db.commit()


def _tnw_slow_write(tnw: _TnwRig, monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event) -> None:
    """The app writer's write, held until `gate` opens, then as shipped."""
    writer = tnw.app.state.write_ups
    real = writer.write

    async def held(*args: Any, **kwargs: Any) -> Any:
        await gate.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(writer, "write", held)


async def test_a_stopped_notice_answers_from_the_written_write_up_with_no_model_call(
    tnw: _TnwRig,
) -> None:
    """The saved line, the first three what_happened lines, the first findings line with its
    time and, for a second session of the same parts, the comparison sentence; no model call
    and no `notice` call on the run. The caps and `bench.notice_sent` are as before, and the
    other events still go to the model."""
    rig, db = tnw.rig, tnw.db
    elbow, wrist = await _twu_part(rig, db, "elbow"), await _twu_part(rig, db, "wrist")
    await _twu_file(rig, db, [elbow, wrist], at=0)
    warm = _tnw_timed(_twu_finding(elbow.entity_id, "elbow runs warm", at=65))
    run_id = await _twu_file(rig, db, [elbow, wrist], at=60, findings=[warm])
    stored = await tnw.written(run_id)

    answer = await tnw.post("stopped", run_id)
    again = await tnw.post("stopped", run_id)

    assert tnw.model.calls == 0
    assert _tnw_said(answer) == "\n\n".join(
        [
            _TNW_SAVED.format(parts="2 parts"),
            *_tnw_texts(stored, "what_happened")[:3],
            "00:05.0 · elbow runs warm",
            _TNW_COMPARED,
        ]
    )
    assert len(_tnw_texts(stored, "what_happened")) == 4
    assert await tnw.notices_on_the_run(run_id) is None
    assert again.status_code == 409 and again.json()["error"]["code"] == "notice_debounced"

    opened = await tnw.post("opened", run_id)

    assert _tnw_said(opened) == "Noted." and tnw.model.calls == 1
    assert await tnw.notices_on_the_run(run_id) == 1
    assert await tnw.events() == [
        {"event": "stopped", "key": "run", "count": 1},
        {"event": "opened", "key": "run", "count": 2},
    ]


async def test_a_notice_sent_while_the_write_up_is_writing_waits_for_it(
    tnw: _TnwRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The desktop sends the notice before the write-up is done: the preset waits for the
    scheduled write (`settled`) and answers from it once it is written, with no model call."""
    rig, db = tnw.rig, tnw.db
    run_id = await _twu_file(rig, db, [await _twu_part(rig, db, "elbow")])
    await _tnw_writing(db, run_id)
    gate = asyncio.Event()
    _tnw_slow_write(tnw, monkeypatch, gate)
    tnw.app.state.write_ups.schedule(rig.project, run_id)
    asyncio.get_running_loop().call_later(0.3, gate.set)

    answer = await tnw.post("stopped", run_id)

    assert tnw.model.calls == 0
    assert _tnw_said(answer).startswith(_TNW_SAVED.format(parts="1 part"))
    assert "elbow: 2 signals recorded." in _tnw_said(answer)
    assert (await _twu_attrs(db, run_id))["write_up"]["state"] == "written"
    assert await tnw.notices_on_the_run(run_id) is None


async def test_a_write_up_still_writing_at_the_wait_goes_to_the_model(
    tnw: _TnwRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig, db = tnw.rig, tnw.db
    run_id = await _twu_file(rig, db, [await _twu_part(rig, db, "elbow")])
    await _tnw_writing(db, run_id)
    gate = asyncio.Event()
    _tnw_slow_write(tnw, monkeypatch, gate)
    monkeypatch.setattr(sol_bench_notice, "PRESET_WAIT_SECONDS", 0.2)
    tnw.app.state.write_ups.schedule(rig.project, run_id)

    answer = await tnw.post("stopped", run_id)
    gate.set()
    await tnw.app.state.write_ups.settled(run_id, timeout=10.0)

    assert _tnw_said(answer) == "Noted." and tnw.model.calls == 1
    assert await tnw.notices_on_the_run(run_id) == 1


async def test_a_teammates_answer_leaves_out_their_hidden_parts(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    robot = await _brt_entity(db, rig.project, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _twu_part(rig, db, "elbow", "arm/elbow")
    secret = await _twu_part(rig, db, _BRT_SECRET, "usb:SECRET")
    await _hide(db, rig.alice, secret.entity_id)
    found = _tnw_timed(_twu_finding(secret.entity_id, f"{_BRT_SECRET} stalled"))
    run_id = await _twu_file(rig, db, [elbow, secret], robot=robot, findings=[found])
    await tnw.written(run_id)

    his = _tnw_said(await tnw.post("stopped", run_id, "bob"))
    hers = _tnw_said(await tnw.post("stopped", run_id))

    assert tnw.model.calls == 0
    assert _BRT_SECRET not in his and his.startswith(_TNW_SAVED.format(parts="1 part"))
    assert _BRT_SECRET in hers and hers.startswith(_TNW_SAVED.format(parts="2 parts"))
    assert "00:05.0 · " not in his and f"00:05.0 · {_BRT_SECRET} stalled" in hers


async def test_markup_in_a_part_name_shows_as_its_characters(tnw: _TnwRig) -> None:
    rig, db = tnw.rig, tnw.db
    run_id = await _twu_file(rig, db, [await _twu_part(rig, db, _TNW_MARKUP, "usb:MARKUP")])
    await tnw.written(run_id)

    said = _tnw_said(await tnw.post("stopped", run_id))

    assert r"\*\*x\*\* \[y\]\(http://z\): 2 signals recorded\." not in said
    assert r"\*\*x\*\* \[y\]\(http://z\): 2 signals recorded." in said
    assert _TNW_MARKUP not in said


def test_plain_escapes_every_markdown_character_and_keeps_one_line() -> None:
    plain = sol_bench_preset._bnp_plain("a\\b`c*d_e[f]g(h)i<j>k#l|m~n\nnext")
    assert plain == r"a\\b\`c\*d\_e\[f\]g\(h\)i\<j\>k\#l\|m\~n next"
    assert sol_bench_preset._bnp_plain("x" * 400) == "x" * 300
    times = [sol_bench_preset._bnp_at(ms) for ms in (125_380, 0, -1, None)]
    assert times == ["02:05.3 · ", "00:00.0 · ", "before the recording · ", ""]


async def test_a_guide_readers_answer_adds_the_guide_sentences_and_is_otherwise_equal(
    tnw: _TnwRig,
) -> None:
    """Stored in Guide mode, read by Alice in Expert mode and by Bob in Guide mode: Alice's has
    no Guide sentence (the stored Guide line is left out), Bob's has both."""
    rig, db = tnw.rig, tnw.db
    await _twu_mode(db, rig.alice, SolMode.GUIDE)
    run_id = await _twu_file(rig, db, [await _twu_part(rig, db, "elbow")])
    stored = await tnw.written(run_id)
    await _twu_mode(db, rig.alice, SolMode.EXPERT)
    await _twu_mode(db, rig.bob, SolMode.GUIDE)

    expert = _tnw_said(await tnw.post("stopped", run_id))
    guide = _tnw_said(await tnw.post("stopped", run_id, "bob"))

    assert stored["sol_mode"] == "guide"
    what = _tnw_texts(stored, "what_happened")
    assert expert == "\n\n".join([_TNW_SAVED.format(parts="1 part"), *what, "No findings."])
    assert GUIDE_LINES["what_happened"] not in expert and _TNW_CHIP not in expert
    assert guide == "\n\n".join(
        [
            _TNW_SAVED.format(parts="1 part"),
            *what,
            GUIDE_LINES["what_happened"],
            "No findings.",
            _TNW_CHIP,
        ]
    )
    assert tnw.model.calls == 0
