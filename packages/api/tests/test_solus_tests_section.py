"""SOLUSDEV-330 P9-04: the `.solus` section `tests` through main's `.solus` routes
(docs/api/solus.md §1, §2, §3.2, §4, §5 and `add_solus_entry`). Only SOL's card creates a test, so
the POST refuses every body kind; any member renames, edits and deletes one with no card (decision
40); the PATCH takes the editable part only; another team's test is 404 everywhere."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from conftest import add_member, bearer, me
from httpx import AsyncClient, Response
from solus_api.agent.prompt import system_prompt
from solus_api.agent.tools import ToolCall, ToolRegistry
from solus_api.agent.tools.solus_entry import (
    ADD_SOLUS_ENTRY_DESCRIPTOR,
    build_add_solus_entry_tool,
)
from solus_api.agent.tools.tool import ToolException
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.sim_tests.sim_test_types import BenchTestSpec, fresh_test
from solus_api.models import (
    DataEvent,
    Domain,
    GraphEntity,
    SolMode,
    SolusEntry,
    SolusSection,
    User,
)
from solus_api.services.solus_config import add_text_entry
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_solus_config import _post, _project, _upload

POST_REFUSAL = (
    "Tests are saved by SOL with bench.save_test. Edit or delete one here once it exists."
)
NAME_REFUSAL = "A test's name is one line of at most 120 characters."
UNKNOWN_PART = "Unknown part in this project."
TOOL_REFUSAL = "The tests section takes no notes; save a test with bench.save_test."
CAROL = {"sub": "00000000-0000-0000-0000-0000000ca201", "email": "carol@example.com"}
#: `add_solus_entry` at HEAD before the eighth section, byte for byte (docs/api/solus.md: "its
#: text is what it was before the eighth section").
HEAD_DESCRIPTION = (
    "File a short note into a section of this project's .solus — the team's project-level "
    "configuration. Sections: goals = Goals; constraints = Constraints; documentation = "
    "Documentation; errors = Error logging; environment = Environment; members = Members; "
    "history = History. Use it when the person asks you to find or record something for a "
    "section; name your sources in the text. Do not file when you found nothing."
)
HEAD_PARAMS = {
    "type": "object",
    "properties": {
        "section": {
            "type": "string",
            "enum": [
                "goals",
                "constraints",
                "documentation",
                "errors",
                "environment",
                "members",
                "history",
            ],
        },
        "subsection": {"type": "string", "minLength": 1, "maxLength": 32},
        "text": {"type": "string", "minLength": 1, "maxLength": 4000},
    },
    "required": ["section", "text"],
    "additionalProperties": False,
}


def _tsts_spec(part: uuid.UUID, *, notes: str | None = None, extra: Any = None) -> dict[str, Any]:
    spec = BenchTestSpec.model_validate(
        {
            "part_ids": [str(part)],
            "routine": {
                "kind": "sweep",
                "duration_s": 4.0,
                "waypoints": None,
                "sweep": {
                    "part_id": str(part),
                    "lower_rad": -0.5,
                    "upper_rad": 0.5,
                    "speed_rad_s": 0.25,
                },
            },
            "pass_rule": [{"rule_ids": ["tracking_error_stall"], "part_ids": []}],
            "notes": notes,
        }
    ).model_dump(mode="json")
    return spec if extra is None else {**spec, **extra}


async def _tsts_part(
    db: AsyncSession, project_id: str, name: str, attrs: dict[str, Any] | None = None
) -> uuid.UUID:
    part = GraphEntity(
        project_id=uuid.UUID(project_id),
        kind="part",
        domain=Domain.ELECTRICAL,
        origin="manual",
        name=name,
        attrs=attrs or {},
    )
    db.add(part)
    await db.commit()
    return part.id


async def _tsts_test(db: AsyncSession, project_id: str, part: uuid.UUID) -> str:
    """A test as SOL's card stores one (author `sol`, the stored shape)."""
    stored = fresh_test(BenchTestSpec.model_validate(_tsts_spec(part)))
    entry = await add_text_entry(
        db,
        uuid.UUID(project_id),
        SolusSection.TESTS,
        "Sweep the shoulder",
        author="sol",
        created_by=None,
        payload=stored.model_dump(mode="json"),
    )
    await db.commit()
    return str(entry.id)


async def _tsts_teammate(
    client: AsyncClient,
    alice: dict[str, str],
    bob: dict[str, str],
    team_id: str,
    role: str = "member",
) -> dict[str, Any]:
    user: dict[str, Any] = await me(client, bob)
    await add_member(client, alice, bob, user, team_id, role=role)
    return user


def _tsts_url(project_id: str, entry_id: str, tail: str = "") -> str:
    return f"/api/v1/projects/{project_id}/solus/entries/{entry_id}{tail}"


async def _tsts_patch(
    client: AsyncClient, headers: dict[str, str], project_id: str, entry_id: str, body: Any
) -> Response:
    return await client.patch(_tsts_url(project_id, entry_id), json=body, headers=headers)


async def _tsts_patch_payload(
    client: AsyncClient, headers: dict[str, str], project_id: str, entry_id: str, payload: Any
) -> Response:
    url = _tsts_url(project_id, entry_id, "/payload")
    return await client.patch(url, json={"payload": payload}, headers=headers)


async def _tsts_count(db: AsyncSession, project_id: str) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(SolusEntry)
        .where(
            SolusEntry.project_id == uuid.UUID(project_id),
            SolusEntry.section == SolusSection.TESTS,
        )
    )
    return int(count or 0)


async def _tsts_stored(db: AsyncSession, entry_id: str) -> SolusEntry:
    db.expire_all()
    entry = await db.get(SolusEntry, uuid.UUID(entry_id))
    assert entry is not None
    return entry


def _tsts_refused(resp: Response, status: int, message: str | None = None) -> None:
    assert resp.status_code == status, resp.text
    if message is not None:
        assert resp.json()["error"]["message"] == message


# ---------------------------------------------------------------------------- GET / POST


async def test_get_answers_a_tests_key_with_the_stored_shape(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _ = await _project(client, alice_headers)
    resp = await client.get(f"/api/v1/projects/{project_id}/solus", headers=alice_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["sections"]["tests"] == []
    entry_id = await _tsts_test(db, project_id, await _tsts_part(db, project_id, "Shoulder"))
    resp = await client.get(f"/api/v1/projects/{project_id}/solus", headers=alice_headers)
    (row,) = resp.json()["data"]["sections"]["tests"]
    assert row["id"] == entry_id and row["kind"] == "sol" and row["author"] == "sol"
    assert row["text"] == "Sweep the shoulder"
    assert set(row["payload"]) == {
        "schema_version",
        "spec",
        "fingerprint",
        "last_result",
        "running",
    }


async def test_post_into_tests_is_refused_for_every_body_kind(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _ = await _project(client, alice_headers)
    artifact_id = await _upload(client, alice_headers, project_id)
    for body in (
        {"kind": "text", "text": "Sweep the shoulder"},
        {"kind": "artifact", "artifact_id": artifact_id, "name": "test.pdf"},
        {"kind": "config", "payload": {}},
    ):
        resp = await _post(client, alice_headers, project_id, "tests", body)
        _tsts_refused(resp, 422, POST_REFUSAL)
        assert resp.json()["error"]["code"] == "validation_error"
    assert await _tsts_count(db, project_id) == 0


# --------------------------------------------------------------------------------- PATCH


async def test_a_two_line_name_is_refused_and_a_teammate_renames_with_no_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    project_id, team_id = await _project(client, alice_headers)
    await _tsts_teammate(client, alice_headers, bob_headers, team_id)
    entry_id = await _tsts_test(db, project_id, await _tsts_part(db, project_id, "Shoulder"))
    for bad in ("Sweep\nthe shoulder", "x" * 121):
        resp = await _tsts_patch(client, bob_headers, project_id, entry_id, {"text": bad})
        _tsts_refused(resp, 422, NAME_REFUSAL)
    assert (await _tsts_stored(db, entry_id)).text == "Sweep the shoulder"
    body = {"text": "  Shoulder sweep  "}
    resp = await _tsts_patch(client, bob_headers, project_id, entry_id, body)
    assert resp.status_code == 200, resp.text
    assert (await _tsts_stored(db, entry_id)).text == "Shoulder sweep"


@pytest.mark.parametrize(
    "extra",
    [{"last_result": None}, {"fingerprint": "0" * 64}, {"running": None}],
    ids=["last_result", "fingerprint", "running"],
)
async def test_a_payload_edit_naming_a_stored_only_key_is_refused(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession, extra: dict[str, Any]
) -> None:
    project_id, _ = await _project(client, alice_headers)
    part = await _tsts_part(db, project_id, "Shoulder")
    entry_id = await _tsts_test(db, project_id, part)
    before = dict((await _tsts_stored(db, entry_id)).payload or {})
    resp = await _tsts_patch_payload(
        client, alice_headers, project_id, entry_id, _tsts_spec(part, extra=extra)
    )
    _tsts_refused(resp, 422)
    assert (await _tsts_stored(db, entry_id)).payload == before


async def test_a_teammate_edits_a_test_with_no_card(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    project_id, team_id = await _project(client, alice_headers)
    bob = await _tsts_teammate(client, alice_headers, bob_headers, team_id)
    await db.execute(
        update(User).where(User.id == uuid.UUID(bob["id"])).values(data_collection_consent=True)
    )
    part = await _tsts_part(db, project_id, "Shoulder")
    entry_id = await _tsts_test(db, project_id, part)
    before = (await _tsts_stored(db, entry_id)).payload or {}
    edited = _tsts_spec(part, notes="Watch the stall current")
    resp = await _tsts_patch_payload(client, bob_headers, project_id, entry_id, edited)
    assert resp.status_code == 200, resp.text
    payload = resp.json()["data"]["payload"]
    assert payload["spec"] == edited
    assert payload["fingerprint"] == before["fingerprint"]  # notes are not in the fingerprint
    assert (await _tsts_stored(db, entry_id)).payload == payload
    (event,) = await db.scalars(
        select(DataEvent).where(
            DataEvent.project_id == uuid.UUID(project_id),
            DataEvent.event_type == "solus.entry_updated",
        )
    )
    assert event.user_id == uuid.UUID(bob["id"])
    assert event.payload == {
        "entry_id": entry_id,
        "section": "tests",
        "subsection": None,
        "kind": "sol",
    }


async def test_a_teammate_cannot_add_a_part_hidden_from_them(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    project_id, team_id = await _project(client, alice_headers)
    alice = await me(client, alice_headers)
    await _tsts_teammate(client, alice_headers, bob_headers, team_id)
    part = await _tsts_part(db, project_id, "Shoulder")
    hidden = await _tsts_part(
        db,
        project_id,
        "Alice's wrist",
        visibility_attrs(in_graph=False, onboarded_by=uuid.UUID(alice["id"])),
    )
    entry_id = await _tsts_test(db, project_id, part)
    edited = _tsts_spec(part)
    edited["part_ids"] = [str(part), str(hidden)]
    resp = await _tsts_patch_payload(client, bob_headers, project_id, entry_id, edited)
    _tsts_refused(resp, 422, UNKNOWN_PART)
    assert "wrist" not in resp.text
    # Its onboarder sees it, so her edit passes the part check; two parts with no robot are two
    # robots, so the next step refuses it.
    resp = await _tsts_patch_payload(client, alice_headers, project_id, entry_id, edited)
    _tsts_refused(resp, 422, "A test's parts belong to one robot.")


# -------------------------------------------------------------------------------- DELETE


async def test_a_teammate_deletes_a_test(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    project_id, team_id = await _project(client, alice_headers)
    await _tsts_teammate(client, alice_headers, bob_headers, team_id)
    entry_id = await _tsts_test(db, project_id, await _tsts_part(db, project_id, "Shoulder"))
    resp = await client.delete(_tsts_url(project_id, entry_id), headers=bob_headers)
    assert resp.status_code == 204, resp.text
    resp = await client.get(f"/api/v1/projects/{project_id}/solus", headers=alice_headers)
    assert resp.json()["data"]["sections"]["tests"] == []


# --------------------------------------------------------------- auth, roles, isolation


async def test_another_teams_test_is_404_on_every_route(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _ = await _project(client, alice_headers)
    part = await _tsts_part(db, project_id, "Shoulder")
    entry_id = await _tsts_test(db, project_id, part)
    carol = bearer(CAROL["sub"], CAROL["email"])
    own_project, _ = await _project(client, carol)
    spec = _tsts_spec(part)
    for target in (own_project, project_id):  # her own project, and Alice's
        _tsts_refused(await _tsts_patch(client, carol, target, entry_id, {"text": "mine"}), 404)
        _tsts_refused(await _tsts_patch_payload(client, carol, target, entry_id, spec), 404)
        _tsts_refused(await client.delete(_tsts_url(target, entry_id), headers=carol), 404)
    text = {"kind": "text", "text": "x"}
    _tsts_refused(await _post(client, carol, project_id, "tests", text), 404)
    entry = await _tsts_stored(db, entry_id)
    assert entry.deleted_at is None and entry.text == "Sweep the shoulder"


async def test_a_viewer_reads_tests_but_cannot_write_them(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    project_id, team_id = await _project(client, alice_headers)
    await _tsts_teammate(client, alice_headers, bob_headers, team_id, role="viewer")
    part = await _tsts_part(db, project_id, "Shoulder")
    entry_id = await _tsts_test(db, project_id, part)
    resp = await client.get(f"/api/v1/projects/{project_id}/solus", headers=bob_headers)
    assert len(resp.json()["data"]["sections"]["tests"]) == 1
    text = {"kind": "text", "text": "x"}
    spec = _tsts_spec(part)
    _tsts_refused(await _post(client, bob_headers, project_id, "tests", text), 403)
    _tsts_refused(await _tsts_patch(client, bob_headers, project_id, entry_id, {"text": "x"}), 403)
    _tsts_refused(await _tsts_patch_payload(client, bob_headers, project_id, entry_id, spec), 403)
    _tsts_refused(await client.delete(_tsts_url(project_id, entry_id), headers=bob_headers), 403)


async def test_every_route_needs_a_signed_in_person(
    client: AsyncClient, alice_headers: dict[str, str], db: AsyncSession
) -> None:
    project_id, _ = await _project(client, alice_headers)
    part = await _tsts_part(db, project_id, "Shoulder")
    entry_id = await _tsts_test(db, project_id, part)
    no_one: dict[str, str] = {}
    text = {"kind": "text", "text": "x"}
    _tsts_refused(await _post(client, no_one, project_id, "tests", text), 401)
    _tsts_refused(await _tsts_patch(client, no_one, project_id, entry_id, {"text": "x"}), 401)
    spec = _tsts_spec(part)
    _tsts_refused(await _tsts_patch_payload(client, no_one, project_id, entry_id, spec), 401)
    _tsts_refused(await client.delete(_tsts_url(project_id, entry_id)), 401)


# ------------------------------------------------------------------ SOL and the prompt


def test_add_solus_entry_keeps_its_text_from_before_the_eighth_section() -> None:
    assert ADD_SOLUS_ENTRY_DESCRIPTOR.description == HEAD_DESCRIPTION
    assert len(ADD_SOLUS_ENTRY_DESCRIPTOR.description) == 413
    assert ADD_SOLUS_ENTRY_DESCRIPTOR.params == HEAD_PARAMS


async def test_add_solus_entry_refuses_the_tests_section(engine: AsyncEngine) -> None:
    tool = build_add_solus_entry_tool(
        async_sessionmaker(engine, expire_on_commit=False), uuid.uuid4(), user_id=None
    )
    with pytest.raises(ToolException) as caught:
        await tool.invoke({"section": "tests", "text": "Sweep the shoulder"})
    assert caught.value.message == TOOL_REFUSAL
    registry = ToolRegistry()
    registry.register(tool)
    result = await registry.invoke(
        ToolCall(call_id="c1", tool="add_solus_entry", args={"section": "tests", "text": "x"})
    )
    assert result.ok is False  # the enum refuses it first


def test_the_system_prompt_lists_the_tests_section() -> None:
    prompt = system_prompt(SolMode.GUIDE)
    head = "The project's .solus is the team's own configuration, in "
    sentence = prompt[prompt.index(head) + len(head) :].split(". When", 1)[0]
    count, labels = sentence.split(" sections: ", 1)
    assert count == "8"
    assert labels.split(", ")[-1] == "Tests"
    assert "History" in labels and "Members" in labels
