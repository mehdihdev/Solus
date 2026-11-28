"""SOLUSDEV-330 P10-17: SOL's `bench.install_streamer` card (agent/tools/bench_streamer_card.py,
P10 spec 1.18, docs/api/bench-tools.md).

A call gates the robot computer through onboarding's public gates, runs ONE probe there (a fake
`robot_streams()` here: no ssh, no socket) and parks a card whose stored `shown` is exactly what
the card says. Approval replays the stored arguments only: it refuses when the computer, the user
or the streamer's digest changed, else installs, launches once to check the hello's digest, says
bye and emits `bench.streamer_installed` with ids and words only. No model is ever called.
"""

# ruff: noqa: F401, F811 — the rig's fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import shutil
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import (
    HcHosts,
    HcKey,
    HcLocal,
    _hc_card,
    _hc_logged,
    _hc_rows,
    hc_fake,
    hc_identity,
    hc_keys,
    hc_room,
)
from livebench.remote.errors import RemoteHostError
from livebench.stream.spawn import StreamerStartError
from solus_api.agent.confirmations import ParkedCall
from solus_api.agent.tools.bench_streamer_card import FAILURES, register_bench_streamer_card
from solus_api.agent.tools.hardware_hosts import SENTENCES
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import add_folder, connect_brain
from solus_api.livebench.robot_link.link_types import INSTALL_STREAMER, PROBES_PER_MINUTE
from solus_api.models import GraphEntity, ToolConfirmation
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_hardware_cards import _approve, _factory, _park
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen missing")

_TBSC_USER, _TBSC_ADDRESS, _TBSC_PORT = "rover_ops", "10.77.0.5", 2222
_TBSC_COMPUTER = f"{_TBSC_USER}@{_TBSC_ADDRESS}:{_TBSC_PORT}"
_TBSC_WS = "/srv/rover/ws"  # holds neither the login nor the address
_TBSC_CHANGED = "The robot computer or the streamer changed since this card. Ask SOL again."
_TBSC_BAD_FOLDER = (
    "That folder cannot be used as a ROS workspace: its path has a space or a shell character."
)
_TBSC_UDP = "UDP, one port per session, encrypted (ChaCha20-Poly1305)"
_TBSC_ROS = "a reader process on {d}, domain from the project settings or the computer's own; "
_TBSC_MIDDLEWARE = "its middleware opens its own local sockets while it runs"
_TBSC_RECORDINGS = (
    "~/.solus/recordings/, at most 512 MB a run and 2 GB in all, never below 1 GB free; removed "
    "only after Solus copies and checks them, or when you delete them"
)
_TBSC_LIMITS = "No root, no service; nothing runs between sessions except while a recording is "
_TBSC_LABELS = [
    "Computer", "File", "Size", "Runs as", "Network", "ROS", "Video", "Recordings", "Limits",
]  # fmt: skip


# ------------------------------------------------------------------------------------- the rig


class _TbscProc:
    """One launched streamer: its hello, `bye` and `end` recorded on the facade."""

    def __init__(self, streams: _TbscStreams, sha: str) -> None:
        self.streams, self.sha = streams, sha

    def read_hello(self, timeout: float = 20.0) -> dict[str, Any]:
        self.streams.record("read_hello")
        if self.streams.hello_error is not None:
            raise StreamerStartError(self.streams.hello_error)
        sha = self.streams.hello_sha or self.sha
        return {"v": 1, "sha": sha, "mode": "link", "key": self.streams.secret}

    def bye(self) -> None:
        self.streams.record("bye")

    def end(self, grace: float = 3.0) -> None:
        self.streams.record("end")


class _TbscStreams:
    """`local.robot_streams()`, in memory: the build, the probe, the install and the launch."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.pyz = b"PK streamer one"
        self.facts: dict[str, Any] = {
            "v": 1, "py": [3, 10, 12], "cipher": "chacha20poly1305", "distros": ["jazzy"],
            "encoders": {"h264": "x264", "vp8": True, "jpeg": True}, "cams": ["/dev/video0"],
            "can": [], "disk_free": 10**10,
        }  # fmt: skip
        self.probe_error: Exception | None = None
        self.install_error: Exception | None = None
        self.spawn_error: Exception | None = None
        self.hello_error: str | None = None
        self.hello_sha: str | None = None
        self.secret = secrets.token_hex(32)

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.pyz).hexdigest()

    def record(self, *call: Any) -> None:
        self.calls.append(call)

    def names(self) -> list[str]:
        return [str(call[0]) for call in self.calls]

    def build_streamer(self) -> Any:
        return SimpleNamespace(pyz=self.pyz, sha256=self.sha, installer_stdin=b"")

    def probe_streamer(self, target: dict[str, Any], fp: str) -> dict[str, Any]:
        self.record("probe", target["brain_id"])
        if self.probe_error is not None:
            raise self.probe_error
        return {**self.facts, "time_ns": self.secret}

    def install_streamer(self, target: dict[str, Any], fp: str, *, built: Any) -> dict[str, Any]:
        self.record("install", target["brain_id"], built.sha256)
        if self.install_error is not None:
            raise self.install_error
        return {"sha256": built.sha256, "bytes": len(built.pyz)}

    def spawn_streamer(
        self, target: dict[str, Any], fp: str, sha: str, mode: str = "link"
    ) -> _TbscProc:
        self.record("spawn", sha, mode)
        if self.spawn_error is not None:
            raise self.spawn_error
        return _TbscProc(self, sha)


class _TbscLocal(HcLocal):
    def __init__(self, hosts: HcHosts, streams: _TbscStreams) -> None:
        super().__init__(hosts)
        self.streams = streams

    def robot_streams(self) -> _TbscStreams:
        return self.streams


@pytest.fixture
def tbsc_streams() -> _TbscStreams:
    return _TbscStreams()


@pytest.fixture(autouse=True)
def tbsc_model_calls(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every model adapter's `stream`, counted: the card never calls a model."""
    from solus_api.orchestration import providers

    calls: list[str] = []
    for name, cls in vars(providers).items():
        if isinstance(cls, type) and cls.__module__ == providers.__name__ and "stream" in vars(cls):

            def counted(*_a: Any, _name: str = name, **_k: Any) -> Any:
                calls.append(_name)
                raise AssertionError("no model call")

            monkeypatch.setattr(cls, "stream", counted)
    yield calls
    assert calls == []


async def _tbsc_seed(
    w: World, key: HcKey, hosts: HcHosts, *, user: str = _TBSC_USER, folders: tuple[str, ...] = ()
) -> uuid.UUID:
    """A computer the owner connected (its pin on file) and the folders they approved there."""
    brain = await connect_brain(
        w.db, w.project.id, w.owner.id, local=HcLocal(hosts), target_spec={"name": "Rover"},
        key_type=key[0], key=key[1],
        ssh=SshFacts(host="rover.local", address=_TBSC_ADDRESS, user=user, port=_TBSC_PORT),
    )  # fmt: skip
    await w.db.commit()
    hosts.pins[str(brain)] = (key[0], key[1])
    for folder in folders:
        await add_folder(w.db, w.project.id, w.owner.id, HcLocal(hosts), brain, folder)
    await w.db.commit()
    return brain


def _tbsc_tools(
    engine: AsyncEngine, w: World, hosts: HcHosts, streams: _TbscStreams, **kw: Any
) -> ToolRegistry:
    registry = ToolRegistry()
    local = _TbscLocal(hosts, streams)
    local.host_id = kw.get("box", local.host_id)
    register_bench_streamer_card(
        registry, _factory(engine), kw.get("project", w.project).id,
        user_id=kw.get("user", w.owner).id, local=local,
    )  # fmt: skip
    return registry


async def _tbsc_park(
    engine: AsyncEngine, registry: ToolRegistry, w: World, args: dict[str, Any], **kw: Any
) -> ParkedCall:
    project, user = kw.get("project", w.project), kw.get("user", w.owner)
    team = str(project.team_id)
    return await _park(engine, registry, team, project.id, user.id, INSTALL_STREAMER, args)


def _tbsc_refused(parked: ParkedCall, code: ToolErrorCode) -> str:
    error = parked.result.error
    assert parked.confirmation_id is None and error is not None, parked
    assert error.code is code, error
    return error.message


def _tbsc_failed(result: ToolResult) -> str:
    assert not result.ok and result.error is not None, result
    return result.error.message


async def _tbsc_rows(w: World) -> int:
    count = select(func.count()).where(ToolConfirmation.tool == INSTALL_STREAMER)
    return int(await w.db.scalar(count) or 0)


def _tbsc_shown(brain: uuid.UUID, streams: _TbscStreams, **over: Any) -> dict[str, Any]:
    return {
        "brain_id": str(brain), "computer": _TBSC_COMPUTER, "user": _TBSC_USER,
        "sha256": streams.sha, "bytes": len(streams.pyz), "carrier": "udp",
        "ros_workspace": None, "telemetry_port": None, "cipher": "chacha20poly1305",
        "encoders": {"h264": "x264", "vp8": True, "jpeg": True}, "distros": ["jazzy"],
        "python": "3.10.12", "can": [], **over,
    }  # fmt: skip


# ---------------------------------------------------------------------------------- parking


async def test_parking_stamps_shown_from_the_probe_and_the_record_and_installs_nothing(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain)})

    assert parked.confirmation_id is not None, parked.result.error
    assert parked.args == {"host_id": str(brain), "shown": _tbsc_shown(brain, tbsc_streams)}
    assert tbsc_streams.names() == ["probe"]
    assert "pinned" in hc_fake.names()
    assert await _hc_logged(hc_room.db, "bench.streamer_installed") == []


@pytest.mark.parametrize(
    ("carrier", "cipher", "port", "can", "network"),
    [
        ("udp", "chacha20poly1305", None, [], _TBSC_UDP),
        (
            "udp", "chacha20poly1305", 9870, ["can0"],
            f"{_TBSC_UDP}; 127.0.0.1:9870 for your code's telemetry; reads CAN can0, never sends",
        ),
        ("ssh_only", "chacha20poly1305", None, ["can0", "vcan1"],
         "SSH only; reads CAN can0, vcan1, never sends"),
        ("ssh_only", "none", 1024, [], "SSH only; 127.0.0.1:1024 for your code's telemetry"),
        ("udp", "none", None, [], "SSH only: no cipher library on this computer"),
    ],
    ids=["udp", "udp-port-can", "ssh-only-can", "ssh-only-port", "no-cipher"],
)  # fmt: skip
async def test_the_network_row_says_the_carrier_the_port_and_the_can_reads(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, carrier: str, cipher: str, port: int | None, can: list[str],
    network: str,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tbsc_streams.facts = {**tbsc_streams.facts, "cipher": cipher, "can": can}
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)
    args: dict[str, Any] = {"host_id": str(brain), "carrier": carrier}
    if port is not None:
        args["telemetry_port"] = port

    parked = await _tbsc_park(engine, tools, hc_room, args)

    rows = _hc_rows(parked.preview)
    assert rows["Network"] == network
    assert parked.args["shown"]["telemetry_port"] == port and parked.args["shown"]["can"] == can
    assert [row["label"] for row in parked.preview] == _TBSC_LABELS


async def test_the_card_shows_the_concrete_action_and_every_row(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake, folders=(_TBSC_WS,))
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    plain = await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain)})
    named = await _tbsc_park(
        engine, tools, hc_room, {"host_id": str(brain), "ros_workspace": _TBSC_WS}
    )

    card = _hc_card(plain)
    assert card["kind"] == "approval" and card["primary"] == "Set up"
    assert card["title"] == f"Approve: let Live Bench stream from {_TBSC_COMPUTER}"
    assert card["body"] == (
        f"Puts the Live Bench streamer in ~/.solus/stream/ on {_TBSC_COMPUTER}. It runs only "
        "while a bench session from that computer is open, and while Solus copies a recorded "
        "run back afterwards."
    )
    assert card["receipt"] == f"Live Bench can stream from {_TBSC_COMPUTER}"
    more = card["more"]
    for words in ("reader process", "encodes video", "one UDP port", "until"):
        assert words in more
    rows = _hc_rows(plain.preview)
    sha = tbsc_streams.sha
    assert rows["Computer"] == _TBSC_COMPUTER
    assert rows["File"] == "~/.solus/stream/ " + " ".join(sha[i : i + 8] for i in range(0, 64, 8))
    assert rows["Size"] == f"{len(tbsc_streams.pyz)} bytes"
    assert rows["Runs as"] == f"{_TBSC_USER}, over SSH, only during a session or a recording copy"
    assert rows["ROS"] == f"{_TBSC_ROS.format(d='jazzy')}this computer only; {_TBSC_MIDDLEWARE}"
    assert rows["Video"] == "x264 (software)"
    assert rows["Recordings"] == _TBSC_RECORDINGS
    assert rows["Limits"] == f"{_TBSC_LIMITS}copied back"
    assert _hc_rows(named.preview)["ROS"] == (
        f"{_TBSC_ROS.format(d='jazzy')}this computer only; workspace {_TBSC_WS}; {_TBSC_MIDDLEWARE}"
    )
    assert named.args["shown"]["ros_workspace"] == _TBSC_WS
    texts = json.dumps([card, plain.preview, _hc_card(named), named.preview])
    assert "and N more" not in texts and " more" not in texts.replace(more, "")
    assert "no open port" not in texts


@pytest.mark.parametrize(
    ("encoders", "video"),
    [
        ({"h264": "hardware", "vp8": True, "jpeg": True}, "hardware H.264"),
        ({"h264": None, "vp8": True, "jpeg": False}, "VP8 (software)"),
        ({"h264": None, "vp8": False, "jpeg": False}, "none: numbers only"),
    ],
    ids=["hardware", "vp8", "none"],
)
async def test_the_video_row_names_the_encoder_the_probe_found(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, encoders: dict[str, Any], video: str,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tbsc_streams.facts = {**tbsc_streams.facts, "encoders": encoders, "distros": []}
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain)})

    assert _hc_rows(parked.preview)["Video"] == video
    assert parked.args["shown"]["encoders"] == encoders
    assert _hc_rows(parked.preview)["ROS"] == "no ROS 2 found on this computer"


# ---------------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "workspace", ["/home/rover_ops/other", "/srv/rover/ws/", "/srv/rover/ws/src", "ws"]
)
async def test_a_workspace_that_is_not_an_approved_folder_is_invalid_and_parks_nothing(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, workspace: str,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake, folders=(_TBSC_WS,))
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(
        engine, tools, hc_room, {"host_id": str(brain), "ros_workspace": workspace}
    )

    message = _tbsc_refused(parked, ToolErrorCode.INVALID_ARGS)
    assert "approved" in message and workspace not in message.replace(_TBSC_WS, "")
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0


@pytest.mark.parametrize("folder", ["/home/rover_ops/my ws", "/home/rover_ops/$ws"])
async def test_an_approved_folder_with_a_space_or_a_dollar_is_refused_with_its_sentence(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, folder: str,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake, folders=(folder,))
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(
        engine, tools, hc_room, {"host_id": str(brain), "ros_workspace": folder}
    )

    assert _tbsc_refused(parked, ToolErrorCode.INVALID_ARGS) == _TBSC_BAD_FOLDER
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0


@pytest.mark.parametrize(
    "args",
    [{"telemetry_port": 80}, {"telemetry_port": 65536}, {"telemetry_port": 1023},
     {"carrier": "tcp"}, {"shown": {}}, {"command": "rm -rf ~"}],
    ids=["port-80", "port-65536", "port-1023", "carrier", "shown", "extra"],
)  # fmt: skip
async def test_arguments_off_their_schema_are_refused_and_run_no_probe(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, args: dict[str, Any],
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)
    sent = {"host_id": str(brain), **args}

    parked = await _tbsc_park(engine, tools, hc_room, sent)
    direct = await tools.invoke(ToolCall(tool=INSTALL_STREAMER, args=sent))

    message = _tbsc_refused(parked, ToolErrorCode.INVALID_ARGS)
    assert "rm -rf" not in message
    assert direct.error is not None and direct.error.code is ToolErrorCode.INVALID_ARGS
    assert tbsc_streams.calls == [] and await _tbsc_rows(hc_room) == 0


async def test_the_fifth_park_in_a_minute_refuses_commits_its_event_and_runs_no_probe(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)
    ports = [9001, 9002, 9003, 9004, 9005]

    parks = [
        await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain), "telemetry_port": port})
        for port in ports
    ]

    assert PROBES_PER_MINUTE == 4
    assert all(parked.confirmation_id is not None for parked in parks[:4])
    message = _tbsc_refused(parks[4], ToolErrorCode.UNAVAILABLE)
    assert "a minute" in message
    assert tbsc_streams.names() == ["probe"] * 4
    budget = {"budget": "robot_probe", "retry_after_seconds": 60}
    assert await _hc_logged(hc_room.db, "rate_limit.exceeded") == [budget]


@pytest.mark.parametrize("outcome", ["python_old", "protocol", "timeout"])
async def test_a_failed_probe_parks_nothing_and_says_one_fixed_sentence(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, outcome: str,
) -> None:  # fmt: skip
    brain = await _tbsc_seed(hc_room, hc_keys["a"], hc_fake)
    tbsc_streams.probe_error = StreamerStartError(outcome)
    tools = _tbsc_tools(engine, hc_room, hc_fake, tbsc_streams)

    parked = await _tbsc_park(engine, tools, hc_room, {"host_id": str(brain)})

    error = parked.result.error
    assert parked.confirmation_id is None and error is not None
    assert error.message.endswith(".") and outcome not in error.message
    assert await _tbsc_rows(hc_room) == 0


# --------------------------------------------------------------------------------- approval


async def _tbsc_parked(
    engine: AsyncEngine, w: World, hosts: HcHosts, key: HcKey, streams: _TbscStreams
) -> tuple[uuid.UUID, ToolRegistry, ParkedCall]:
    brain = await _tbsc_seed(w, key, hosts, folders=(_TBSC_WS,))
    tools = _tbsc_tools(engine, w, hosts, streams)
    args = {"host_id": str(brain), "ros_workspace": _TBSC_WS, "carrier": "ssh_only"}
    parked = await _tbsc_park(engine, tools, w, args)
    assert parked.confirmation_id is not None, parked.result.error
    return brain, tools, parked


async def test_approval_installs_launches_once_checks_the_digest_says_bye_and_emits(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    brain, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)

    result = await _approve(engine, tools, parked, hc_room.project.id, hc_room.owner.id)

    assert result.ok and result.value == {
        "host_id": str(brain), "installed": True, "carrier": "ssh_only",
    }  # fmt: skip
    sha = tbsc_streams.sha
    assert tbsc_streams.calls == [
        ("probe", str(brain)), ("install", str(brain), sha), ("spawn", sha, "link"),
        ("read_hello",), ("bye",), ("end",),
    ]  # fmt: skip
    payload = {"brain_id": str(brain), "bytes": len(tbsc_streams.pyz), "carrier": "ssh_only",
               "workspace": True}  # fmt: skip
    assert await _hc_logged(hc_room.db, "bench.streamer_installed") == [payload]


@pytest.mark.parametrize("change", ["computer", "user", "digest"])
async def test_a_change_between_park_and_approval_refuses_with_the_cards_sentence(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, change: str,
) -> None:  # fmt: skip
    brain, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)
    if change == "digest":
        tbsc_streams.pyz = b"PK streamer two"
    else:
        row = await hc_room.db.get(GraphEntity, brain, populate_existing=True)
        assert row is not None
        ssh = dict(row.attrs["ssh"])
        ssh.update(address="10.77.0.6") if change == "computer" else ssh.update(user="rover_two")
        row.attrs = {**row.attrs, "ssh": ssh}
        await hc_room.db.commit()

    result = await _approve(engine, tools, parked, hc_room.project.id, hc_room.owner.id)

    assert _tbsc_failed(result) == _TBSC_CHANGED
    assert tbsc_streams.names() == ["probe"]
    assert await _hc_logged(hc_room.db, "bench.streamer_installed") == []


async def test_the_run_rechecks_the_stored_args_itself_when_called_with_them(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    _, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)
    tbsc_streams.pyz = b"PK streamer two"

    result = await tools.invoke_stored(ToolCall(tool=INSTALL_STREAMER, args=dict(parked.args)))

    assert _tbsc_failed(result) == _TBSC_CHANGED and tbsc_streams.names() == ["probe"]


_TBSC_FAILURES = [
    ("install", StreamerStartError("install_failed")),
    ("install", StreamerStartError("refused")),
    ("install", RemoteHostError("unreachable")),
    ("spawn", RemoteHostError("host_key_changed")),
    ("hello", "timeout"),
    ("hello", "streamer_missing"),
    ("hello", "streamer_mismatch"),
    ("hello", "protocol"),
]


@pytest.mark.parametrize(
    ("stage", "error"),
    _TBSC_FAILURES,
    ids=["install-failed", "install-refused", "unreachable", "key", "timeout", "missing",
         "mismatch", "protocol"],
)  # fmt: skip
async def test_a_failure_of_the_run_is_one_fixed_sentence_and_emits_nothing(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, stage: str, error: Any,
) -> None:  # fmt: skip
    _, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)
    if stage == "install":
        tbsc_streams.install_error = error
    elif stage == "spawn":
        tbsc_streams.spawn_error = error
    else:
        tbsc_streams.hello_error = error

    result = await _approve(engine, tools, parked, hc_room.project.id, hc_room.owner.id)

    message = _tbsc_failed(result)
    assert message in {*FAILURES.values(), *SENTENCES.values()}, message
    assert _TBSC_ADDRESS not in message and _TBSC_USER not in message
    assert await _hc_logged(hc_room.db, "bench.streamer_installed") == []
    if stage == "hello":
        assert tbsc_streams.names()[-1] == "end" and "bye" not in tbsc_streams.names()


async def test_a_hello_naming_another_digest_is_refused_and_ends_the_process(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams,
) -> None:  # fmt: skip
    _, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)
    tbsc_streams.hello_sha = "0" * 64

    result = await _approve(engine, tools, parked, hc_room.project.id, hc_room.owner.id)

    assert "not the one" in _tbsc_failed(result)
    assert tbsc_streams.names()[-2:] == ["read_hello", "end"]
    assert await _hc_logged(hc_room.db, "bench.streamer_installed") == []


async def test_no_key_login_or_address_reaches_a_log_an_event_a_result_or_the_stored_args(
    engine: AsyncEngine, hc_room: World, hc_fake: HcHosts, hc_keys: dict[str, HcKey],
    tbsc_streams: _TbscStreams, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    caplog.set_level(logging.DEBUG)
    _, tools, parked = await _tbsc_parked(engine, hc_room, hc_fake, hc_keys["a"], tbsc_streams)
    result = await _approve(engine, tools, parked, hc_room.project.id, hc_room.owner.id)
    tbsc_streams.install_error = StreamerStartError("install_failed")
    again = await _tbsc_park(
        engine, tools, hc_room, {"host_id": parked.args["host_id"], "telemetry_port": 9100}
    )
    failed = await _approve(engine, tools, again, hc_room.project.id, hc_room.owner.id)

    secret = tbsc_streams.secret
    events = await _hc_logged(hc_room.db, "bench.streamer_installed")
    limits = await _hc_logged(hc_room.db, "rate_limit.exceeded")
    seen_by_model = json.dumps(
        [result.model_dump(mode="json"), failed.model_dump(mode="json"),
         parked.result.model_dump(mode="json"), again.result.model_dump(mode="json")]
    )  # fmt: skip
    logs = "\n".join(record.getMessage() for record in caplog.records)
    for text in (json.dumps(events + limits), seen_by_model, logs):
        for word in (secret, _TBSC_ADDRESS, _TBSC_USER, "rover.local"):
            assert word not in text, word
    assert secret not in json.dumps([parked.args, again.args])
    assert all(not getattr(record, "brain", None) for record in caplog.records)
