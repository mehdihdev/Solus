"""SOLUSDEV-330 P12-03: the private sshd fixture (test helper).

Always: the rendered config. Opt-in (`SOLUS_LIVE_SSHD=1` and `/usr/sbin/sshd`): a private sshd on
127.0.0.1 at a free port, as the current user, with throwaway keys and scratch homes under
tmp_path, reached through the TCP fault proxy by the product's own `livebench.remote`. The person's
real `~/.ssh` and `~/.solus` stay byte-for-byte unchanged; every process the fixture started is
ended by its own pid.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from livebench.deploy.ssh import HostTarget
from livebench.remote.host import RemoteHost
from relay_sshd import SSHD, RelaySshd, render_sshd_config
from tcp_fault_proxy import TcpFaultProxy

from livebench import remote

SSHD_LIVE = os.environ.get("SOLUS_LIVE_SSHD") == "1" and SSHD.is_file()
needs_sshd = pytest.mark.skipif(
    not SSHD_LIVE, reason="opt-in: SOLUS_LIVE_SSHD=1 and /usr/sbin/sshd"
)
HAS_TEST_BUILD = importlib.util.find_spec("relay_test_build") is not None
SSHD_BRAIN = "5d0c3b7a-1e2f-4a6b-9c8d-7e6f5a4b3c2d"


def _sshd_settings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip() and not line.startswith("#")]


def _render_sshd(tmp_path: Path, **change: object) -> str:
    values: dict[str, object] = {
        "port": 2222,
        "host_key": tmp_path / "sshd" / "host_ed25519",
        "pid_file": tmp_path / "sshd" / "sshd.pid",
        "authorized_keys": tmp_path / "sshd" / "authorized_keys",
        "user": "robotuser",
        "robot_home": tmp_path / "robot_home",
    }
    return render_sshd_config(**{**values, **change})  # type: ignore[arg-type]


def test_the_rendered_config_holds_exactly_the_lines_and_no_include(tmp_path: Path) -> None:
    lines = _sshd_settings(_render_sshd(tmp_path))
    assert sorted(lines) == sorted(
        [
            "ListenAddress 127.0.0.1",
            "Port 2222",
            f"HostKey {tmp_path}/sshd/host_ed25519",
            f"PidFile {tmp_path}/sshd/sshd.pid",
            f"AuthorizedKeysFile {tmp_path}/sshd/authorized_keys",
            "AllowUsers robotuser",
            "PasswordAuthentication no",
            "KbdInteractiveAuthentication no",
            "UsePAM no",
            "PermitUserRC no",
            "PermitUserEnvironment no",
            "StrictModes no",
            "AllowTcpForwarding no",
            "X11Forwarding no",
            f"SetEnv HOME={tmp_path}/robot_home",
        ]
    )
    assert not [line for line in lines if line.split()[0].lower() == "include"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("host_key", Path("relative/host_key")),
        ("authorized_keys", Path("/tmp/with space/keys")),
        ("robot_home", Path("/tmp/new\nline")),
        ("pid_file", Path("/tmp/%h/pid")),
        ("user", "Root User"),
        ("user", "-oProxyCommand"),
        ("port", 0),
        ("port", 70000),
    ],
)
def test_a_value_that_could_change_the_config_is_refused(
    tmp_path: Path, field: str, value: object
) -> None:
    with pytest.raises(ValueError):
        _render_sshd(tmp_path, **{field: value})


# --------------------------------------------------------------------------- opt-in, live


@pytest.fixture
def sshd_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RelaySshd]:
    made = RelaySshd.start(tmp_path)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(made.auth_sock))  # the runner's agent, nothing else
    try:
        yield made
    finally:
        made.close()


def _sshd_target(rig: RelaySshd, port: int) -> dict[str, object]:
    return {"brain_id": SSHD_BRAIN, "host": "127.0.0.1", "user": rig.user, "port": port}


def _sshd_finished(rig: RelaySshd) -> None:
    ended = rig.close()
    assert len(ended) >= 2  # the sshd and the ssh-agent at least
    assert not rig.alive()  # no process of the fixture remains (by pid)
    assert rig.real_home_unchanged()  # the real ~/.ssh and ~/.solus, byte for byte


@needs_sshd
def test_live_probe_goes_through_the_proxy_with_the_pinned_key(sshd_rig: RelaySshd) -> None:
    sshd_rig.pin(SSHD_BRAIN)
    with TcpFaultProxy(sshd_rig.port) as proxy:
        target = _sshd_target(sshd_rig, proxy.port)
        with pytest.raises(remote.HostError):  # a wrong recorded fingerprint: no ssh call at all
            remote.probe(target, "SHA256:" + "A" * 43, home=sshd_rig.laptop_home)
        assert proxy.log == ()
        remote.probe(target, sshd_rig.fingerprint, home=sshd_rig.laptop_home)
        assert proxy.forwarded("up") > 0 and proxy.forwarded("down") > 0
    _sshd_finished(sshd_rig)


@needs_sshd
@pytest.mark.skipif(not HAS_TEST_BUILD, reason="needs P12-02's livebench/tests/relay_test_build.py")
def test_live_remote_host_runs_the_test_relay_and_lists_the_one_fake_port(
    sshd_rig: RelaySshd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import relay_test_build as rtb

    master, slave = os.openpty()
    try:
        tree = rtb.fake_usb_tree(tmp_path / "robot_fs", os.ttyname(slave))
        build = rtb.test_agent(tree["sys"], tree["dev"], tree["proc"])
        rtb.use_test_build(monkeypatch, build)
        sshd_rig.pin(SSHD_BRAIN)
        with TcpFaultProxy(sshd_rig.port) as proxy:
            target = HostTarget(SSHD_BRAIN, "127.0.0.1", sshd_rig.user, proxy.port)
            made = RemoteHost(target, sshd_rig.fingerprint, home=sshd_rig.laptop_home)
            try:
                made.install_agent()
                names = [Path(d.identity.device).name for d in made.list_devices()]
            finally:
                made.close()
        assert names == ["ttyUSB9"]
        robot_agent = sshd_rig.robot_home / ".solus" / "agent" / f"{build.sha256}.pyz"
        assert robot_agent.is_file()
    finally:
        os.close(master)
        os.close(slave)
    _sshd_finished(sshd_rig)
