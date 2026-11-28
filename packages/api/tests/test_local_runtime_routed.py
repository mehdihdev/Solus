"""SOLUSDEV-330 P10-14: onboarding's opener as Live Bench routes a robot computer (P10 spec 1.14).

`hardware/local_runtime.py` gains `computers` on `plan_session`, `routed` on `prepare_session`,
lets a runner's own `APIError` through `open_local_hardware`, and merges a robot link's tables in
`BrainsConnection`. Every new parameter defaults to what the file did before, so the Hardware
page's two callers (`connections.py`'s connect and `detection_service.py`'s accepted suggestion),
which pass neither, answer exactly as they did: an SSH-only robot is `NO_BRAIN` (422) and an SSH
brain beside a laptop board reads `This brain has no driver yet.`
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from solus_api.connectors.live import LiveStatus
from solus_api.core.errors import APIError
from solus_api.hardware import connections, detection_service
from solus_api.hardware import local_runtime as lr
from solus_api.livebench.bench_session_index import holders, streams_of
from solus_api.livebench.session_stream_types import MAX_SESSION_STREAM_ROWS, SessionStreamOut
from solus_api.livebench.sessions import DeviceNotFoundError
from test_bench_router import TapConn
from test_link_planning import (
    LAPTOP,
    TlpHosts,
    TlpLocal,
    TlpStreams,
    tlp_behind,
    tlp_robot,
)
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None, reason="ssh-keygen missing"
)

NO_DRIVER = "This brain has no driver yet."
REMOTE_SSH = "This robot computer streams only on the local API of the member who connected it."


@pytest.fixture
def trr_local() -> TlpLocal:
    return TlpLocal(TlpHosts(), TlpStreams())


async def _trr_plan(w: World, local: Any, robot: uuid.UUID, **kw: Any) -> lr.SessionPlan:
    from solus_api.models import GraphEntity

    subject = await w.db.get(GraphEntity, robot)
    assert subject is not None
    return await lr.plan_session(local, w.db, w.project.id, subject, **kw)


# ------------------------------------------------------------- the Hardware page's callers


def test_the_hardware_pages_two_callers_pass_no_new_parameter() -> None:
    """Both callers keep their calls as they were, so every new parameter is at its default."""
    texts = {
        connections: (
            "plan_session(self.local, session, attempt.project, robot)",
            "prepare_session(self.local, plan, attempt.account)",
        ),
        detection_service: (
            "plan_session(local, session, project_id, robot)",
            "prepare_session(local, plan, account_id)",
        ),
    }
    for module, calls in texts.items():
        source = Path(str(module.__file__)).read_text()
        found = re.findall(r"(?:plan|prepare)_session\([^)]*\)", source)
        assert found == list(calls), module.__name__


async def test_an_ssh_only_robot_is_no_brain_unless_live_bench_asks_for_computers(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    rover = await tlp_robot(hc_room, hc_keys["a"], TlpHosts())

    with pytest.raises(APIError) as refused:
        await _trr_plan(hc_room, trr_local, rover.robot)

    assert (refused.value.status_code, refused.value.message) == (422, lr.NO_BRAIN)
    plan = await _trr_plan(hc_room, trr_local, rover.robot, computers=True)
    assert [b.identity.device_ref for b in plan.config.per_brain() if b.identity] == [rover.ref]


async def test_an_ssh_brain_beside_a_laptop_board_still_reads_no_driver_without_routed(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    rover = await tlp_robot(hc_room, hc_keys["a"], TlpHosts(), LAPTOP)
    plan = await _trr_plan(hc_room, trr_local, rover.robot)

    opener = await lr.prepare_session(trr_local, plan, hc_room.owner.id)

    assert opener.unreachable == {0: (rover.ref, NO_DRIVER)}
    assert [(index, ref) for index, ref, _ in opener.documents] == [(1, "usb:AAA")]
    assert opener.label == "Robot Rover (usb:AAA)"
    assert opener.device == {
        "device_ref": "usb:AAA", "driver_id": "left-driver", "serial_number": "AAA",
        "device_path": None, "baud": None,
    }  # fmt: skip


async def test_routed_prepares_the_computer_and_its_brains_or_reads_its_sentence(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    rover = await tlp_robot(
        hc_room, hc_keys["a"], TlpHosts(), LAPTOP, tlp_behind("usb_serial", "RELAY1")
    )
    plan = await _trr_plan(hc_room, trr_local, rover.robot, computers=True)
    account = hc_room.owner.id

    opened = await lr.prepare_session(trr_local, plan, account, routed={rover.ref: None})
    told = await lr.prepare_session(trr_local, plan, account, routed={rover.ref: "Not today."})
    absent = await lr.prepare_session(trr_local, plan, account, routed={})

    assert [ref for _, ref, _ in opened.documents] == [rover.ref, "usb:AAA", "usb:RELAY1"]
    assert opened.unreachable == {}
    assert opened.device == {  # a robot computer first: it has no driver of its own
        "device_ref": rover.ref, "driver_id": None, "serial_number": None,
        "device_path": None, "baud": None,
    }  # fmt: skip
    assert told.unreachable == {0: (rover.ref, "Not today."), 2: ("usb:RELAY1", "Not today.")}
    assert absent.unreachable == {0: (rover.ref, REMOTE_SSH), 2: ("usb:RELAY1", REMOTE_SSH)}
    assert [ref for _, ref, _ in absent.documents] == ["usb:AAA"]


async def test_a_partial_prepare_with_routed_keeps_only_the_brains_asked_for(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    rover = await tlp_robot(hc_room, hc_keys["a"], TlpHosts(), LAPTOP)
    plan = await _trr_plan(hc_room, trr_local, rover.robot, computers=True)

    opener = await lr.prepare_session(
        trr_local, plan, hc_room.owner.id, only_refs=frozenset({rover.ref}),
        routed={rover.ref: None},
    )  # fmt: skip

    assert [ref for _, ref, _ in opener.documents] == [rover.ref] and opener.unreachable == {}


# --------------------------------------------------------------------- open_local_hardware


class _TrrRunner:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def open_robot(self, document: dict[str, Any], **_kw: Any) -> Any:
        raise self.error


async def _trr_opened(error: Exception) -> APIError:
    with pytest.raises(APIError) as raised:
        await lr.open_local_hardware(_TrrRunner(error), {}, uuid.uuid4(), uuid.uuid4())
    return raised.value


async def test_a_runners_own_api_error_reaches_the_caller_as_is() -> None:
    missing = APIError(409, "streamer_missing", "Not set up.")
    limited = APIError(429, "rate_limited", "Wait.", headers={"Retry-After": "12"})

    assert await _trr_opened(missing) is missing
    passed = await _trr_opened(limited)
    assert passed is limited and passed.headers == {"Retry-After": "12"}


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (DeviceNotFoundError("gone"), 404, "device_not_found"),
        (ValueError("bad"), 422, "validation_error"),
        (RuntimeError("boom"), 503, "source_unavailable"),
        (OSError("boom"), 503, "source_unavailable"),
    ],
)
async def test_every_other_failure_still_maps_as_before(
    error: Exception, status: int, code: str
) -> None:
    mapped = await _trr_opened(error)
    assert (mapped.status_code, mapped.code) == (status, code)


# ------------------------------------------------------------------------ BrainsConnection


def _trr_conn(facts: dict[str, Any] | None, **attrs: Any) -> TapConn:
    conn = TapConn()
    conn.device_facts = facts
    for name, value in attrs.items():
        setattr(conn, name, value)
    return conn


def test_the_brains_connection_merges_a_links_tables_and_its_allow_list() -> None:
    first = list(range(3000))
    second = list(range(2000, 5000))
    link = _trr_conn(
        {"offsets": {"ssh:A": 5}, "folds": {"/a/x": "/a"}, "alias_source": {"/a/x": "ros2"},
         "link": {"ssh:A": "row"}, "allowed": first, "stamps": {"ssh:A": "device"}},
        robot_link=True, streams="table",
    )  # fmt: skip
    other = _trr_conn({"allowed": second, "channel_roles": {"usb:B": {"x": "primary"}}})
    junk = _trr_conn({"allowed": "everything", "offsets": ["not", "a", "table"]})

    merged = lr.BrainsConnection([link, other, junk])
    facts = merged.device_facts

    assert facts["offsets"] == {"ssh:A": 5} and facts["folds"] == {"/a/x": "/a"}
    assert facts["alias_source"] == {"/a/x": "ros2"} and facts["link"] == {"ssh:A": "row"}
    assert facts["stamps"] == {"ssh:A": "device"}
    assert facts["channel_roles"] == {"usb:B": {"x": "primary"}}
    assert facts["allowed"] == list(range(4096))  # deduplicated, cut at 4,096 (fails closed)
    assert merged.streams == "table" and merged.links() == (link,)


def test_with_no_link_the_brains_connection_has_no_allow_list_and_no_streams() -> None:
    merged = lr.BrainsConnection([_trr_conn({"stamps": {}}), _trr_conn(None)])
    assert "allowed" not in merged.device_facts
    assert merged.streams is None and merged.links() == ()


# ------------------------------------------- two robot computers; a link down beside a board


class _TrrRows:
    def __init__(self, *rows: SessionStreamOut) -> None:
        self._rows = list(rows)

    def rows(self) -> list[SessionStreamOut]:
        return list(self._rows)


def _trr_row() -> SessionStreamOut:
    return SessionStreamOut.model_construct(stream_id=uuid.uuid4())


def test_with_two_computers_the_session_lists_every_links_rows() -> None:
    jetson, pi = _trr_row(), _trr_row()
    both = lr.BrainsConnection([_trr_conn({}, streams=_TrrRows(jetson)),
                                _trr_conn({}, streams=_TrrRows(pi))])  # fmt: skip
    second_only = lr.BrainsConnection([_trr_conn({}, streams=_TrrRows()),
                                       _trr_conn({}, streams=_TrrRows(pi))])  # fmt: skip

    assert streams_of(both) == [jetson, pi]
    assert streams_of(second_only) == [pi]


def test_rows_over_the_sessions_bound_read_none_never_unbounded() -> None:
    half = MAX_SESSION_STREAM_ROWS // 2 + 1
    many = lr.BrainsConnection([_trr_conn({}, streams=_TrrRows(*[_trr_row()] * half)),
                                _trr_conn({}, streams=_TrrRows(*[_trr_row()] * half))])  # fmt: skip
    assert streams_of(many) == []


SSH_A = "ssh:" + "A" * 43


def _trr_session(conn: Any, owner: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), owner_user_id=owner, conn=conn, ended_at=None,
                           device={}, device_refs=frozenset({SSH_A, "usb:AAA"}))  # fmt: skip


def _trr_link_beside_a_board(link_status: LiveStatus) -> lr.BrainsConnection:
    link = _trr_conn({"link": {SSH_A: "row"}}, robot_link=True, _status=link_status)
    return lr.BrainsConnection([link, _trr_conn({}, _status=LiveStatus.STREAMING)])


def test_a_dead_link_beside_a_live_board_is_down_and_no_longer_held() -> None:
    owner = uuid.uuid4()
    merged = _trr_link_beside_a_board(LiveStatus.DISCONNECTED)
    session = _trr_session(merged, owner)

    assert merged.status() is LiveStatus.STREAMING and merged.down_refs() == frozenset({SSH_A})
    assert holders([session], owner, [SSH_A, "usb:AAA"]) == [(session.id, frozenset({"usb:AAA"}))]


CAN_REF, RELAY_REF = "can:vcan0", "usb:RELAY1"


class _TrrOpens:
    """A runner that opens each prepared document as the connection its device ref names."""

    def __init__(self, conns: dict[str, TapConn]) -> None:
        self.conns = conns

    async def open_robot(self, document: dict[str, Any], **_kw: Any) -> TapConn:
        return self.conns[document["__ref"]]


async def _trr_opened_beside(
    w: World,
    key: HcKey,
    local: TlpLocal,
    link_status: LiveStatus,
    relay_status: LiveStatus = LiveStatus.CONNECTED,
) -> tuple[lr.BrainsConnection, str]:
    """A laptop board, and a CAN bus and a relayed board behind the robot computer, opened as
    one session; the link's own status is `link_status` while the brains behind it stay open
    (a CAN reader on a closed feed reads nothing but never ends)."""
    can = tlp_behind("usb_can", "vcan0", "can-driver")
    rover = await tlp_robot(w, key, TlpHosts(), LAPTOP, can, tlp_behind("usb_serial", "RELAY1"))
    plan = await _trr_plan(w, local, rover.robot, computers=True)
    opener = await lr.prepare_session(local, plan, w.owner.id, routed={rover.ref: None})
    link = _trr_conn({"link": {rover.ref: "row"}}, robot_link=True, _status=link_status)
    conns = {rover.ref: link, "usb:AAA": _trr_conn({}, _status=LiveStatus.STREAMING),
             CAN_REF: _trr_conn({}, _status=LiveStatus.CONNECTED),
             RELAY_REF: _trr_conn({}, _status=relay_status)}  # fmt: skip
    opener.local = _TrrOpens(conns)
    opener.documents = [(i, ref, {**doc, "__ref": ref}) for i, ref, doc in opener.documents]
    merged = await opener.open()
    assert isinstance(merged, lr.BrainsConnection)
    return merged, rover.ref


async def test_a_dead_link_frees_every_device_behind_its_computer_too(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    """K34 b, W4: its CAN bus (fed by the link) goes with the computer; the relayed board is
    read over onboarding's own relayed connection, which still holds the port, so it stays held
    beside the laptop board."""
    owner = hc_room.owner.id
    merged, ssh = await _trr_opened_beside(
        hc_room, hc_keys["a"], trr_local, LiveStatus.DISCONNECTED
    )
    refs = [ssh, "usb:AAA", CAN_REF, RELAY_REF]
    session = SimpleNamespace(id=uuid.uuid4(), owner_user_id=owner, conn=merged, ended_at=None,
                              device={}, device_refs=frozenset(refs))  # fmt: skip

    assert merged.down_refs() == frozenset({ssh, CAN_REF})
    assert holders([session], owner, refs) == [(session.id, frozenset({"usb:AAA", RELAY_REF}))]


@pytest.mark.parametrize("link_status", [LiveStatus.DISCONNECTED, LiveStatus.STREAMING])
async def test_a_relayed_board_is_freed_once_its_own_relayed_connection_has_ended(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal, link_status: LiveStatus
) -> None:
    owner = hc_room.owner.id
    merged, ssh = await _trr_opened_beside(
        hc_room, hc_keys["a"], trr_local, link_status, LiveStatus.DISCONNECTED
    )
    refs = [ssh, "usb:AAA", CAN_REF, RELAY_REF]
    session = SimpleNamespace(id=uuid.uuid4(), owner_user_id=owner, conn=merged, ended_at=None,
                              device={}, device_refs=frozenset(refs))  # fmt: skip
    link_down = link_status is LiveStatus.DISCONNECTED
    down = {ssh, CAN_REF, RELAY_REF} if link_down else {RELAY_REF}

    assert merged.down_refs() == frozenset(down)
    assert holders([session], owner, refs) == [(session.id, frozenset(refs) - down)]


async def test_a_live_link_keeps_every_device_behind_it_held(
    hc_room: World, hc_keys: dict[str, HcKey], trr_local: TlpLocal
) -> None:
    merged, _ = await _trr_opened_beside(hc_room, hc_keys["a"], trr_local, LiveStatus.STREAMING)
    assert merged.down_refs() == frozenset()


def test_a_dead_link_frees_only_what_is_behind_its_own_computer() -> None:
    ssh_b = "ssh:" + "B" * 43
    down = _trr_conn({"link": {SSH_A: "row"}}, robot_link=True, _status=LiveStatus.DISCONNECTED)
    live = _trr_conn({"link": {ssh_b: "row"}}, robot_link=True, _status=LiveStatus.STREAMING)
    merged = lr.BrainsConnection(
        [down, live, _trr_conn({}), _trr_conn({})], behind={CAN_REF: SSH_A, RELAY_REF: ssh_b}
    )
    assert merged.down_refs() == frozenset({SSH_A, CAN_REF})


def test_a_live_link_beside_a_board_is_still_held() -> None:
    owner = uuid.uuid4()
    merged = _trr_link_beside_a_board(LiveStatus.STREAMING)
    session = _trr_session(merged, owner)

    assert merged.down_refs() == frozenset()
    assert holders([session], owner, [SSH_A, "usb:AAA"]) == [
        (session.id, frozenset({SSH_A, "usb:AAA"}))
    ]


def test_the_merged_link_tables_are_merged_once_while_each_brains_tables_stand() -> None:
    """W4: a packet reads the merged folds, alias sources and landing set; while every brain's
    own tables are the same objects of the same sizes the merge is the one made before."""
    ssh_b = "ssh:" + "B" * 43
    a = _trr_conn({"folds": {"/a": SSH_A}, "alias_source": {"/a": "ros2"}, "allowed": [1]},
                  robot_link=True)  # fmt: skip
    b = _trr_conn({"folds": {"/b": ssh_b}, "alias_source": {"/b": "ros2"}, "allowed": [2]},
                  robot_link=True)  # fmt: skip
    merged = lr.BrainsConnection([a, b])
    first = merged.device_facts

    again = merged.device_facts
    assert all(again[name] is first[name] for name in ("folds", "alias_source", "allowed"))
    b.device_facts = {**b.device_facts, "folds": {"/b": ssh_b, "/c": ssh_b}}  # a new table
    assert merged.device_facts["folds"] == {"/a": SSH_A, "/b": ssh_b, "/c": ssh_b}
    b.device_facts["folds"]["/d"] = ssh_b  # the same table, grown in place
    assert "/d" in merged.device_facts["folds"]
    assert merged.device_facts["alias_source"] is first["alias_source"]
