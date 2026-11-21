"""SOLUSDEV-326 P5-T17: `hardware.prepare_presence` compiles a presence plan for the existing
`hardware.flash_presence`. It parks no card (nothing touches the board), writes the route's event,
and answers with the plan id and digests only, never the source. Each call works on its own
session, never the turn's."""

import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import add_member, me
from solus_api.agent.command_auto import AUTO_TOOLS
from solus_api.agent.command_gate import COMMAND_TOOLS
from solus_api.agent.dynamic_gate import registered_tool
from solus_api.agent.execution_policy import _BRIDGE_SCHEMAS, _ONSHAPE
from solus_api.agent.modes import DIRECT_WRITE_TOOLS
from solus_api.agent.runtime import build_sol_registry
from solus_api.agent.tools.firmware_presence import make_prepare_presence_tool
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.presence import KIND, PreparePresence, PresenceService
from solus_api.hardware.presence_topology import KIND as WIRING_KIND
from solus_api.hardware.presence_topology import WiringRequest, WiringService
from solus_api.models import Artifact, DataEvent, GraphEntity, Project, SolusEntry, User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_firmware_presence import fixture_service

PREPARE = "hardware.prepare_presence"
NOTHING = [0, 0, 0, 0]


def _prepare_args(**patch: Any) -> dict[str, Any]:
    return {
        "robot_id": str(uuid.uuid4()),
        "brain_id": str(uuid.uuid4()),
        "profile_id": "nano_avr",
        "kind": "heartbeat",
        "channel": "nano.alive",
    } | patch


def _own_session() -> tuple[Any, AsyncMock]:
    """A session factory and the one session it opens, which closes like the real one."""
    own = AsyncMock()
    own.add = MagicMock()
    own.scalar.return_value = None  # no user row: no event, the plan still answers
    opened = MagicMock()
    opened.__aenter__ = AsyncMock(return_value=own)
    opened.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=opened), own


def _turn_service() -> Any:
    """The turn's service. Its session is the SSE dependency session: any use of it fails."""
    return SimpleNamespace(
        session=object(), project_id=uuid.uuid4(), user_id=uuid.uuid4(), store=None, provider=None
    )


def _prepare_registry(service: Any, sessions: Any) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(make_prepare_presence_tool(service, sessions))
    return registry


def _engine_registry(service: Any, engine: AsyncEngine) -> ToolRegistry:
    return _prepare_registry(service, async_sessionmaker(engine, expire_on_commit=False))


def _heartbeat(robot: uuid.UUID, brain: uuid.UUID) -> ToolCall:
    return ToolCall(
        tool=PREPARE,
        args=_prepare_args(
            robot_id=str(robot), brain_id=str(brain), profile_id="uno_avr", channel="uno.alive"
        ),
    )


async def _consenting(db: Any, service: Any) -> None:
    """The member consents to data collection, so a prepare would leave its event."""
    user = await db.get(User, service.user_id)
    user.data_collection_consent = True
    await db.commit()


async def _written(db: Any, project_id: uuid.UUID) -> list[int]:
    """What a prepare leaves in a project: plans, artifacts, .solus entries and its event."""
    await db.rollback()  # only what a tool committed counts
    wheres = (
        (GraphEntity, GraphEntity.kind == KIND),
        (Artifact, Artifact.project_id == project_id),
        (SolusEntry, SolusEntry.artifact_id.is_not(None)),
        (DataEvent, DataEvent.event_type == "hardware.presence_prepared"),
    )
    return [
        await db.scalar(
            select(func.count()).select_from(model).where(model.project_id == project_id, where)
        )
        for model, where in wheres
    ]


def test_prepare_is_registered_only_with_a_presence_provider_and_parks_no_card() -> None:
    registry = build_sol_registry(MagicMock(), uuid.uuid4(), presence_service=MagicMock())
    by_name = {d.name: d for d in registry.list()}
    assert {PREPARE, "hardware.flash_presence"} <= set(by_name)
    assert by_name[PREPARE].requires_confirmation is False
    assert by_name["hardware.flash_presence"].requires_confirmation is True
    assert PREPARE not in {d.name for d in build_sol_registry(MagicMock(), uuid.uuid4()).list()}


def test_prepare_is_on_no_auto_run_list_and_is_no_owned_routine() -> None:
    registry = build_sol_registry(MagicMock(), uuid.uuid4(), presence_service=MagicMock())
    lists = (AUTO_TOOLS, _ONSHAPE, set(_BRIDGE_SCHEMAS), DIRECT_WRITE_TOOLS, COMMAND_TOOLS)
    assert not any(PREPARE in names for names in lists)
    tool = registered_tool(registry, PREPARE)
    assert tool is not None and getattr(tool, "_build_authority", None) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"profile_id": "custom:fqbn"},
        {"profile_id": "esp32"},
        {"kind": "blink"},
        {"channel": 'bad";code'},
        {"channel": ""},
        {"channel": "c" * 65},
        {"robot_id": "not-a-uuid"},
        {"path": "/dev/null"},
        {"kind": "topology"},
        {"wiring_proposal_id": str(uuid.uuid4())},
    ],
)
async def test_the_schema_refuses_before_anything_is_compiled(
    patch: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wrong profile, kind or channel, an extra field, a topology kind without its accepted
    wiring proposal and a proposal on any other kind are the model's arguments to fix."""
    prepare = AsyncMock()
    monkeypatch.setattr(PresenceService, "prepare", prepare)
    sessions, _ = _own_session()
    result = await _prepare_registry(_turn_service(), sessions).invoke(
        ToolCall(tool=PREPARE, args=_prepare_args(**patch))
    )
    assert not result.ok and result.error is not None
    assert result.error.code is ToolErrorCode.INVALID_ARGS
    prepare.assert_not_awaited()
    sessions.assert_not_called()


async def test_the_service_gets_the_validated_body_and_the_source_never_reaches_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan, proposal = str(uuid.uuid4()), str(uuid.uuid4())
    prepare = AsyncMock(
        return_value={
            "plan_id": plan,
            "source": "// SECRET SKETCH TEXT",
            "source_sha256": "a" * 64,
            "binary_sha256": "b" * 64,
            "target": {"binding": "port-3-1", "serial": "S3R1AL", "vid": 1, "pid": 2},
            "profile": "nano_avr",
            "status": "prepared",
        }
    )
    monkeypatch.setattr(PresenceService, "prepare", prepare)
    sessions, own = _own_session()
    args = _prepare_args(kind="topology", wiring_proposal_id=proposal)
    result = await _prepare_registry(_turn_service(), sessions).invoke(
        ToolCall(tool=PREPARE, args=args)
    )
    assert result.ok, result.error
    assert result.value == {
        "plan_id": plan,
        "source_sha256": "a" * 64,
        "binary_sha256": "b" * 64,
        "profile": "nano_avr",
        "status": "prepared",
    }
    assert "SECRET" not in json.dumps(result.value)
    prepare.assert_awaited_once_with(
        uuid.UUID(args["robot_id"]),
        uuid.UUID(args["brain_id"]),
        PreparePresence(
            profile_id="nano_avr",
            kind="topology",
            channel="nano.alive",
            wiring_proposal_id=uuid.UUID(proposal),
        ),
    )
    own.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "status,code",
    [
        (404, ToolErrorCode.NOT_FOUND),
        (409, ToolErrorCode.UNAVAILABLE),
        (503, ToolErrorCode.UNAVAILABLE),
    ],
)
async def test_a_refusal_is_a_tool_failure_that_commits_nothing_and_closes_its_own_session(
    status: int, code: ToolErrorCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`prepare` locks the project row before it writes: closing the call's own session drops
    the lock and half a plan. The turn's session (`_turn_service`) is never touched."""
    monkeypatch.setattr(
        PresenceService,
        "prepare",
        AsyncMock(side_effect=APIError(status, "presence_x", "Prepare again")),
    )
    sessions, own = _own_session()
    result = await _prepare_registry(_turn_service(), sessions).invoke(
        ToolCall(tool=PREPARE, args=_prepare_args())
    )
    assert not result.ok and result.error is not None
    assert (result.error.code, result.error.message) == (code, "Prepare again")
    own.commit.assert_not_awaited()
    sessions.return_value.__aexit__.assert_awaited_once()


async def test_a_refused_call_leaves_the_turns_session_and_its_rows_usable(
    client: Any, alice_headers: Any, db: Any, engine: AsyncEngine, tmp_path: Any
) -> None:
    """`db` stands for the turn's SSE dependency session, which holds the turn's user: a refusal
    that rolled it back would expire that row and break the card and the audit that follow."""
    service, robot, _ = await fixture_service(client, alice_headers, db, tmp_path)
    user = await db.get(User, service.user_id)
    assert user is not None and db.in_transaction()
    result = await _engine_registry(service, engine).invoke(_heartbeat(robot, uuid.uuid4()))
    assert result.error is not None and result.error.code is ToolErrorCode.NOT_FOUND
    assert db.in_transaction()
    assert user.id == service.user_id and user.sol_mode is not None


async def test_a_turn_in_one_project_prepares_nothing_for_another_teams_robot(
    client: Any, alice_headers: Any, db: Any, engine: AsyncEngine, tmp_path: Any
) -> None:
    """Tenant isolation (CLAUDE.md §7). Alice belongs to two teams. Her turn in project A is
    handed project B's robot and brain, what a prompt-injected model would pass, and compiles and
    writes nothing. The same ids prepare in B: A's refusal is isolation, not a broken path."""
    mine, _, _ = await fixture_service(client, alice_headers, db, tmp_path / "a")
    theirs, robot, brain = await fixture_service(client, alice_headers, db, tmp_path / "b")
    await _consenting(db, mine)
    call = _heartbeat(robot, brain)

    refused = await _engine_registry(mine, engine).invoke(call)
    assert refused.error is not None and refused.error.code is ToolErrorCode.NOT_FOUND
    mine.provider.prepare.assert_not_awaited()
    theirs.provider.prepare.assert_not_awaited()
    assert await _written(db, mine.project_id) == NOTHING
    assert await _written(db, theirs.project_id) == NOTHING

    prepared = await _engine_registry(theirs, engine).invoke(call)
    assert prepared.ok, prepared.error
    assert all(await _written(db, theirs.project_id))
    assert await _written(db, mine.project_id) == NOTHING


async def test_a_teammate_prepares_nothing_for_hardware_kept_out_of_the_graph(
    client: Any, alice_headers: Any, db: Any, engine: AsyncEngine, tmp_path: Any
) -> None:
    """docs/api/hardware.md §1a: a robot its onboarder keeps out of the graph is unknown to a
    teammate's turn, and prepares for its onboarder's."""
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    entity = await db.get(GraphEntity, robot)
    entity.attrs = entity.attrs | visibility_attrs(in_graph=False, onboarded_by=service.user_id)
    await _consenting(db, service)
    registry, call = _engine_registry(service, engine), _heartbeat(robot, brain)

    with bind_scope(GraphReadScope(service.project_id, viewer_id=uuid.uuid4())):
        refused = await registry.invoke(call)
    assert refused.error is not None and refused.error.code is ToolErrorCode.NOT_FOUND
    service.provider.prepare.assert_not_awaited()
    assert await _written(db, service.project_id) == NOTHING

    with bind_scope(GraphReadScope(service.project_id, viewer_id=service.user_id)):
        prepared = await registry.invoke(call)
    assert prepared.ok, prepared.error
    assert all(await _written(db, service.project_id))


async def test_a_plan_and_its_documents_are_as_visible_as_their_robot(
    client: Any,
    alice_headers: Any,
    bob_headers: Any,
    db: Any,
    engine: AsyncEngine,
    tmp_path: Any,
) -> None:
    """docs/api/hardware.md §1a: what the onboarder prepares for a robot kept out of the graph
    (the plan, its two `.solus` documents, a wiring proposal) is unknown to a teammate, joins the
    graph with the robot and leaves it with the robot."""
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    entity = await db.get(GraphEntity, robot)
    entity.attrs = entity.attrs | visibility_attrs(in_graph=False, onboarded_by=service.user_id)
    team_id = (await db.get(Project, service.project_id)).team_id
    await db.commit()
    await add_member(client, alice_headers, bob_headers, await me(client, bob_headers), team_id)
    proposal = await WiringService(service).propose(
        robot, brain, WiringRequest(profile_id="uno_avr", mode="typed")
    )
    await db.commit()
    with bind_scope(GraphReadScope(service.project_id, viewer_id=service.user_id)):
        prepared = await _engine_registry(service, engine).invoke(_heartbeat(robot, brain))
    assert prepared.ok and prepared.value is not None, prepared.error
    plan = prepared.value["plan_id"]
    base = f"/api/v1/projects/{service.project_id}"

    async def bob_sees() -> tuple[list[str], list[str], list[str], int]:
        """The plans, presence documents and proposals bob lists, and his GET of the plan."""
        listed = []
        for kind in (KIND, "document", WIRING_KIND):
            response = await client.get(
                f"{base}/entities", headers=bob_headers, params={"type": kind}
            )
            assert response.status_code == 200, response.text
            listed.append(response.json()["data"])
        plans, documents, proposals = listed
        one = await client.get(f"{base}/entities/{plan}", headers=bob_headers)
        return (
            [row["id"] for row in plans],
            sorted(row["name"] for row in documents if row["name"].startswith("Presence ")),
            [row["id"] for row in proposals],
            one.status_code,
        )

    async def put(in_graph: bool) -> None:
        response = await client.put(
            f"{base}/hardware/entities/{robot}/graph",
            headers=alice_headers,
            json={"in_graph": in_graph},
        )
        assert response.status_code == 200, response.text

    hidden: tuple[list[str], list[str], list[str], int] = ([], [], [], 404)
    assert await bob_sees() == hidden
    await put(True)
    assert await bob_sees() == (
        [plan],
        ["Presence binary", "Presence source"],
        [proposal["proposal_id"]],
        200,
    )
    await put(False)
    assert await bob_sees() == hidden


@pytest.mark.parametrize("consent", [True, False])
async def test_prepare_retains_a_flashable_plan_and_emits_the_routes_event(
    client: Any, alice_headers: Any, db: Any, engine: AsyncEngine, tmp_path: Any, consent: bool
) -> None:
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    user = await db.get(User, service.user_id)
    user.data_collection_consent = consent
    await db.commit()
    result = await _engine_registry(service, engine).invoke(_heartbeat(robot, brain))
    assert result.ok, result.error
    value = result.value
    assert value is not None
    assert set(value) == {"plan_id", "source_sha256", "binary_sha256", "profile", "status"}
    assert "status only" not in json.dumps(value)
    await db.rollback()  # only what the tool committed counts
    events = (
        await db.scalars(
            select(DataEvent).where(
                DataEvent.project_id == service.project_id,
                DataEvent.event_type == "hardware.presence_prepared",
            )
        )
    ).all()
    assert [event.payload for event in events] == [
        {
            "plan_id": value["plan_id"],
            "robot_id": str(robot),
            "brain_id": str(brain),
            "source_sha256": value["source_sha256"],
            "binary_sha256": value["binary_sha256"],
        }
    ][: int(consent)]
    # The plan is the one `hardware.flash_presence` takes: its card reads the retained source.
    rows = await service.preview(uuid.UUID(value["plan_id"]))
    assert rows[-1]["after"] == "// status only"
    service.provider.upload.assert_not_awaited()
