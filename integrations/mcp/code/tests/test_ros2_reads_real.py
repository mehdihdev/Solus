"""SOLUSDEV-326 P5 T23a — the middleware environment rule against the REAL `ros2` (Jazzy, Fast
DDS), skipped unless /opt/ros/jazzy and ~/.ros exist.

A planted Fast DDS profiles file registers a FileConsumer log at a sentinel path inside the
linked folder: loading the file creates the sentinel. The read never loads it, neither from its
working directory nor through `FASTRTPS_DEFAULT_PROFILES_FILE`; two controls prove the same file
creates the sentinel both ways when `ros2` is run without the rule.

Everything stays on this machine: domain 231, `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`, one
`ros2 topic list --no-daemon` per run. No device is opened."""

import os
import socketserver
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip

ros2_reads = overlay_module("ros2_reads")
execute = overlay_module("execute")
profiles = overlay_module("profiles")

ROS_SETUP = Path("/opt/ros/jazzy/setup.bash")
DOMAIN = 231
LOCAL = {"ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST"}
PROFILES_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<dds xmlns="http://www.eprosima.com/XMLSchemas/fastRTPS_Profiles">
  <log>
    <use_default>false</use_default>
    <consumer>
      <class>FileConsumer</class>
      <property><name>filename</name><value>{sentinel}</value></property>
      <property><name>append</name><value>false</value></property>
    </consumer>
  </log>
</dds>
"""

pytestmark = [
    pytest.mark.real_sandbox,
    pytest.mark.skipif(
        not (ROS_SETUP.is_file() and (Path.home() / ".ros").is_dir()),
        reason="needs /opt/ros/jazzy and ~/.ros",
    ),
]


def _ros_environment(home: Path) -> dict[str, str]:
    """What sourcing the system setup file exports, from a clean environment."""
    base = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    script = 'source "$1" && env -0'
    out = subprocess.run(  # noqa: S603 - fixed argv
        ["/bin/bash", "--noprofile", "--norc", "-c", script, "capture", str(ROS_SETUP)],
        env=base,
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    env = profiles.parse_env0(out) or {}
    return {name: value for name, value in env.items() if profiles.allowed_variable(name)}


def _control(ros_env: dict[str, str], home: Path, cwd: Path, extra: dict[str, str]) -> None:
    """The same listing WITHOUT the rule: plain `ros2`, same localhost-only domain."""
    env = {**ros_env, **LOCAL, "HOME": str(home), "ROS_DOMAIN_ID": str(DOMAIN), **extra}
    subprocess.run(  # noqa: S603 - fixed argv, the system ros2
        ["/opt/ros/jazzy/bin/ros2", *ros2_reads.TOPIC_ARGV[1:]],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        timeout=60,
    )


def test_the_read_never_loads_a_planted_fast_dds_profiles_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    home = tmp_path / "home"
    (home / ".ros").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    sentinel = ws / "fastdds-sentinel.log"
    planted = ws / "DEFAULT_FASTRTPS_PROFILES.xml"
    planted.write_text(PROFILES_XML.format(sentinel=sentinel))
    # the same file outside the folder: a profile naming it is still SYSTEM scope, so the read
    # really runs and only the environment rule stands between `ros2` and the file
    outside = tmp_path / "elsewhere" / "profiles.xml"
    outside.parent.mkdir()
    outside.write_text(planted.read_text())
    ros_env = _ros_environment(home)
    for name, path in (("planted", planted), ("outside", outside)):
        variables = {**ros_env, **LOCAL, "FASTRTPS_DEFAULT_PROFILES_FILE": str(path)}
        profiles.save(ws, name, str(ROS_SETUP), None, variables)
    seen: list[dict[str, str]] = []
    real = execute.prepare

    def spy(*args: Any, **kwargs: Any) -> Any:
        prepared = real(*args, **kwargs)
        if not isinstance(prepared, str):
            seen.append(dict(prepared.child_env))
        return prepared

    monkeypatch.setattr(execute, "prepare", spy)

    in_folder = ros2_reads.ros2_topics(ws, "planted", domain_id=DOMAIN)
    ran = ros2_reads.ros2_topics(ws, "outside", domain_id=DOMAIN)

    # a profile whose configuration file is project content never runs ungated at all
    assert in_folder == ros2_reads.read_refusal("topics", ros2_reads.OVERLAY)
    # the other one ran the real ros2, in domain 231, without the variable
    assert ran["ok"] is True, ran
    assert {"name": "/rosout", "type": "rcl_interfaces/msg/Log"} in ran["topics"]
    assert not sentinel.exists()
    (child,) = seen
    assert "FASTRTPS_DEFAULT_PROFILES_FILE" not in child
    assert (child["ROS_DOMAIN_ID"], child["ROS_AUTOMATIC_DISCOVERY_RANGE"]) == ("231", "LOCALHOST")

    # controls: without the rule the very same file creates the sentinel, from the working
    # directory and through the variable
    _control(ros_env, home, ws, {})
    assert sentinel.exists(), "control: Fast DDS did not load the file from the cwd"
    sentinel.unlink()
    neutral = tmp_path / "neutral"
    neutral.mkdir()
    _control(ros_env, home, neutral, {"FASTRTPS_DEFAULT_PROFILES_FILE": str(outside)})
    assert sentinel.exists(), "control: Fast DDS did not load the file the variable names"
    assert os.listdir(neutral) == []


#: Where a ROS 2 daemon of domain 231 listens for XML-RPC: 11511 + the domain.
DAEMON_PORT = 11511 + DOMAIN


def _ros_daemons() -> set[int]:
    """The pids running the ROS 2 daemon program (`_ros2_daemon`). /proc only. Matched by an
    argv element, not a substring: a parallel worker's stand-in process, named
    `solus-ros2-daemon-…` (test_ros2_reads.py), is no daemon."""
    found: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if any(os.path.basename(arg) == b"_ros2_daemon" for arg in argv):
            found.add(int(entry.name))
    return found


def test_no_read_asks_or_starts_a_ros_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T25: all five pass `--no-daemon`. A listener where domain 231's daemon would answer makes
    a `ros2` that asks one find it "running" and send it a request: none arrives, and no daemon
    process is left behind. (Seen failing for the echo before it gained `--no-daemon`.)"""
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    home = tmp_path / "home"
    (home / ".ros").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    profiles.save(ws, "ros", str(ROS_SETUP), None, {**_ros_environment(home), **LOCAL})
    requests: list[bytes] = []

    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(2)
            try:
                requests.append(self.request.recv(4096))
            except OSError:
                requests.append(b"")

    before = _ros_daemons()
    try:
        listener = socketserver.ThreadingTCPServer(("127.0.0.1", DAEMON_PORT), Handler)
    except OSError:
        pytest.skip(f"127.0.0.1:{DAEMON_PORT} is taken (a ROS daemon of domain {DOMAIN}?)")
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    try:
        settings: dict[str, Any] = {"domain_id": DOMAIN}
        answers = {
            "nodes": ros2_reads.ros2_nodes(ws, "ros", **settings),
            "topics": ros2_reads.ros2_topics(ws, "ros", **settings),
            "info": ros2_reads.ros2_node_info(ws, "/t25_absent", "ros", **settings),
            "param": ros2_reads.ros2_param_get(
                ws, "/t25_absent", "use_sim_time", "ros", **settings
            ),
            "echo": ros2_reads.ros2_topic_echo(ws, "/t25_absent", "ros", **settings),
        }
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=5)

    # each one really ran the real ros2 (a refusal before spawn would prove nothing)
    assert answers["nodes"]["ok"] and answers["topics"]["ok"], answers
    assert answers["info"]["reason"] == ros2_reads.NO_NODE, answers
    assert answers["param"]["reason"] in (ros2_reads.NO_NODE, "ros2 exited 1"), answers
    assert answers["echo"]["reason"] in ("topic not found", ros2_reads.NO_MESSAGE), answers
    assert requests == []
    assert _ros_daemons() - before == set()
    assert os.listdir(home / ".solus" / "code-info") == []


TALKER = Path("/opt/ros/jazzy/lib/demo_nodes_cpp/talker")


@pytest.mark.skipif(not TALKER.is_file(), reason="needs demo_nodes_cpp")
def test_a_parameter_and_a_message_are_read_from_a_real_talker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sandbox denies /dev/shm, so every Fast DDS participant of a read prints coloured
    `[RTPS_TRANSPORT_SHM Error]` log lines on STDOUT before the answer: the answer is still
    read, and the log lines are never taken for a message."""
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    home = tmp_path / "home"
    (home / ".ros").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    ros_env = _ros_environment(home)
    profiles.save(ws, "ros", str(ROS_SETUP), None, {**ros_env, **LOCAL})
    talker_env = {**ros_env, **LOCAL, "HOME": str(home), "ROS_DOMAIN_ID": str(DOMAIN)}
    talker = subprocess.Popen(  # noqa: S603 - fixed argv, the system demo node
        [str(TALKER)],
        cwd=tmp_path,
        env=talker_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(10):  # discovery of a node that has just started
            if "/talker" in ros2_reads.ros2_nodes(ws, "ros", domain_id=DOMAIN)["nodes"]:
                break
        parameter = ros2_reads.ros2_param_get(
            ws, "/talker", "use_sim_time", "ros", domain_id=DOMAIN
        )
        heard = ros2_reads.ros2_topic_echo(ws, "/chatter", "ros", domain_id=DOMAIN)
        silent = ros2_reads.ros2_topic_echo(ws, "/parameter_events", "ros", domain_id=DOMAIN)
    finally:
        talker.terminate()
        talker.wait(timeout=10)

    assert parameter == {
        "ok": True,
        "node": "/talker",
        "parameter": "use_sim_time",
        "type": "Boolean",
        "value": "False",
        "truncated": False,
        "reason": None,
    }
    assert heard["ok"] is True, heard
    assert heard["message"].startswith("data: 'Hello World: ") and "\n" not in heard["message"]
    assert silent == ros2_reads.echo_refusal(ros2_reads.NO_MESSAGE, "/parameter_events")
