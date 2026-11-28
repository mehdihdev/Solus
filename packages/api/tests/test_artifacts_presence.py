"""SOLUSDEV-326 P5 F2 (docs/api/hardware.md §1a): a presence plan's two `.solus` documents are
as visible as the plan, on every artifact read path — by id, by content, by `.solus` listing and
by the server-side byte fetch SOL's tools use."""

import uuid
from typing import Any

import pytest
from conftest import add_member, bearer, me
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.hardware.presence import PreparePresence, PresenceRefusalError
from solus_api.models import Artifact, GraphEntity, Project, SolusEntry
from solus_api.services.artifacts import fetch_artifact_bytes
from solus_api.storage.artifact_store import ArtifactNotFoundError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_firmware_presence import fixture_service
from test_firmware_presence_prepare import _engine_registry, _heartbeat

TTL = 3600


@pytest.mark.parametrize(
    ("upload", "status"), [(None, "flashed"), (PresenceRefusalError("busy"), "prepared")]
)
async def test_a_remove_from_graph_during_a_flash_survives_the_status_write(
    client: Any,
    alice_headers: Any,
    bob_headers: Any,
    db: Any,
    engine: AsyncEngine,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    upload: Exception | None,
    status: str,
) -> None:
    """`execute` commits `unknown` and re-locks before it uploads. A Remove from graph landing in
    that gap stamps the plan; the status write keeps the stamp, on success and on a refusal, so
    the plan and its documents stay the 404 of an unknown id for a teammate. The write changes
    the status key alone: any other attribute written in the gap survives it too (P5 F3)."""
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    entity = await db.get(GraphEntity, robot)
    entity.attrs = entity.attrs | visibility_attrs(in_graph=True, onboarded_by=service.user_id)
    team_id = (await db.get(Project, service.project_id)).team_id
    await db.commit()
    await add_member(client, alice_headers, bob_headers, await me(client, bob_headers), team_id)
    body = PreparePresence(profile_id="uno_avr", kind="heartbeat", channel="uno.alive")
    plan_id = uuid.UUID((await service.prepare(robot, brain, body))["plan_id"])
    await db.commit()
    base = f"/api/v1/projects/{service.project_id}"
    service.provider.upload.side_effect = upload
    commit, commits = db.commit, []

    async def racing_commit() -> None:
        await commit()
        commits.append(1)
        if len(commits) == 1:  # the durable `unknown` checkpoint: the project lock is free
            removed = await client.put(
                f"{base}/hardware/entities/{robot}/graph",
                headers=alice_headers,
                json={"in_graph": False},
            )
            assert removed.status_code == 200, removed.text
            async with async_sessionmaker(engine)() as other:
                row = await other.get(GraphEntity, plan_id, with_for_update=True)
                assert row is not None
                row.attrs = {**row.attrs, "noted": "in the gap"}
                await other.commit()

    monkeypatch.setattr(db, "commit", racing_commit)
    if upload is None:
        assert (await service.execute(plan_id))["status"] == status
    else:
        with pytest.raises(APIError, match="refused before writing"):
            await service.execute(plan_id)
    assert len(commits) == 2
    await db.rollback()
    plan = await db.scalar(
        select(GraphEntity)
        .where(GraphEntity.id == plan_id)
        .execution_options(populate_existing=True)
    )
    assert (plan.attrs["status"], plan.attrs.get("in_graph")) == (status, False)
    assert plan.attrs["noted"] == "in the gap"
    paths = [f"entities/{plan_id}"] + [
        f"artifacts/{plan.attrs[key]}{tail}"
        for key in ("source_artifact_id", "binary_artifact_id")
        for tail in ("", "/content")
    ]
    seen = [(await client.get(f"{base}/{path}", headers=bob_headers)).status_code for path in paths]
    assert seen == [404] * 5


async def _copies(
    client: Any, base: str, headers: dict[str, str], copies: list[str], *, delete: bool = True
) -> tuple[int, list[int]]:
    """How many of the filed `copies` `.solus` shows these headers, and what deleting each
    answers them."""
    solus = await client.get(f"{base}/solus", headers=headers)
    assert solus.status_code == 200, solus.text
    sections = solus.json()["data"]["sections"].values()
    shown = {entry["id"] for section in sections for entry in section}
    codes = [
        (await client.delete(f"{base}/solus/entries/{copy}", headers=headers)).status_code
        for copy in copies
        if delete
    ]
    return len(shown & set(copies)), codes


async def test_a_presence_plans_documents_are_read_by_whoever_sees_the_plan(
    app: Any,
    client: Any,
    alice_headers: Any,
    bob_headers: Any,
    db: Any,
    engine: AsyncEngine,
    tmp_path: Any,
) -> None:
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    service.store = app.state.artifact_store  # the store the content route reads
    entity = await db.get(GraphEntity, robot)
    entity.attrs = entity.attrs | visibility_attrs(in_graph=False, onboarded_by=service.user_id)
    team_id = (await db.get(Project, service.project_id)).team_id
    await db.commit()
    bob = uuid.UUID((await me(client, bob_headers))["id"])
    await add_member(client, alice_headers, bob_headers, await me(client, bob_headers), team_id)
    carol_headers = bearer("carol-sub", "carol@example.com")  # a member of another team only
    await me(client, carol_headers)
    with bind_scope(GraphReadScope(service.project_id, viewer_id=service.user_id)):
        prepared = await _engine_registry(service, engine).invoke(_heartbeat(robot, brain))
    assert prepared.ok and prepared.value is not None, prepared.error
    await db.rollback()
    plan = await db.get(GraphEntity, uuid.UUID(prepared.value["plan_id"]))
    documents = [plan.attrs["source_artifact_id"], plan.attrs["binary_artifact_id"]]
    base = f"/api/v1/projects/{service.project_id}"
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def fetched(viewer: uuid.UUID) -> list[int]:
        """The server-side byte fetch (SOL's `read_document`), in `viewer`'s scope."""
        codes = []
        for document in documents:
            async with sessions() as session:
                with bind_scope(GraphReadScope(service.project_id, viewer_id=viewer)):
                    try:
                        await fetch_artifact_bytes(
                            session,
                            app.state.artifact_store,
                            project_id=service.project_id,
                            artifact_id=uuid.UUID(document),
                            requester_id=viewer,
                            ttl_seconds=TTL,
                            max_bytes=100_000,
                        )
                        codes.append(200)
                    except APIError as error:
                        codes.append(error.status_code)
        return codes

    async def reads(headers: dict[str, str]) -> list[int]:
        """Each document's metadata and content GET."""
        return [
            (await client.get(f"{base}/artifacts/{document}{tail}", headers=headers)).status_code
            for document in documents
            for tail in ("", "/content")
        ]

    async def listed(headers: dict[str, str]) -> int:
        """How many of the two documents `.solus` and the entity list show."""
        solus = await client.get(f"{base}/solus", headers=headers)
        nodes = await client.get(f"{base}/entities", headers=headers, params={"type": "document"})
        assert solus.status_code == nodes.status_code == 200, (solus.text, nodes.text)
        filed = {
            entry["artifact_id"]
            for section in solus.json()["data"]["sections"].values()
            for entry in section
        }
        named = {row["properties"].get("artifact_id") for row in nodes.json()["data"]}
        return len(filed & set(documents)) + len(named & set(documents))

    async def put(in_graph: bool) -> None:
        response = await client.put(
            f"{base}/hardware/entities/{robot}/graph",
            headers=alice_headers,
            json={"in_graph": in_graph},
        )
        assert response.status_code == 200, response.text

    async def bob_reads() -> tuple[list[int], list[int], int]:
        return await reads(bob_headers), await fetched(bob), await listed(bob_headers)

    async def onboarder_and_outsider() -> None:
        assert await reads(alice_headers) == [200] * 4
        assert await fetched(service.user_id) == [200] * 2
        assert await listed(alice_headers) == 4
        assert await reads(carol_headers) == [404] * 4

    async def filed(headers: dict[str, str]) -> tuple[list[int], int | None]:
        """Filing each document by id (`POST /solus/{section}/entries`), and the entries that
        name the two documents afterwards (prepare's own two to begin with)."""
        body = {"kind": "artifact", "name": "mine", "subsection": "guides"}
        codes = [
            (
                await client.post(
                    f"{base}/solus/documentation/entries",
                    headers=headers,
                    json=body | {"artifact_id": document},
                )
            ).status_code
            for document in documents
        ]
        async with sessions() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(SolusEntry)
                .where(SolusEntry.artifact_id.in_([uuid.UUID(document) for document in documents]))
            )
        return codes, count

    hidden = ([404] * 4, [404] * 2, 0)
    assert await bob_reads() == hidden
    assert await filed(bob_headers) == ([404] * 2, 2)  # no oracle by filing, nothing written
    await onboarder_and_outsider()
    await put(True)
    assert await bob_reads() == ([200] * 4, [200] * 2, 4)
    await onboarder_and_outsider()
    await put(False)
    assert await bob_reads() == hidden
    assert await filed(bob_headers) == ([404] * 2, 2)
    await onboarder_and_outsider()
    assert await filed(alice_headers) == ([201] * 2, 4)  # the onboarder files her own
    async with sessions() as session:
        named = await session.scalars(select(SolusEntry.id).where(SolusEntry.text == "mine"))
        copies = [str(entry) for entry in named]
    assert len(copies) == 2
    # A filed copy is as visible as the plan: a teammate neither lists nor deletes it.
    assert await bob_reads() == hidden
    assert await _copies(client, base, bob_headers, copies) == (0, [404] * 2)
    assert await _copies(client, base, alice_headers, copies, delete=False) == (2, [])
    await onboarder_and_outsider()
    await put(True)
    # The copies move with the robot.
    assert await _copies(client, base, bob_headers, copies, delete=False) == (2, [])
    assert await filed(bob_headers) == ([201] * 2, 6)  # and a teammate once it is in the graph
    await put(False)
    assert await bob_reads() == hidden  # a teammate's copy goes out with the robot too
    assert await _copies(client, base, bob_headers, copies) == (0, [404] * 2)


async def test_deleting_a_plans_documents_keeps_what_the_plan_reads(
    app: Any, client: Any, alice_headers: Any, db: Any, tmp_path: Any
) -> None:
    """P5b review round 1 (#4, ruling R3.1): a presence plan's source and binary have an owner.
    Deleting the two `.solus` documents prepare filed them as removes the entries and their
    nodes only: the artifacts' rows and bytes stay, and the plan still reads and flashes them.
    A plain upload's entry still deletes its artifact."""
    service, robot, brain = await fixture_service(client, alice_headers, db, tmp_path)
    service.store = app.state.artifact_store  # the store the delete route removes bytes from
    body = PreparePresence(profile_id="uno_avr", kind="heartbeat", channel="uno.alive")
    plan = uuid.UUID((await service.prepare(robot, brain, body))["plan_id"])
    await db.commit()
    base = f"/api/v1/projects/{service.project_id}"
    attrs = (await db.get(GraphEntity, plan)).attrs
    owned = [uuid.UUID(attrs[key]) for key in ("source_artifact_id", "binary_artifact_id")]
    found = await db.execute(
        select(SolusEntry.id, SolusEntry.entity_id).where(SolusEntry.artifact_id.in_(owned))
    )
    entries = [tuple(row) for row in found]
    assert len(entries) == 2
    upload = await client.post(
        f"{base}/artifacts",
        headers=alice_headers,
        data={"media_type": "text/plain"},
        files={"file": ("notes.txt", b"plain notes", "text/plain")},
    )
    assert upload.status_code == 201, upload.text
    plain = upload.json()["data"]["artifact_id"]
    filed = await client.post(
        f"{base}/solus/documentation/entries",
        headers=alice_headers,
        json={"kind": "artifact", "artifact_id": plain, "name": "notes"},
    )
    assert filed.status_code == 201, filed.text

    codes = [
        (await client.delete(f"{base}/solus/entries/{entry_id}", headers=alice_headers)).status_code
        for entry_id in [*(entry_id for entry_id, _ in entries), filed.json()["data"]["id"]]
    ]

    assert codes == [204] * 3
    db.expire_all()
    for artifact_id in owned:
        held = await db.get(Artifact, artifact_id)
        assert held is not None and (held.deleted_at, held.retained) == (None, True)
    for _, node_id in entries:
        document = await db.get(GraphEntity, node_id)
        assert document is not None and document.deleted_at is not None
    assert (await service.preview(plan))[-1]["after"] == "// status only"
    assert (await service.execute(plan))["status"] == "flashed"
    gone = await db.get(Artifact, uuid.UUID(plain))
    assert gone is not None and gone.deleted_at is not None
    with pytest.raises(ArtifactNotFoundError):
        await app.state.artifact_store.get(plain)
