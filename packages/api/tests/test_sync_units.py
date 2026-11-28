"""SOLUSDEV-330 P8-27: a source's units, the default policy and the spend rule (spec 1.20).

The default reads `automatic` for a source with no call cost and `tell_me` for a metered one; an
explicit row wins, except an `automatic` row on a metered source set by someone who no longer owns
the source's account connection. `may_spend` decides in 1.20's order. Every read is filtered by
project and team: team B's rows are never read.
"""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace
from typing import Any, Final

import pytest
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    Project,
    Role,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    Team,
    User,
    utcnow,
)
from solus_api.services.connections import revoke_connection
from solus_api.services.node_sync import sync_units
from solus_api.services.node_sync.sync_units import (
    clear_mark,
    marked_units,
    may_spend,
    unit_policy,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TSU_OLDER: Final = (
    "This source uses an older connection. Reconnect it from your account to sync it."
)
_TSU_NOT_YOURS: Final = "This source uses another person's account. Ask them to sync it."


@pytest.fixture
def _tsu_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


class _TsuWorld:
    """Two teams, each with one project; team A has an owner, an admin, two members, a viewer."""

    def __init__(self, team: Team, project: Project, other: Team, elsewhere: Project) -> None:
        self.team, self.project = team, project
        self.other_team, self.other_project = other, elsewhere
        self.users: dict[str, User] = {}

    def ctx(self, who: str, role: Role | None) -> Any:
        membership = None if role is None else SimpleNamespace(role=role)
        return SimpleNamespace(
            project=self.project, team=self.team, membership=membership, user=self.users[who]
        )


async def _tsu_world(db: AsyncSession) -> _TsuWorld:
    team, other = Team(name="A"), Team(name="B")
    db.add_all([team, other])
    await db.flush()
    project, elsewhere = Project(team_id=team.id, name="P"), Project(team_id=other.id, name="Q")
    db.add_all([project, elsewhere])
    world = _TsuWorld(team, project, other, elsewhere)
    for who in ("owner", "admin", "alice", "bob", "viewer"):
        user = User(supabase_user_id=f"sb-{who}", email=f"{who}@x.test", display_name=who.title())
        db.add(user)
        world.users[who] = user
    await db.flush()
    return world


async def _tsu_source(
    db: AsyncSession,
    world: _TsuWorld,
    kind: SourceType,
    *,
    team_b: bool = False,
    connection: AccountConnection | None = None,
    legacy: bool = False,
) -> Source:
    project = world.other_project if team_b else world.project
    secret = None
    if connection is not None:
        secret = connection.secret_ref
    elif legacy:
        secret = f"source/{uuid.uuid4()}/{kind.value}"
    source = Source(
        project_id=project.id, team_id=project.team_id, type=kind, name="src",
        status=SourceStatus.CONNECTED, config={"documents": ["dA", "dB"]}, secret_ref=secret,
        connection_id=None if connection is None else connection.id,
    )  # fmt: skip
    db.add(source)
    await db.flush()
    return source


async def _tsu_connection(
    db: AsyncSession, user: User, status: ConnectionStatus = ConnectionStatus.CONNECTED
) -> AccountConnection:
    connection = AccountConnection(
        user_id=user.id, provider=SourceType.ONSHAPE, status=status, account_external_id=None
    )
    db.add(connection)
    await db.flush()
    connection.secret_ref = f"connection/{connection.id}/onshape"
    await db.flush()
    return connection


def _tsu_row(
    source: Source, unit_key: str, *, policy: str | None = None, by: User | None = None
) -> SourceSyncUnit:
    return SourceSyncUnit(
        project_id=source.project_id, team_id=source.team_id, source_id=source.id,
        unit_key=unit_key, policy=policy, updated_by=None if by is None else by.id,
    )  # fmt: skip


def _tsu_marked(source: Source, unit_key: str, *, policy: str | None = None) -> SourceSyncUnit:
    row = _tsu_row(source, unit_key, policy=policy)
    row.changed_at, row.changed_via, row.changed_token = utcnow(), "webhook", "t1"
    return row


# ------------------------------------------------------------------ the default policy


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (SourceType.GITHUB, "automatic"),
        (SourceType.LOCAL, "automatic"),
        (SourceType.ROS, "automatic"),
        (SourceType.ONSHAPE, "tell_me"),
    ],
)
async def test_the_default_is_automatic_for_free_sources_and_tell_me_for_the_cad_source(
    kind: SourceType, expected: str, _tsu_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with _tsu_maker() as db:
        source = await _tsu_source(db, await _tsu_world(db), kind)

        assert await unit_policy(db, source, "") == (expected, True)
        assert await unit_policy(db, source, "dA") == (expected, True)
        db.add(_tsu_row(source, "dA"))  # a row with no policy reads the default too
        await db.flush()
        assert await unit_policy(db, source, "dA") == (expected, True)


@pytest.mark.parametrize(
    ("kind", "policy"),
    [
        (SourceType.GITHUB, "tell_me"),
        (SourceType.GITHUB, "nothing"),
        (SourceType.ONSHAPE, "nothing"),
        (SourceType.ONSHAPE, "tell_me"),
    ],
)
async def test_an_explicit_row_wins(
    kind: SourceType, policy: str, _tsu_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with _tsu_maker() as db:
        source = await _tsu_source(db, await _tsu_world(db), kind)
        db.add(_tsu_row(source, "dA", policy=policy))
        await db.flush()

        assert await unit_policy(db, source, "dA") == (policy, False)
        metered = kind is SourceType.ONSHAPE
        assert await unit_policy(db, source, "dB") == (sync_units.default_policy(metered), True)


async def test_an_automatic_cad_choice_holds_only_while_its_setter_owns_the_connection(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        alice, bob = world.users["alice"], world.users["bob"]
        source = await _tsu_source(
            db, world, SourceType.ONSHAPE, connection=await _tsu_connection(db, alice)
        )
        db.add(_tsu_row(source, "dA", policy="automatic", by=alice))
        await db.flush()
        assert await unit_policy(db, source, "dA") == ("automatic", False)

        source.connection_id = (await _tsu_connection(db, bob)).id  # re-bound to another person
        await db.flush()

        assert await unit_policy(db, source, "dA") == ("tell_me", True)


async def test_an_automatic_choice_on_a_legacy_grant_reads_tell_me(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE, legacy=True)
        db.add(_tsu_row(source, "dA", policy="automatic", by=world.users["owner"]))
        await db.flush()

        assert await unit_policy(db, source, "dA") == ("tell_me", True)


# ------------------------------------------------------------------ the spend rule (1.20)


@pytest.mark.parametrize("kind", [SourceType.GITHUB, SourceType.ONSHAPE])
async def test_a_viewer_and_a_share_only_reader_never_spend(
    kind: SourceType, _tsu_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["viewer"])
        source = await _tsu_source(db, world, kind, connection=connection)

        for ctx in (world.ctx("viewer", Role.VIEWER), world.ctx("viewer", None)):
            verdict = await may_spend(db, ctx, source)
            assert (verdict.allowed, verdict.reason, verdict.owner_name) == (False, "role", None)


@pytest.mark.parametrize("role", [Role.MEMBER, Role.ADMIN, Role.OWNER])
async def test_a_free_source_is_spent_by_any_member(
    role: Role, _tsu_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.GITHUB, legacy=True)

        verdict = await may_spend(db, world.ctx("bob", role), source)

        assert (verdict.allowed, verdict.reason, verdict.message) == (True, None, None)


async def test_a_metered_source_after_revocation_is_spent_by_nobody(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["alice"])
        source = await _tsu_source(db, world, SourceType.ONSHAPE, connection=connection)
        await revoke_connection(db, InMemorySecretStore(), connection)
        assert (source.connection_id, source.secret_ref) == (None, None)
        assert source.status is SourceStatus.DISCONNECTED

        for ctx in (world.ctx("alice", Role.MEMBER), world.ctx("admin", Role.ADMIN)):
            verdict = await may_spend(db, ctx, source)
            assert (verdict.allowed, verdict.reason, verdict.code) == (
                False,
                "not_connected",
                "not_connected",
            )


async def test_a_metered_source_is_spent_by_its_connection_owner_only(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["alice"])
        source = await _tsu_source(db, world, SourceType.ONSHAPE, connection=connection)

        mine = await may_spend(db, world.ctx("alice", Role.MEMBER), source)
        assert (mine.allowed, mine.owner_name, mine.reason) == (True, None, None)
        for who, role in (("bob", Role.MEMBER), ("admin", Role.ADMIN), ("owner", Role.OWNER)):
            verdict = await may_spend(db, world.ctx(who, role), source)
            assert (verdict.allowed, verdict.reason, verdict.owner_name) == (
                False,
                "not_owner",
                "Alice",
            )
            assert (verdict.code, verdict.message) == ("not_connection_owner", _TSU_NOT_YOURS)


async def test_an_errored_source_stays_its_owners_to_spend(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A failed sync leaves the source ERROR with its credential: the owner may retry
    (the sources router's own `not_connected` gate is PENDING/DISCONNECTED or no secret)."""
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["alice"])
        source = await _tsu_source(db, world, SourceType.ONSHAPE, connection=connection)
        source.status = SourceStatus.ERROR

        assert (await may_spend(db, world.ctx("alice", Role.MEMBER), source)).allowed


async def test_a_connection_that_is_not_connected_is_spent_by_nobody(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["alice"], ConnectionStatus.ERROR)
        source = await _tsu_source(db, world, SourceType.ONSHAPE, connection=connection)

        verdict = await may_spend(db, world.ctx("alice", Role.MEMBER), source)

        assert (verdict.allowed, verdict.reason) == (False, "not_connected")


@pytest.mark.parametrize("role", [Role.MEMBER, Role.ADMIN, Role.OWNER])
async def test_a_legacy_grant_is_spent_by_nobody(
    role: Role, _tsu_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE, legacy=True)
        source.created_by = world.users["owner"].id  # not proof of whose token it is

        verdict = await may_spend(db, world.ctx("owner", role), source)

        assert (verdict.allowed, verdict.reason, verdict.owner_name) == (
            False,
            "older_connection",
            None,
        )
        assert (verdict.code, verdict.message) == ("not_connection_owner", _TSU_OLDER)


async def test_another_teams_source_is_never_spent_and_names_nobody(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        connection = await _tsu_connection(db, world.users["alice"])
        foreign = await _tsu_source(
            db, world, SourceType.ONSHAPE, team_b=True, connection=connection
        )

        verdict = await may_spend(db, world.ctx("alice", Role.OWNER), foreign)

        assert (verdict.allowed, verdict.owner_name) == (False, None)


# ------------------------------------------------------------------ marks: read and clear


async def test_the_marks_read_is_scoped_to_the_project_and_team_and_leaves_out_nothing(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        mine = await _tsu_source(db, world, SourceType.GITHUB)
        theirs = await _tsu_source(db, world, SourceType.GITHUB, team_b=True)
        db.add_all(
            [
                _tsu_marked(mine, ""),
                _tsu_marked(mine, "dA", policy="nothing"),
                _tsu_row(mine, "dB"),  # no mark
                _tsu_marked(theirs, ""),
            ]
        )
        await db.flush()

        marks, more = await marked_units(db, world.project.id, world.team.id)
        assert [(m.source_id, m.unit_key, m.via, m.verified, m.policy) for m in marks] == [
            (mine.id, "", "webhook", True, "automatic")
        ]
        assert more is False
        forged, _ = await marked_units(db, world.project.id, world.other_team.id)
        assert forged == []
        only, _ = await marked_units(db, world.project.id, world.team.id, source_ids=[theirs.id])
        assert only == []


async def test_the_marks_read_is_bounded(
    _tsu_maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync_units, "MARKS_MAX_UNITS", 2)
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE)
        db.add_all([_tsu_marked(source, key) for key in ("", "dA", "dB")])
        await db.flush()

        marks, more = await marked_units(db, world.project.id, world.team.id)

        assert (len(marks), more) == (2, True)
        assert {m.policy for m in marks} == {"tell_me"}


async def test_clear_mark_clears_its_unit_or_every_unit_and_never_another_teams(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE)
        theirs = await _tsu_source(db, world, SourceType.ONSHAPE, team_b=True)
        db.add_all([_tsu_marked(source, k) for k in ("", "dA", "dB")] + [_tsu_marked(theirs, "")])
        await db.commit()

        now = utcnow()
        assert await clear_mark(db, source.id, "dA", before=now) is True
        assert await clear_mark(db, source.id, "dA", before=now) is False  # nothing left there
        assert await _tsu_marks(db) == {(source.id, ""), (source.id, "dB"), (theirs.id, "")}
        assert await clear_mark(db, source.id, None, before=now) is True
        assert await _tsu_marks(db) == {(theirs.id, "")}
        assert await clear_mark(db, uuid.uuid4(), None, before=now) is False  # an unknown source


async def test_clear_mark_clears_only_marks_at_or_before_the_syncs_start(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A18 (b): a notice that landed after the sync started is not the sync's to clear."""
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE)
        rows = [_tsu_marked(source, key) for key in ("dA", "dB")]
        start = utcnow()
        rows[0].changed_at, rows[1].changed_at = start, start + datetime.timedelta(microseconds=1)
        db.add_all(rows)
        await db.commit()

        assert await clear_mark(db, source.id, "dB", before=start) is False  # one tick later
        assert await clear_mark(db, source.id, None, before=start) is True  # exactly at the start
        assert await _tsu_marks(db) == {(source.id, "dB")}
        assert await clear_mark(db, source.id, None, before=None) is False  # no start: no clear
        assert await _tsu_marks(db) == {(source.id, "dB")}


def test_a_whole_source_mark_covers_a_unit_with_no_row_or_a_sync_older_than_it() -> None:
    """A23 (d): the one rule the badge and the Sync section share."""
    mark, tick = utcnow(), datetime.timedelta(microseconds=1)
    source = Source(id=uuid.uuid4(), project_id=uuid.uuid4(), team_id=uuid.uuid4())

    def synced(at: datetime.datetime | None) -> SourceSyncUnit:
        row = _tsu_row(source, "dA")
        row.synced_at = at
        return row

    covers = sync_units.whole_mark_covers
    assert covers(mark, None) and covers(mark, synced(None)) and covers(mark, synced(mark - tick))
    assert not covers(mark, synced(mark)) and not covers(mark, synced(mark + tick))
    assert not covers(None, None)


async def test_a_unit_sync_takes_its_unit_out_from_under_an_older_whole_source_mark(
    _tsu_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A23 (d): a node sync of a unit clears what covers it. Its row (made when it has none)
    records the sync's start, so a whole-source mark made at or before that start no longer
    covers it; one made after the start still does (A18 b), and the others stay covered."""
    async with _tsu_maker() as db:
        world = await _tsu_world(db)
        source = await _tsu_source(db, world, SourceType.ONSHAPE)
        whole = _tsu_marked(source, "")
        db.add(whole)
        await db.commit()
        mark = whole.changed_at
        assert mark is not None

        late = await clear_mark(db, source.id, "dB", before=mark - datetime.timedelta(seconds=1))
        assert await clear_mark(db, source.id, "dA", before=mark) is True
        assert await clear_mark(db, source.id, "dA", before=mark) is False  # already out
        rows = {row.unit_key: row for row in await sync_units.unit_rows(db, source)}

    assert late is False
    assert set(rows) == {"", "dA"}
    assert (rows["dA"].synced_at, rows["dA"].changed_at, rows["dA"].policy) == (mark, None, None)
    assert rows[""].changed_at == mark  # the whole-source mark stays for every other unit


async def _tsu_marks(db: AsyncSession) -> set[tuple[uuid.UUID, str]]:
    rows = await db.execute(
        select(SourceSyncUnit.source_id, SourceSyncUnit.unit_key).where(
            SourceSyncUnit.changed_at.is_not(None)
        )
    )
    return {(source_id, key) for source_id, key in rows.all()}
