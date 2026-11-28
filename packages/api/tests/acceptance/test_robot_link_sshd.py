"""SOLUSDEV-330 P10-21: steps 1, 4 and 5 of the robot link's acceptance again, through REAL ssh
to the private sshd (opt-in `SOLUS_LIVE_SSHD=1` and `/usr/sbin/sshd`).

The sshd is `docs/qa/acceptance/P6-suites.md` Stage 3's procedure (P12's `relay_sshd.RelaySshd`,
its config rendered from `fixtures/robot_link/sshd_config.template`): `/usr/sbin/sshd -D -e -f
<scratch config>` on 127.0.0.1 at a free port, throwaway host and login keys, a private
ssh-agent, scratch laptop and robot HOMEs, the current user (never root), started and stopped by
the test itself; the real HOME is unchanged afterwards. The laptop reaches it with onboarding's
real `SshRunner` (the pinned host key, argv only); the streamer is installed by its own
installer and launched by the real spawn. sshd names the client in `SSH_CONNECTION` itself, so
the user-space UDP proxy's back address is 127.0.0.1 here. Nothing reaches a host but 127.0.0.1.
"""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from acceptance import test_robot_link_acceptance as rla  # the steps' bodies, run here again
from hardware_host_rig import hc_identity, hc_room
from robot_link_sshd import (
    RLS_SSHD_LAPTOP,
    RLS_SSHD_LIVE,
    RlsBench,
    RlsLogin,
    RlsReach,
    RlsSshd,
    rls_bench_of,
)
from sqlalchemy.ext.asyncio import AsyncEngine
from test_link_planning import TlpHosts, tlp_bound, tlp_hosts
from test_ssh_hosts import World

step1 = rla.test_step1_library_numbers_over_udp_land_on_their_part_and_the_row_reads_udp
step4 = rla.test_step4_udp_blocked_moves_to_ssh_then_back_to_udp_with_no_duplicate
step5 = rla.test_step5_a_recorded_run_is_pulled_interrupted_resumed_and_written_up_after_it

pytestmark = pytest.mark.skipif(
    not RLS_SSHD_LIVE, reason="opt-in: SOLUS_LIVE_SSHD=1 and /usr/sbin/sshd"
)


def _rlsd_ended(sshd: RlsSshd) -> None:
    sshd.close()
    assert not sshd.alive() and sshd.real_home_unchanged()


@pytest.fixture
async def rlsd_bench(
    hc_room: World, tlp_hosts: TlpHosts, tmp_path: Path, engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[RlsBench]:  # fmt: skip
    sshd = await asyncio.to_thread(RlsSshd.start, tmp_path)
    assert isinstance(sshd, RlsSshd)
    try:
        monkeypatch.setenv("SSH_AUTH_SOCK", str(sshd.auth_sock))  # the private agent alone
        login = RlsLogin(user=sshd.user, port=sshd.port, key=(sshd.key_type, sshd.host_key))
        reach = RlsReach(sshd.runner(), sshd.robot_home, sshd.fingerprint, sshd.pin,
                         RLS_SSHD_LAPTOP)  # fmt: skip
        async with rls_bench_of(hc_room, tlp_hosts, reach, engine, monkeypatch, login) as bench:
            yield bench
    finally:
        await asyncio.to_thread(_rlsd_ended, sshd)


async def test_sshd_step1_library_numbers_over_udp_through_real_ssh(rlsd_bench: RlsBench) -> None:
    await step1(rlsd_bench)


@pytest.mark.skip(
    reason="needs a ruling: through real sshd the robot's laptop is SSH_CONNECTION's client "
    "127.0.0.1, so no proxy can sit between the UDP ends without a rewritten port (a NAT the "
    "robot refuses, 6.B24) or root; UDP cannot be blocked here. Step 4 runs via the stand-in."
)
async def test_sshd_step4_udp_blocked_then_back_through_real_ssh(rlsd_bench: RlsBench) -> None:
    await step4(rlsd_bench)


async def test_sshd_step5_the_robots_recording_pulled_interrupted_and_resumed_through_real_ssh(
    rlsd_bench: RlsBench, engine: AsyncEngine, tmp_path: Path, tlp_bound: SimpleNamespace
) -> None:
    await step5(rlsd_bench, engine, tmp_path, tlp_bound)
