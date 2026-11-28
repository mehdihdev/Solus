"""SOLUSDEV-330 P6-15: who may upload a recording and read its job (P6 spec 1.5, decision 17):
authentication, a verified account, the member role, the uploader alone for the job, the robot
the uploader may see, and one 404 for hidden, unknown and another team's alike."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from conftest import add_member, bearer, create_project, create_team, me
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.core.config import Settings
from solus_api.livebench.recordings import import_types as it
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _onboard, _Team, _team
from test_intake_route import _tir_hold, _tir_post, _tir_read

_TIRA_BODY = it.MCAP_MAGIC + bytes(it.IMPORT_MIN_BYTES)
_TIRA_CAROL = {"sub": "00000000-0000-0000-0000-00000000ca01", "email": "carol@example.com"}
_TIRA_DAVE = {"sub": "00000000-0000-0000-0000-00000000da01", "email": "dave@example.com"}


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"bench_recording_import_spool_dir": tmp_path / "imports"})


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


@pytest.fixture(autouse=True)
async def _tira_held(app: FastAPI) -> AsyncIterator[None]:
    held = _tir_hold(app)
    yield
    await held.aclose()


@pytest.fixture
def carol_headers() -> dict[str, str]:
    headers: dict[str, str] = bearer(_TIRA_CAROL["sub"], _TIRA_CAROL["email"])
    return headers


@pytest.fixture
async def other_team(client: AsyncClient) -> tuple[_Team, dict[str, str]]:
    """Dave's own team and project (team B), Dave alone on it."""
    headers = bearer(_TIRA_DAVE["sub"], _TIRA_DAVE["email"])
    dave = await me(client, headers)
    made = await create_team(client, headers, name="Other team")
    project = await create_project(client, headers, made["id"], name="Other rover")
    return _Team(project["id"], made["id"], dave, dave), headers


def _tira_404(answer: Response) -> tuple[int, str]:
    return answer.status_code, str(answer.json()["error"]["code"])


async def _tira_job(client: AsyncClient, team: _Team, headers: dict[str, str]) -> str:
    answer = await _tir_post(client, team, headers, _TIRA_BODY)
    assert answer.status_code == 202, answer.text
    import_id: str = answer.json()["data"]["import_id"]
    return import_id


async def test_an_unauthenticated_upload_and_read_are_401(client: AsyncClient, team: _Team) -> None:
    upload = await _tir_post(client, team, {}, _TIRA_BODY)
    read = await _tir_read(client, team, {}, str(uuid.uuid4()))
    assert upload.status_code == read.status_code == 401


async def test_an_unverified_account_is_403(
    client: AsyncClient, team: _Team, unverified_headers: dict[str, str]
) -> None:
    upload = await _tir_post(client, team, unverified_headers, _TIRA_BODY)
    read = await _tir_read(client, team, unverified_headers, str(uuid.uuid4()))
    assert upload.status_code == read.status_code == 403
    assert upload.json()["error"]["code"] == "email_not_verified"


async def test_a_viewer_is_403(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    carol_headers: dict[str, str],
) -> None:  # fmt: skip
    await me(client, carol_headers)
    await add_member(client, alice_headers, carol_headers, _TIRA_CAROL, team.team, role="viewer")
    upload = await _tir_post(client, team, carol_headers, _TIRA_BODY)
    assert (upload.status_code, upload.json()["error"]["code"]) == (403, "forbidden")
    read = await _tir_read(client, team, carol_headers, str(uuid.uuid4()))
    assert read.status_code == 403


async def test_team_b_on_team_a_s_project_is_404(
    client: AsyncClient, team: _Team, other_team: tuple[_Team, dict[str, str]]
) -> None:
    _, dave_headers = other_team
    upload = await _tir_post(client, team, dave_headers, _TIRA_BODY)
    read = await _tir_read(client, team, dave_headers, str(uuid.uuid4()))
    assert _tira_404(upload) == _tira_404(read) == (404, "not_found")


async def test_the_job_is_read_by_its_uploader_alone_and_404_alike_for_anyone_else(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str], bob_headers: dict[str, str],
    other_team: tuple[_Team, dict[str, str]],
) -> None:  # fmt: skip
    _, dave_headers = other_team
    import_id = await _tira_job(client, team, alice_headers)
    own = await _tir_read(client, team, alice_headers, import_id)
    assert own.status_code == 200 and own.json()["data"]["import_id"] == import_id
    teammate = await _tir_read(client, team, bob_headers, import_id)
    other = await _tir_read(client, team, dave_headers, import_id)
    unknown = await _tir_read(client, team, alice_headers, str(uuid.uuid4()))
    assert _tira_404(teammate) == _tira_404(other) == _tira_404(unknown) == (404, "not_found")
    assert teammate.json() == unknown.json()


async def test_a_robot_the_uploader_cannot_see_is_404_alike(
    client: AsyncClient, db: AsyncSession, team: _Team, alice_headers: dict[str, str],
    bob_headers: dict[str, str], other_team: tuple[_Team, dict[str, str]],
) -> None:  # fmt: skip
    hidden = (await _onboard(db, team)).robot.id  # Alice's, out of the graph: hidden from Bob
    elsewhere = (await _onboard(db, other_team[0])).robot.id
    answers = [
        await _tir_post(client, team, bob_headers, _TIRA_BODY, robot_id=robot)
        for robot in (hidden, uuid.uuid4(), elsewhere)
    ]
    assert [_tira_404(answer) for answer in answers] == [(404, "not_found")] * 3
    assert answers[0].json() == answers[1].json() == answers[2].json()
    own = await _tir_post(client, team, alice_headers, _TIRA_BODY, robot_id=hidden)
    assert own.status_code == 202, own.text
