"""SOLUSDEV-330 P10-21 (test helper): the laptop half of a robot link as a child process, so a
test can SIGKILL it as the API process dying (step 8) or SIGSTOP it as a heartbeat that stops
with nothing closed.

`python robot_link_laptop_child.py <robot home> <library port>`: launches the REAL streamer
installed in `<robot home>` through the no-ssh stand-in (`robot_link_sshd.RlsStandIn`, laptop
127.0.0.1), opens a `RobotLinkConnection` (no database: a planner with no topic and an empty
landing set; the library port asked), waits for UDP, writes ONE JSON line to stdout
(`streamer_pid`, `robot_port`, `laptop_port`) and then holds the streamer's pipes and the link
until it is killed. It never ends the streamer itself.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from functools import partial
from pathlib import Path
from typing import Final

from robot_link_sshd import RlsStandIn, RlsStreams, rls_build
from solus_api.livebench.robot_link import link_offer as lo
from solus_api.livebench.robot_link import link_planning as lp
from solus_api.livebench.robot_link import link_types as lt
from solus_api.livebench.robot_link.link_connection import RobotLinkConnection, RobotLinkSetup

RLC_BRAIN: Final = uuid.UUID(int=0xB21)
RLC_REF: Final = "ssh:" + "C" * 43
RLC_DOMAIN: Final = 231  # no publisher there: the offer finds no topic
RLC_UP_S: Final = 10.0


class RlcPlanner:
    """No topic, no landing part: the link carries only the library's port."""

    async def plan(
        self, hello: lt.StreamerHello, offered: lt.StreamerOffered | None
    ) -> lo.OfferPlan:
        return lo.OfferPlan(brain_ref=RLC_REF, room=0)

    async def landing(self) -> frozenset[uuid.UUID]:
        return frozenset()


async def rlc_open(home: Path, port: int) -> tuple[RobotLinkConnection, int]:
    streams = RlsStreams(RlsStandIn(home, laptop="127.0.0.1"))
    target = {"brain_id": str(RLC_BRAIN), "host": "127.0.0.1", "user": "robot", "port": 22}
    sha = rls_build().sha256
    started = await asyncio.to_thread(streams.spawn_streamer, target, "SHA256:x", sha, "link")
    setup = RobotLinkSetup(
        brain_id=RLC_BRAIN, brain_ref=RLC_REF, nonce=started.nonce, sha=sha, planner=RlcPlanner(),
        settings=lo.OfferSettings(domain=RLC_DOMAIN, telemetry_port=port),
    )  # fmt: skip
    process = await lp.streamer_link_process(started)
    conn = RobotLinkConnection(process, setup, udp_target=partial(lp._lp_udp, "127.0.0.1"))
    await conn.start()
    return conn, started.proc.pid


async def rlc_main(home: Path, port: int) -> None:
    conn, pid = await rlc_open(home, port)
    async with asyncio.timeout(RLC_UP_S):
        while (addresses := conn.transport.udp_addresses) is None or not conn.transport.udp_up:
            await asyncio.sleep(0.02)
    said = {"streamer_pid": pid, "robot_port": addresses[1][1], "laptop_port": addresses[0][1]}
    sys.stdout.write(json.dumps(said) + "\n")
    sys.stdout.flush()
    await asyncio.Event().wait()  # held until this process is killed


if __name__ == "__main__":
    asyncio.run(rlc_main(Path(sys.argv[1]), int(sys.argv[2])))
