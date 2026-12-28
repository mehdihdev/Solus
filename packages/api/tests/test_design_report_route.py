"""SOLUSDEV-341 (ADR-049): `POST /projects/{project_id}/design-reports`. A fake companion answers
each export with what a real KiCad 10 board gave; the real route, store and pages do the rest."""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import BOB, add_member, create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.agent.tools import circuit_simulation
from solus_api.agent.tools.shapes import ToolDescriptor, ToolResult
from solus_api.bridge.allowlist import BridgeToolSpec
from solus_api.bridge.registry import BridgeSession
from solus_api.bridge.service import ingest_result
from solus_api.models import Artifact, DataEvent, Membership, Role, User
from solus_api.reports import collect
from solus_api.reports.collect import NO_BENCH, NOT_SIMULATED, outcomes
from solus_api.reports.facts import Report
from solus_api.reports.layout import lay_out_isolated
from solus_api.routers import design_reports
from solus_api.services.artifacts import create_artifact
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_design_report_pdf import ANSWERS, FIXTURES, png

PROJECT = "bme280-qwiic/bme280-qwiic.kicad_pro"
TOOLS = (
    "list_projects", "export_design_drawings", "render_board", "check_erc", "check_board_drc",
    "simulate_circuit",
)  # fmt: skip


def entry(path: str, modified: str = "2026-12-01", is_open: bool = False) -> dict[str, Any]:
    stem = Path(path).stem
    return {
        "name": stem, "path": f"/home/x/{path}", "relative_path": path, "modified": modified,
        "open_in_kicad": is_open,
    }  # fmt: skip


class Companion:
    """Answers as the bound companion does. `replies` overrides a tool's answer."""

    def __init__(self, app: FastAPI, tools: tuple[str, ...] = TOOLS) -> None:
        self.app, self.tools = app, tools
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.replies: dict[str, dict[str, Any] | ToolResult] = {}
        self.projects = [entry(PROJECT)]
        self.saved: dict[str, str] = {}
        self.running, self.most_running = 0, 0
        self.hold: asyncio.Event | None = None
        self.session: BridgeSession | None = None

    async def _send(self, frame: str) -> None:
        data = json.loads(frame)["data"]
        self.calls.append((data["tool"].removeprefix("kicad."), data["args"]))
        asyncio.get_running_loop().create_task(self._answer(data))

    async def _file(self, call: dict[str, Any], data: bytes, media_type: str) -> dict[str, Any]:
        assert self.session is not None
        async with async_sessionmaker(self.app.state.engine, expire_on_commit=False)() as db:
            artifact = await create_artifact(
                db, self.app.state.artifact_store, project_id=self.session.project_id,
                created_by=self.session.user_id, data=data, media_type=media_type,
                source_tool=call["tool"], tool_call_id=call["call_id"],
            )  # fmt: skip
            await db.commit()
        return {
            "artifact_id": str(artifact.id), "uri": artifact.uri, "media_type": media_type,
            "storage": "local", "size_bytes": len(data),
        }  # fmt: skip

    async def _value(self, call: dict[str, Any]) -> dict[str, Any]:
        name, args = call["tool"].removeprefix("kicad."), call["args"]
        if name == "list_projects":
            return {"result": self.projects}
        if name == "render_board":
            ref = await self._file(call, png(), "image/png")
            return {"format": "png", "degraded": False, "reason": None, "artifact_ref": ref}
        if name == "export_design_drawings":
            drawing = args["drawing"]
            if args.get("fingerprint_only"):
                return {"degraded": False, "fingerprint": self.saved.get(
                    drawing, ANSWERS[drawing]["fingerprint"]
                )}  # fmt: skip
            data = (FIXTURES / f"{drawing}.pdf").read_bytes()
            return {
                **ANSWERS[drawing],
                "artifact_ref": await self._file(call, data, "application/pdf"),
            }
        return dict(ANSWERS[{"check_erc": "erc", "check_board_drc": "drc"}.get(name, "simulation")])

    async def _answer(self, call: dict[str, Any]) -> None:
        assert self.session is not None
        self.running += 1
        self.most_running = max(self.most_running, self.running)
        name = call["tool"].removeprefix("kicad.")
        if self.hold is not None and name != "list_projects":
            await self.hold.wait()
        reply = self.replies.get(
            f"{name}:{call['args'].get('drawing', '')}", self.replies.get(name)
        )
        self.running -= 0 if reply is None else 1
        if reply is None:
            reply = await self._value(call)
            self.running -= 1
        result = (
            reply.model_copy(update={"call_id": call["call_id"]})
            if isinstance(reply, ToolResult)
            else ToolResult.success(call["call_id"], reply)
        )
        ingest_result(self.session, result)

    def bind(self, user_id: str, team_id: str, project_id: str) -> None:
        async def _close(code: int) -> None:
            return None

        flags = {
            "render_board": {"returns_image": True},
            "export_design_drawings": {"returns_document": True},
        }
        inventory = tuple(
            BridgeToolSpec(
                server="kicad", remote_name=name,
                descriptor=ToolDescriptor(
                    name=f"kicad.{name}", description="d", params={"type": "object"},
                    returns={"type": "object"},
                ),
                **flags.get(name, {}),
            )
            for name in self.tools
        )  # fmt: skip
        self.session = BridgeSession(
            session_id=uuid.uuid4().hex, user_id=uuid.UUID(user_id), team_id=uuid.UUID(team_id),
            project_id=uuid.UUID(project_id), companion_instance_id="c" * 32,
            companion_version="0.1.0", protocol_version=1, connected_at=datetime.now(UTC),
            token_exp=datetime.now(UTC), inventory=inventory, send=self._send, close=_close,
            max_inflight=8,
        )  # fmt: skip
        self.app.state.bridge_sessions.bind(self.session)


class Desk:
    """Alice's project with her companion bound."""

    def __init__(self, client: AsyncClient, headers: dict[str, str], companion: Companion) -> None:
        self.client, self.headers, self.companion = client, headers, companion
        self.team = self.project = self.user = ""

    async def post(self, headers: dict[str, str] | None = None, **body: Any) -> Response:
        url = f"/api/v1/projects/{self.project}/design-reports"
        return await self.client.post(url, headers=headers or self.headers, json=body)

    async def frames(self, **body: Any) -> list[tuple[str, dict[str, Any]]]:
        response = await self.post(**body)
        assert response.status_code == 200, response.text
        return frames(response.text)


def frames(text: str) -> list[tuple[str, dict[str, Any]]]:
    parts = [block.split("\n", 1) for block in text.strip().split("\n\n")]
    return [(a.removeprefix("event: "), json.loads(b.removeprefix("data: "))) for a, b in parts]


@pytest.fixture
async def desk(client: AsyncClient, app: FastAPI, alice_headers: dict[str, str]) -> Desk:
    circuit_simulation._LAST.clear()
    desk = Desk(client, alice_headers, Companion(app))
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    me = (await client.get("/api/v1/users/me", headers=alice_headers)).json()["data"]
    desk.team, desk.project, desk.user = team["id"], project["id"], me["id"]
    desk.companion.bind(desk.user, desk.team, desk.project)
    return desk


async def test_a_report_is_made_one_export_at_a_time_and_kept_in_the_chat(
    desk: Desk, db: AsyncSession
) -> None:
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    base = f"/api/v1/projects/{desk.project}"
    created = await desk.client.post(f"{base}/sol/conversations", headers=desk.headers, json={})
    chat = created.json()["data"]["id"]

    got = await desk.frames(conversation_id=chat)

    assert [kind for kind, _ in got] == ["progress"] * 8 + ["report"]
    assert [data["step"] for _, data in got[:-1]] == list(range(1, 9))
    card = got[-1][1]
    assert card["media_type"] == "application/pdf" and card["source_tool"] == "design_report"
    assert card["title"] == "bme280-qwiic design report" and "8 sheets" in card["summary"]
    assert desk.companion.most_running == 1
    assert [name for name, _ in desk.companion.calls] == [
        "list_projects", "export_design_drawings", "export_design_drawings", "simulate_circuit",
        "render_board", "render_board", "render_board", "check_erc", "check_board_drc",
        "export_design_drawings", "export_design_drawings",
    ]  # fmt: skip
    simulated = dict(desk.companion.calls)["simulate_circuit"]
    assert simulated == {
        "schematic_path": "bme280-qwiic/bme280-qwiic.kicad_sch", "include_board": True,
        "include_trace": True,
    }  # fmt: skip

    content = await desk.client.get(
        f"{base}/artifacts/{card['artifact_id']}/content", headers=desk.headers
    )
    assert content.status_code == 200 and content.content.startswith(b"%PDF-")
    turns = await desk.client.get(f"{base}/sol/conversations/{chat}/turns", headers=desk.headers)
    kept = [(t["role"], t["content"], t["attrs"]) for t in turns.json()["data"]]
    assert ("user", "/report", {}) in kept
    assert ("assistant", "bme280-qwiic design report.", {"artifacts": [card]}) in kept
    events = await db.scalars(
        select(DataEvent).where(DataEvent.event_type == "design_report.created")
    )
    (payload,) = [event.payload for event in events]
    assert payload == {
        "sheets": 8, "bytes": len(content.content), "has_board": True, "simulation": "pass",
        "erc": "warning", "drc": "warning",
    }  # fmt: skip


async def test_no_model_is_called_and_no_credits_are_spent(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.orchestration.gateway import CompletionStream

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("a report must never reach the model gateway")

    monkeypatch.setattr(CompletionStream, "__init__", refuse)
    for name, owner in list(sys.modules.items()):
        if name.startswith("solus_api.") and hasattr(owner, "complete"):
            monkeypatch.setattr(owner, "complete", refuse)
    assert (await desk.frames())[-1][0] == "report"


async def test_several_designs_are_offered_last_simulated_then_open_then_newest(desk: Desk) -> None:
    desk.companion.projects = [
        entry("old/old.kicad_pro", "2026-01-01"), entry("new/new.kicad_pro", "2026-12-20"),
        entry("open/open.kicad_pro", "2026-02-01", True), entry(PROJECT, "2026-03-01"),
        {"name": "no path"},
    ]  # fmt: skip
    last = PROJECT.replace(".kicad_pro", ".kicad_sch")
    circuit_simulation._remember(uuid.UUID(desk.project), uuid.UUID(desk.user), last)

    ((kind, data),) = await desk.frames()

    assert kind == "designs"
    assert [d["name"] for d in data["designs"]] == ["bme280-qwiic", "open", "new", "old"]
    assert "path" not in data["designs"][0]
    assert [name for name, _ in desk.companion.calls] == ["list_projects"]
    assert (await desk.frames(project_path=PROJECT))[-1][0] == "report"


@pytest.mark.parametrize("path", ["../../etc/passwd", "other/other.kicad_pro"])
async def test_a_path_the_folder_does_not_hold_is_never_sent_on(desk: Desk, path: str) -> None:
    ((kind, data),) = await desk.frames(project_path=path)
    assert kind == "error" and data["code"] == "no_design"
    assert [name for name, _ in desk.companion.calls] == ["list_projects"]


async def test_an_empty_folder_says_so(desk: Desk) -> None:
    desk.companion.projects = []
    ((kind, data),) = await desk.frames()
    assert (kind, data["code"]) == ("error", "no_design")


@pytest.mark.parametrize("drawing", ["schematic", "board"])
async def test_a_design_that_changed_meanwhile_stops_the_report(
    desk: Desk, db: AsyncSession, drawing: str
) -> None:
    desk.companion.saved[drawing] = "0000:1111"
    kind, data = (await desk.frames())[-1]
    assert (kind, data["code"]) == ("error", "design_changed")
    kept = await db.scalars(select(Artifact).where(Artifact.source_tool == "design_report"))
    assert kept.all() == []


async def test_a_design_without_a_board_asks_for_nothing_of_one(desk: Desk) -> None:
    desk.companion.replies["export_design_drawings:board"] = {"absent": True, "degraded": True}
    assert (await desk.frames())[-1][0] == "report"
    names = [name for name, _ in desk.companion.calls]
    assert "render_board" not in names and "check_board_drc" not in names
    assert dict(desk.companion.calls)["simulate_circuit"]["include_board"] is False


async def test_parts_that_fail_leave_a_report_that_says_so(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = ToolResult.model_validate(
        {"call_id": "x", "ok": False, "error": {"code": "tool_error", "message": "invalid_bench"}}
    )
    desk.companion.replies |= {
        "simulate_circuit": failed,
        "render_board": {"degraded": True, "reason": "no kicad-cli"},
        "check_erc": {"checked": False, "reason": "unsupported_symbol", "violations": []},
        "check_board_drc": {"checked": "maybe"},
        "export_design_drawings:board": {"degraded": True, "reason": "too big", "facts": {}},
    }
    seen: list[Report] = []

    async def kept(report: Report) -> tuple[bytes, int]:
        seen.append(report)
        return await lay_out_isolated(report)

    monkeypatch.setattr(collect, "lay_out_isolated", kept)
    assert (await desk.frames())[-1][0] == "report"
    why = seen[0].why
    assert why["simulation"] == NOT_SIMULATED and why["board"] == "too big"
    assert "several sheets" in why["erc"] and set(why) == {
        "simulation", "board", "pictures", "erc", "drc",
    }  # fmt: skip
    assert outcomes(seen[0]) == {"simulation": "not_run", "erc": "not_run", "drc": "not_run"}


async def test_a_file_that_is_no_pdf_is_refused(desk: Desk) -> None:
    class Forged(Companion):
        async def _file(self, call: dict[str, Any], data: bytes, media_type: str) -> dict[str, Any]:
            return await super()._file(call, b"<html>", media_type)

    forged = Forged(desk.companion.app)
    forged.bind(desk.user, desk.team, desk.project)
    kind, data = (await desk.frames())[-1]
    assert (kind, data["code"]) == ("error", "schematic_unavailable")


async def test_one_report_at_a_time_and_closing_it_stops_the_work(desk: Desk, app: FastAPI) -> None:
    desk.companion.hold = asyncio.Event()
    first = asyncio.create_task(desk.post())
    while len(desk.companion.calls) < 2:
        await asyncio.sleep(0.01)
    second = await desk.post()
    assert second.status_code == 409 and second.json()["error"]["code"] == "report_running"

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    desk.companion.hold.set()
    await asyncio.sleep(0.05)
    assert app.state.design_reports_running == set()
    assert len(desk.companion.calls) == 2
    assert (await desk.frames())[-1][0] == "report"


async def test_reports_are_limited_by_the_hour_and_a_question_is_not_one(
    desk: Desk, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await db.execute(update(User).values(data_collection_consent=True))
    await db.commit()
    monkeypatch.setattr(design_reports, "REPORTS_PER_HOUR", 1)
    desk.companion.projects.append(entry("b/b.kicad_pro"))
    assert (await desk.frames())[-1][0] == "designs"
    assert (await desk.frames(project_path=PROJECT))[-1][0] == "report"
    kind, data = (await desk.frames(project_path=PROJECT))[-1]
    assert (kind, data["code"]) == ("error", "rate_limited")
    events = await db.scalars(
        select(DataEvent).where(DataEvent.event_type == "rate_limit.exceeded")
    )
    assert [event.payload for event in events] == [
        {"budget": "design_reports", "retry_after_seconds": 3600}
    ]


async def test_asking_which_design_has_a_limit_of_its_own(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(design_reports, "LISTINGS_PER_HOUR", 1)
    desk.companion.projects.append(entry("b/b.kicad_pro"))
    assert (await desk.frames())[-1][0] == "designs"
    kind, data = (await desk.frames())[-1]
    assert (kind, data["code"]) == ("error", "rate_limited")
    assert len(desk.companion.calls) == 1


async def test_a_long_path_of_ordinary_names_makes_a_report(desk: Desk) -> None:
    path = "robotics-projects/arm-v2/SensorBoards/bme280-qwiic/bme280-qwiic.kicad_pro"
    desk.companion.projects = [entry(path)]
    assert (await desk.frames())[-1][0] == "report"
    assert desk.companion.calls[1][1]["project_path"] == path


async def test_a_path_that_looks_like_a_key_stays_hidden_and_says_why(desk: Desk) -> None:
    opaque = "a8Kq2ZxW9vLm4Rt7Yp1Nc6Bd3Fg5Hj0QsUeTiOwX"
    desk.companion.projects = [entry(f"boards/{opaque}.kicad_pro")]
    response = await desk.post()
    ((kind, data),) = frames(response.text)
    assert (kind, data["code"]) == ("error", "unusable_path") and opaque not in response.text


async def test_a_design_without_a_test_bench_says_so_and_is_asked_once(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = "invalid_bench: bench is needed: none was run on this design"
    desk.companion.replies["simulate_circuit"] = ToolResult.model_validate(
        {"call_id": "x", "ok": False, "error": {"code": "tool_error", "message": message}}
    )
    seen: list[Report] = []

    async def kept(report: Report) -> tuple[bytes, int]:
        seen.append(report)
        return await lay_out_isolated(report)

    monkeypatch.setattr(collect, "lay_out_isolated", kept)
    assert (await desk.frames())[-1][0] == "report"
    assert seen[0].why["simulation"] == NO_BENCH
    assert [name for name, _ in desk.companion.calls].count("simulate_circuit") == 1


async def test_a_person_who_lost_the_chat_meanwhile_gets_nothing_stored(
    desk: Desk, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = f"/api/v1/projects/{desk.project}/sol/conversations"
    chat = (await desk.client.post(base, headers=desk.headers, json={})).json()["data"]["id"]

    async def meanwhile(report: Report) -> tuple[bytes, int]:
        await desk.client.delete(f"{base}/{chat}", headers=desk.headers)
        return await lay_out_isolated(report)

    monkeypatch.setattr(collect, "lay_out_isolated", meanwhile)
    kind, data = (await desk.frames(conversation_id=chat))[-1]
    assert (kind, data["code"]) == ("error", "no_access")
    kept = await db.scalars(select(Artifact).where(Artifact.source_tool == "design_report"))
    assert kept.all() == []


async def test_an_unexpected_failure_shows_no_detail(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(_: Report) -> None:
        raise RuntimeError("secret path /Users/x")

    monkeypatch.setattr(collect, "lay_out_isolated", boom)
    kind, data = (await desk.frames())[-1]
    assert (kind, data["code"]) == ("error", "report_failed") and "secret" not in str(data)


async def test_without_a_companion_or_its_drawings_tool_it_is_a_plain_409(
    desk: Desk, app: FastAPI
) -> None:
    Companion(app, tools=("list_projects",)).bind(desk.user, desk.team, desk.project)
    assert (await desk.post()).json()["error"]["code"] == "kicad_unavailable"
    app.state.bridge_sessions = type(app.state.bridge_sessions)()
    offline = await desk.post()
    assert offline.status_code == 409 and offline.json()["error"]["code"] == "companion_offline"


async def test_nobody_else_reaches_alices_companion_or_chat(
    desk: Desk, db: AsyncSession, bob_headers: dict[str, str]
) -> None:
    assert (await desk.post(bob_headers)).status_code == 404
    assert (
        await desk.client.post(f"/api/v1/projects/{desk.project}/design-reports")
    ).status_code == 401
    base = f"/api/v1/projects/{desk.project}"
    created = await desk.client.post(f"{base}/sol/conversations", headers=desk.headers, json={})
    chat = created.json()["data"]["id"]

    # A viewer makes no report; a member has only their own companion and their own chats.
    await add_member(desk.client, desk.headers, bob_headers, BOB, desk.team, "viewer")
    assert (await desk.post(bob_headers)).status_code == 403
    bob = (await desk.client.get("/api/v1/users/me", headers=bob_headers)).json()["data"]["id"]
    await db.execute(
        update(Membership).where(Membership.user_id == uuid.UUID(bob)).values(role=Role.MEMBER)
    )
    await db.commit()
    assert (await desk.post(bob_headers)).json()["error"]["code"] == "companion_offline"
    own = Companion(desk.companion.app)
    own.bind(bob, desk.team, desk.project)
    assert (await desk.post(bob_headers, conversation_id=chat)).status_code == 404
    assert own.calls == []
    turns = await desk.client.get(f"{base}/sol/conversations/{chat}/turns", headers=desk.headers)
    assert turns.json()["data"] == []
    assert (await desk.post(conversation_id=str(uuid.uuid4()))).status_code == 404
    assert desk.companion.calls == []


async def test_a_person_removed_from_the_team_meanwhile_gets_nothing_stored(
    desk: Desk, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def meanwhile(report: Report) -> tuple[bytes, int]:
        await db.execute(
            update(Membership)
            .where(Membership.user_id == uuid.UUID(desk.user))
            .values(deleted_at=datetime.now(UTC))
        )
        await db.commit()
        return await lay_out_isolated(report)

    monkeypatch.setattr(collect, "lay_out_isolated", meanwhile)
    kind, data = (await desk.frames())[-1]
    assert (kind, data["code"]) == ("error", "no_access")
    kept = await db.scalars(select(Artifact).where(Artifact.source_tool == "design_report"))
    assert kept.all() == []


async def test_unknown_fields_are_refused(desk: Desk) -> None:
    assert (await desk.post(tools=["kicad.write"])).status_code == 422
