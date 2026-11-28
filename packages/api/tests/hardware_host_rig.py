"""SOLUSDEV-326 P6-T9: the shared rig of the host card suites (fakes, fixtures, helpers).

The fakes mirror the frozen P6-T5 facade; the test modules import the fixtures from here."""

from __future__ import annotations

import hashlib
import uuid
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

import pytest
from livebench.remote import HostError
from solus_api.agent.tools.hardware_host_cards import (
    register_host_cards,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.contracts.action_gate import Card
from solus_api.graph.live import LiveHub
from solus_api.hardware.ssh_host_facts import SshFacts
from solus_api.hardware.ssh_hosts import HOSTS, add_folder, connect_brain
from solus_api.models import DataEvent, User
from solus_api.services.machines import MachineIn, upsert_machine
from solus_contracts.ssh_known_hosts import fingerprint
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_hardware_cards import _approve, _factory, _park, _ran, _refused
from test_ssh_hosts import HOST_ID, World, _keygen, _team_project

ROOT, FILE = "/home/pi/ws", "/home/pi/ws/params.yaml"
HcKey = tuple[str, str, str]


class HcRemote:
    """What `hosts.host(target, fp)` hands back: one robot computer's relay."""

    def __init__(self, hosts: HcHosts) -> None:
        self.hosts = hosts

    def stat_dir(self, path: str) -> dict[str, Any]:
        self.hosts.record("stat_dir", path)
        real = self.hosts.realpaths.get(path, path)
        homes = getattr(self.hosts, "holds_home", ())  # a test sets the real paths that hold it
        return {"realpath": real, "holds_home": real in homes}

    def read_file(self, root: str, rel: str, *, max_bytes: int) -> dict[str, Any]:
        self.hosts.record("read_file", root, rel)
        data = self.hosts.files[f"{root}/{rel}"]
        return {"data": data, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

    def write_file(self, root: str, rel: str, data: bytes, *, expect_sha256: str) -> dict[str, str]:
        self.hosts.record("write_file", root, rel, data, expect_sha256)
        path = f"{root}/{rel}"
        old = self.hosts.files[path]
        if hashlib.sha256(old).hexdigest() != expect_sha256:
            raise HostError("refused")
        backup = f"{Path(rel).name}.solus-backup-20261120T101500Z"
        self.hosts.files[str(Path(path).parent / backup)] = old
        self.hosts.files[path] = data
        return {"sha256": hashlib.sha256(data).hexdigest(), "backup": backup}


class HcHosts:
    """The frozen facade, in memory. `gone` makes every call fail: the network is away."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.scans: dict[str, tuple[str, str]] = {}
        self.pins: dict[str, tuple[str, str]] = {}
        self.unreadable = False
        self.gone = False
        self.probe_error: str | None = None
        self.files: dict[str, bytes] = {FILE: b"gain: 1\n"}
        self.realpaths: dict[str, str] = {}
        self.log = ["started", "ready"]

    def record(self, *call: Any) -> None:
        assert not self.gone, f"the network is gone: {call[0]}"
        self.calls.append(call)

    def names(self) -> list[str]:
        return [str(call[0]) for call in self.calls]

    def scan_key(self, host: str, port: int, *, home: Any = None) -> dict[str, str]:
        self.record("scan_key", host, port)
        if host not in self.scans:
            raise HostError("unreachable")
        key_type, key = self.scans[host]
        return {"key_type": key_type, "key": key, "fingerprint": fingerprint(key)}

    def pinned(self, brain_id: str, *, home: Any = None) -> dict[str, str] | None:
        self.record("pinned", brain_id)
        if self.unreadable:
            raise HostError("host_keys_unreadable")
        found = self.pins.get(brain_id)
        if found is None:
            return None
        return {"key_type": found[0], "fingerprint": fingerprint(found[1])}

    def pin(
        self, brain_id: str, key_type: str, key: str, *, replaces: str | None, home: Any = None
    ) -> None:
        self.record("pin", brain_id, key_type, key)
        if self.pins.setdefault(brain_id, (key_type, key)) != (key_type, key):
            raise HostError("refused")

    def probe(self, target: dict[str, Any], fp: str, *, home: Any = None) -> None:
        self.record("probe", target["brain_id"], fp)
        if self.probe_error:
            raise HostError(self.probe_error)

    def host(self, target: dict[str, Any], fp: str, *, home: Any = None) -> HcRemote:
        self.record("host", target["brain_id"])
        return HcRemote(self)

    def install_agent(self, target: dict[str, Any], fp: str, *, home: Any = None) -> dict[str, Any]:
        from livebench.remote.build import build_agent

        self.record("install_agent", target["brain_id"])
        return {
            "sha256": build_agent().sha256,
            "python": "3.12.1",
            "clock": {"offset_ms": 1.5, "jitter_ms": 0.25},
        }

    def restart_unit(
        self, target: dict[str, Any], fp: str, unit: str, *, home: Any = None
    ) -> dict[str, Any]:
        self.record("restart_unit", target["brain_id"], unit)
        return {"exit": 0, "active": "active", "log": self.log}

    def unit_state(
        self, target: dict[str, Any], fp: str, unit: str, scope: str, *, home: Any = None
    ) -> dict[str, Any]:
        self.record("unit_state", target["brain_id"], unit, scope)
        return {"active": "inactive", "log": self.log}


class HcLocal:
    def __init__(self, hosts: HcHosts) -> None:
        self.host_id, self._hosts = HOST_ID, hosts

    def hosts(self) -> HcHosts:
        return self._hosts


@pytest.fixture(autouse=True)
def hc_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from solus_api.hardware.host_topology import LocalHostProvider

    async def identity(self: LocalHostProvider) -> str | None:
        return getattr(self.local, "host_id", None)

    monkeypatch.setattr(LocalHostProvider, "identity", identity)


@pytest.fixture(scope="module")
def hc_keys(tmp_path_factory: pytest.TempPathFactory) -> dict[str, HcKey]:
    base = tmp_path_factory.mktemp("hostcardkeys")
    other = base / "other"
    other.mkdir()
    return {"a": _keygen(base, "ed25519"), "b": _keygen(other, "ed25519")}


@pytest.fixture
async def hc_room(db: AsyncSession) -> World:
    """A project of two members; the first (`owner`) registered this API's machine."""
    tag = uuid.uuid4().hex[:8]
    owner = User(
        supabase_user_id=f"sub-o-{tag}", email=f"o-{tag}@example.com", data_collection_consent=True
    )
    mate = User(
        supabase_user_id=f"sub-m-{tag}", email=f"m-{tag}@example.com", data_collection_consent=True
    )
    db.add_all([owner, mate])
    await db.flush()
    project = await _team_project(db, tag, owner, mate)
    await upsert_machine(
        db, project.id, owner.id, HOST_ID, MachineIn(hostname="bench", os="linux", arch="arm64")
    )
    await db.commit()
    return World(db, project, owner, mate)


@pytest.fixture
def hc_fake() -> HcHosts:
    return HcHosts()


@pytest.fixture
def hc_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".ssh").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


def _hc_tools(
    engine: AsyncEngine, w: World, hosts: HcHosts, user: User | None = None
) -> ToolRegistry:
    registry = ToolRegistry()
    register_host_cards(
        registry,
        _factory(engine),
        w.project.id,
        user_id=(user or w.owner).id,
        local=HcLocal(hosts),
        hub=LiveHub(),
    )
    return registry


def _hc_card(parked: Any) -> dict[str, Any]:
    """The card is the contract's, and every card these tools park keeps its bounds."""
    assert parked.card is not None, parked.result.error
    card = Card.model_validate(parked.card)
    assert len(card.primary) <= 24 and len(card.secondary or "") <= 24
    assert len(card.title.split()) <= 8 and card.resumes is True and "\n" not in card.body
    return dict(parked.card)


async def _hc_park(
    engine: AsyncEngine,
    registry: ToolRegistry,
    w: World,
    tool: str,
    args: dict[str, Any],
    user: User | None = None,
) -> Any:
    who = user or w.owner
    return await _park(engine, registry, str(w.project.team_id), w.project.id, who.id, tool, args)


async def _hc_approve(
    engine: AsyncEngine, registry: ToolRegistry, w: World, parked: Any
) -> dict[str, Any]:
    return _ran(await _approve(engine, registry, parked, w.project.id, w.owner.id))


async def _hc_refused(
    engine: AsyncEngine,
    registry: ToolRegistry,
    w: World,
    tool: str,
    args: dict[str, Any],
    code: ToolErrorCode,
    user: User | None = None,
) -> str:
    return _refused(await _hc_park(engine, registry, w, tool, args, user), code)


def _hc_rows(preview: list[dict[str, Any]]) -> dict[str, str]:
    return {row["label"]: row["after"] for row in preview}


async def _hc_logged(db: AsyncSession, name: str) -> list[dict[str, Any]]:
    rows = await db.scalars(select(DataEvent).where(DataEvent.event_type == name))
    return [row.payload for row in rows]


def _hc_found(w: World, host: str = "10.0.0.5", **row: Any) -> str:
    """A `find_hosts` result kept for the owner (P6-T8's HostStore row)."""
    cid = uuid.uuid4().hex[:12]
    found = {"candidate_id": cid, "source": "mdns", "host": host, "user": "pi", "port": 22}
    HOSTS.put_candidate(w.project.id, w.owner.id, cid, {**found, **row})
    return cid


async def _hc_seed(w: World, key: HcKey, hosts: HcHosts, *, address: str = "10.0.0.5") -> uuid.UUID:
    """A computer the owner already connected: its brain in the graph and its pin in the file."""
    brain = await connect_brain(
        w.db,
        w.project.id,
        w.owner.id,
        local=HcLocal(hosts),
        target_spec={"name": f"Rover {address}"},
        key_type=key[0],
        key=key[1],
        ssh=SshFacts(host="pi.local", address=address, user="pi", port=22),
    )
    await w.db.commit()
    hosts.pins[str(brain)] = (key[0], key[1])
    hosts.scans[address] = (key[0], key[1])
    return brain


async def _hc_folder(
    w: World, brain: uuid.UUID, hosts: HcHosts, text: bytes = b"gain: 1\n"
) -> None:
    """The folder approved and the file read this session (what P6-T8 leaves in the HostStore)."""
    await add_folder(w.db, w.project.id, w.owner.id, HcLocal(hosts), brain, ROOT)
    await w.db.commit()
    HOSTS.put_read(
        w.project.id,
        w.owner.id,
        brain=brain,
        realpath=FILE,
        sha256=hashlib.sha256(text).hexdigest(),
    )


class P12FakeChannel:
    """The relayed channel as `RoutedHandle` asks it: a stray byte once the test says so, and the
    facade's steps (c225c9f7): a step yields the sticky count before it; `forgive` clears it."""

    def __init__(self) -> None:
        self.stray = False

    def strayed(self) -> bool:
        return self.stray

    def step(self, kind: str) -> AbstractContextManager[int]:
        return nullcontext(0)

    def forgive(self, before: int) -> None:
        self.stray = False
