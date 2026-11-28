"""SOLUSDEV-330 P10-21 step 2: the capture test (decision 41's 10.4: "Add a test that captures
packets and confirms no frame or value is readable").

The REAL streamer (installed by its own installer into a scratch robot HOME, launched by the REAL
spawn through `robot_link_sshd.RlsStandIn`) and the REAL laptop link, the user-space proxy between
the two UDP ends. Telemetry-library lines full of canaries are sent to the streamer's 127.0.0.1
port until at least 1 MiB of payload was captured; then every datagram the proxy forwarded (both
directions), and every `D` record the robot wrote on its SSH carrier (its stdout, kept by the
stand-in's tee), holds none of the canaries, and the payload bytes' entropy is at least 7.5 bits
a byte over 1 MiB. Each canary is at least 8 bytes, so a random match in 1 MiB is below one in a
billion. The laptop reads the canaries back after decryption (they did travel).

With `SOLUS_LIVE_ROS=jazzy` and `SOLUS_LIVE_STREAM_TOOLS=1` the same scan also runs with a
`cam2image` burger publisher and a JointState publisher on domain 231: the topic name, the
first 16 bytes of each JPEG still and the first 12 bytes of the H.264 SPS the robot made (read
back on the laptop after decryption) join the canaries. No root, iptables, tc or namespace;
nothing reaches a host but 127.0.0.1.
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import socket
import struct
import subprocess
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from hardware_host_rig import HcKey, hc_identity, hc_keys, hc_room
from robot_link_sshd import (
    CANARY_DEVICE,
    CANARY_VALUE,
    RLS_DOMAIN,
    RlsBench,
    RlsLogin,
    RlsReach,
    RlsStandIn,
    rls_bench_of,
    rls_end,
    rls_until,
)
from solus_api.hardware.config import (
    BrainIdentity,
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.robot_link.link_connection import LinkStreamUnit
from solus_api.livebench.robot_link.link_types import OUTER_BYTES
from solus_api.livebench.robot_link.link_wire import RECORD_HEADER_BYTES
from solus_api.models import Domain, GraphEdge, GraphEntity
from sqlalchemy.ext.asyncio import AsyncEngine
from test_link_planning import TlpHosts, tlp_bound, tlp_hosts
from test_ssh_hosts import World

pytestmark = pytest.mark.skipif(
    __import__("shutil").which("ssh-keygen") is None or not Path("/usr/bin/python3").is_file(),
    reason="ssh-keygen or /usr/bin/python3 missing",
)

MIB: Final = 1024 * 1024
ENTROPY_MIN: Final = 7.5  # bits a byte
CAPTURE_S: Final = 60.0  # 1 MiB of payload at the library's agreed rate, with room
LINES_HZ: Final = 180.0  # under the library's 200 lines a second
LINE_VALUES: Final = 40  # each line about 900 bytes: under one datagram's payload, under 256 KiB/s
RECORD_D: Final = 0x44
CANARY_TOPIC: Final = "/solus_canary_topic"
CAMERA_TOPIC: Final = "/image"
_ROS_LIVE: Final = (
    os.environ.get("SOLUS_LIVE_ROS") == "jazzy" and os.environ.get("SOLUS_LIVE_STREAM_TOOLS") == "1"
)
_ROS_ENV: Final = (
    f". /opt/ros/jazzy/setup.sh; ROS_DOMAIN_ID={RLS_DOMAIN}; "
    "ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST; export ROS_DOMAIN_ID ROS_AUTOMATIC_DISCOVERY_RANGE; "
)
_JOINTS: Final = "{name: [canary_joint], position: [" + repr(CANARY_VALUE) + "]}"
_PUBLISHERS: Final = (
    "exec ros2 topic pub -r 20 " + CANARY_TOPIC + " sensor_msgs/msg/JointState '" + _JOINTS + "'",
    # the size the laptop asks of an image topic (OFFER_VIDEO); a frame of another size is dropped
    "exec ros2 run image_tools cam2image --ros-args -p burger_mode:=true"
    " -p width:=1280 -p height:=720 -p frequency:=30.0",
)


def base_canaries() -> dict[str, bytes]:
    """The canaries every run looks for: each at least 8 bytes."""
    four = [CANARY_VALUE] * 4
    return {
        "device_id": CANARY_DEVICE.encode(),
        "value_f64_le": struct.pack("<d", CANARY_VALUE),
        "value_f64_be": struct.pack(">d", CANARY_VALUE),
        "value_ascii": repr(CANARY_VALUE).encode(),
        "values_f32_le": struct.pack("<4f", *four),
        "values_f32_be": struct.pack(">4f", *four),
        "json_key": b'"device_id":',
    }


def _rlcap_line() -> bytes:
    values = {f"v{i:02d}": CANARY_VALUE for i in range(LINE_VALUES)}
    return json.dumps({"device_id": CANARY_DEVICE, "values": values}).encode()


async def _rlcap_send(port: int, stop: asyncio.Event) -> int:
    """Canary lines to the streamer's library port at `LINES_HZ` until `stop`."""
    sent, line = 0, _rlcap_line()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as lib:
        while not stop.is_set():
            lib.sendto(line, ("127.0.0.1", port))
            sent += 1
            await asyncio.sleep(1.0 / LINES_HZ)
    return sent


def ssh_d_records(stdout: bytes) -> list[bytes]:
    """Every `D` record body of the robot's stdout: records begin after the hello line."""
    start = stdout.find(b"SOLUS-STREAM/1 ")
    at = stdout.index(b"\n", start) + 1 if start >= 0 else len(stdout)
    found: list[bytes] = []
    while at + RECORD_HEADER_BYTES <= len(stdout):
        kind, length = struct.unpack_from(">BI", stdout, at)
        body = stdout[at + RECORD_HEADER_BYTES : at + RECORD_HEADER_BYTES + length]
        found += [body] if kind == RECORD_D else []
        at += RECORD_HEADER_BYTES + length
    return found


def entropy(data: bytes) -> float:
    """Shannon entropy in bits a byte."""
    total = len(data)
    return -sum(n / total * math.log2(n / total) for n in Counter(data).values())


def payload_of(datagrams: list[bytes]) -> bytes:
    """Each datagram's bytes after its outer header (the sealed part), joined."""
    return b"".join(d[OUTER_BYTES:] for d in datagrams)


def hits(datagrams: list[bytes], canaries: dict[str, bytes]) -> dict[str, int]:
    """For each canary, how many datagrams hold it."""
    return {name: sum(mark in d for d in datagrams) for name, mark in canaries.items()}


@pytest.fixture
async def rlcap_bench(
    hc_room: World, hc_keys: dict[str, HcKey], tlp_hosts: TlpHosts, tmp_path: Path,
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[RlsBench]:  # fmt: skip
    home = tmp_path / "robot_home"
    home.mkdir(mode=0o700)
    reach = RlsReach(RlsStandIn(home, tee=True), home)
    login = RlsLogin(key=hc_keys["a"][:2])
    async with rls_bench_of(hc_room, tlp_hosts, reach, engine, monkeypatch, login) as bench:
        yield bench


def _rlcap_tee(bench: RlsBench) -> bytes:
    tee = bench.runner.tee
    assert tee is not None
    return bytes(tee)


def _rlcap_sealed(bench: RlsBench) -> list[bytes]:
    """Every datagram the proxies forwarded, both directions, and every `D` record so far."""
    forwarded = [c.data for proxy in bench.proxies for c in proxy.capture]
    return forwarded + ssh_d_records(_rlcap_tee(bench))


async def _rlcap_capture(bench: RlsBench) -> tuple[list[bytes], int]:
    """Canary lines sent until 1 MiB of sealed payload was captured: (sealed, lines sent)."""
    stop = asyncio.Event()
    sending = asyncio.create_task(_rlcap_send(bench.lib_port, stop))
    try:
        enough = lambda: len(payload_of(_rlcap_sealed(bench))) >= MIB  # noqa: E731
        await rls_until(enough, CAPTURE_S)
    finally:
        stop.set()
        sent = await asyncio.wait_for(sending, 5.0)
    return _rlcap_sealed(bench), sent


def _rlcap_scan(sealed: list[bytes], canaries: dict[str, bytes]) -> float:
    """No canary anywhere; the entropy over the first 1 MiB of sealed payload."""
    assert all(len(mark) >= 8 for mark in canaries.values()), canaries
    assert hits(sealed, canaries) == dict.fromkeys(canaries, 0)
    payload = payload_of(sealed)
    assert len(payload) >= MIB
    return entropy(payload[:MIB])


@pytest.mark.parametrize("carrier", ["udp", "ssh_only"])
async def test_step2_no_canary_is_readable_in_any_datagram_or_d_record_and_the_bytes_look_random(
    rlcap_bench: RlsBench, carrier: str
) -> None:
    if carrier == "ssh_only":
        await rlcap_bench.card("ssh_only")
    record, conn = await rlcap_bench.open()
    if carrier == "udp":
        await rls_until(lambda: conn.transport.udp_up)
    sealed, sent = await _rlcap_capture(rlcap_bench)
    assert _rlcap_scan(sealed, base_canaries()) >= ENTROPY_MIN
    forwarded = sum(len(p.capture) for p in rlcap_bench.proxies)
    records = len(ssh_d_records(_rlcap_tee(rlcap_bench)))
    assert (forwarded > 0) is (carrier == "udp") and (records > 0) is (carrier == "ssh_only")
    assert conn.transport.carrier == ("udp" if carrier == "udp" else "ssh")
    await rls_until(lambda: rlcap_bench.ingested(record) > 0)  # it travelled, and decrypts
    values = await rlcap_bench.values()
    assert values and set(values) == {CANARY_VALUE} and sent > 0


def test_the_d_record_reader_and_the_scan_find_a_planted_canary() -> None:
    """The scan's own check: a canary planted in a record or a datagram is found."""
    plain = b"SOLUS-STREAM/1 ab {}\n" + struct.pack(">BI", 0x4A, 2) + b"{}"
    planted = plain + struct.pack(">BI", RECORD_D, 8) + struct.pack("<d", CANARY_VALUE)
    assert ssh_d_records(planted) == [struct.pack("<d", CANARY_VALUE)]
    assert hits([b"x" + b'"device_id":' + b"y"], base_canaries())["json_key"] == 1
    assert entropy(bytes(range(256)) * 4096) == 8.0 and entropy(b"\0" * 64) == 0.0


# ------------------------------------------------------- with ROS: a camera and a joint topic


@contextlib.contextmanager
def _rlcap_publishers() -> Iterator[list[subprocess.Popen[bytes]]]:
    """The two publishers on domain 231, each in its own group, ended and reaped."""
    started: list[subprocess.Popen[bytes]] = []
    try:
        for command in _PUBLISHERS:
            started.append(subprocess.Popen(  # noqa: S603 - constant argv, opt-in only
                ["/bin/sh", "-c", _ROS_ENV + command], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            ))  # fmt: skip
        yield started
    finally:
        for proc in started:
            rls_end(proc)


async def _rlcap_ros_parts(bench: RlsBench) -> None:
    """The joint topic's part and a camera part (shown as video) held by the robot."""
    w = bench.w
    for name, ref in (("Canary joints", CANARY_TOPIC), ("Canary camera", CAMERA_TOPIC)):
        part = GraphEntity(project_id=w.project.id, domain=Domain.PROJECT, kind="part",
                           origin="manual", name=name, external_ref=ref)  # fmt: skip
        w.db.add(part)
        await w.db.flush()
        w.db.add(GraphEdge(project_id=w.project.id, src_id=bench.robot, dst_id=part.id,
                           relation_type="contains", domain_pair="project<->project",
                           origin="manual"))  # fmt: skip
        if ref == CAMERA_TOPIC:
            config = EntityHardwareConfig(
                entity_id=part.id, identity=list[BrainIdentity](),
                component=PartConfig(telemetry=[TelemetryChannel(name="frame", display="video")]),
                provenance={"component": ProvenanceRecord(by=FieldProvenance.USER)},
            )  # fmt: skip
            await put_entity_config(w.db, w.project.id, part, config, expected_version=0,
                                    created_by=w.owner.id)  # fmt: skip
    await w.db.commit()


def _rlcap_sps(units: list[LinkStreamUnit]) -> bytes | None:
    """The first 12 bytes of the first H.264 SPS (NAL type 7) in the video units."""
    for unit in units:
        data = unit.payload
        at = data.find(b"\x00\x00\x01")
        while at >= 0:
            if at + 3 < len(data) and data[at + 3] & 0x1F == 7 and len(data) >= at + 15:
                return data[at + 3 : at + 15]
            at = data.find(b"\x00\x00\x01", at + 3)
    return None


def _rlcap_media_canaries(units: list[LinkStreamUnit]) -> dict[str, bytes]:
    found = {"topic": CANARY_TOPIC.encode()}
    stills = [u.payload for u in units if u.kind == "still" and u.payload[:2] == b"\xff\xd8"]
    found.update({f"jpeg_{i}": still[:16] for i, still in enumerate(stills[:8])})
    sps = _rlcap_sps([u for u in units if u.kind == "video"])
    return {**found, **({"h264_sps": sps} if sps else {})}


def _rlcap_take(conn: Any, units: list[LinkStreamUnit]) -> list[Any]:
    rows = [row for row in conn.streams.rows() if row.kind == "video"]
    return [conn.subscribe_stream(row.stream_id, units.append) for row in rows]


@pytest.mark.skipif(not _ROS_LIVE, reason="opt-in: SOLUS_LIVE_ROS=jazzy, SOLUS_LIVE_STREAM_TOOLS=1")
async def test_step2_live_ros_no_topic_name_still_or_sps_is_readable_in_the_capture(
    rlcap_bench: RlsBench,
) -> None:
    await _rlcap_ros_parts(rlcap_bench)
    units: list[LinkStreamUnit] = []
    with _rlcap_publishers():
        await asyncio.sleep(3.0)  # discovery: the publishers are seen before the robot offers
        record, conn = await rlcap_bench.open()
        await rls_until(lambda: conn.transport.udp_up)
        await rls_until(lambda: any(row.kind == "video" for row in conn.streams.rows()), 30.0)
        dropping = _rlcap_take(conn, units)
        try:
            with contextlib.suppress(TimeoutError):
                await rls_until(lambda: any(u.kind in ("video", "still") for u in units), 30.0)
            rows = [row.model_dump(exclude_none=True) for row in conn.streams.rows()]
            assert units, (str(rows), bytes(rlcap_bench.runner.stderr[-2000:]))
            sealed, _sent = await _rlcap_capture(rlcap_bench)
        finally:
            for stop in dropping:
                stop()
    media = _rlcap_media_canaries(units)
    assert "h264_sps" in media or any(name.startswith("jpeg_") for name in media), list(media)
    assert _rlcap_scan(sealed, {**base_canaries(), **media}) >= ENTROPY_MIN
    assert rlcap_bench.ingested(record) > 0
