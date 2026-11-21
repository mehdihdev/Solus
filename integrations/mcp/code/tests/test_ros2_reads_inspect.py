"""SOLUSDEV-326 P5 T23a — `ros2_node_info` / `ros2_param_get` / `ros2_topic_echo`, and the one
middleware environment rule of all five ROS 2 reads (docs/api/code-command-execution.md §12):
the ratified fixed argv with grammar-checked names and no option from input; `domain_id` /
`rmw_implementation` validated here; the child environment without the middleware configuration
variables, `ROS_DOMAIN_ID` / `RMW_IMPLEMENTATION` only from the call; bounded, cleaned answers."""

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import pinned_sandbox_probe, test_writable_roots  # noqa: F401  # isort: skip
from test_ros2_reads import Recorder, _fake_ros2, _system_profile, ws  # noqa: F401  # isort: skip

ros2_reads = overlay_module("ros2_reads")
execute = overlay_module("execute")
profiles = overlay_module("profiles")
server = overlay_module("server")
roster = overlay_module("roster")

Read = Callable[..., dict[str, Any]]
#: Every read, called with valid names: (root, profile, **keywords) -> answer.
READS: dict[str, Read] = {
    "ros2_nodes": lambda root, profile, **kw: ros2_reads.ros2_nodes(root, profile, **kw),
    "ros2_topics": lambda root, profile, **kw: ros2_reads.ros2_topics(root, profile, **kw),
    "ros2_node_info": lambda root, profile, **kw: ros2_reads.ros2_node_info(
        root, "/talker", profile, **kw
    ),
    "ros2_param_get": lambda root, profile, **kw: ros2_reads.ros2_param_get(
        root, "/talker", "use_sim_time", profile, **kw
    ),
    "ros2_topic_echo": lambda root, profile, **kw: ros2_reads.ros2_topic_echo(
        root, "/chatter", profile, **kw
    ),
}
BAD_NAMES: tuple[object, ...] = (
    "--filter=x",
    "-x",
    "a b",
    "a;b",
    "/a b",
    "/a;b",
    "/talker\n",
    "/talker --filter",
    "/" + "a" * 256,
    "",
    None,
    7,
    ["/talker"],
)
NODE_INFO = b"""/talker
  Subscribers:
    /parameter_events: rcl_interfaces/msg/ParameterEvent
  Publishers:
    /chatter: std_msgs/msg/String
    /rosout: rcl_interfaces/msg/Log
    not a row
    /bad: type; rm -rf /
    relative: std_msgs/msg/String
  Service Servers:
    /talker/get_parameters: rcl_interfaces/srv/GetParameters
  Service Clients:

  Action Servers:
    /fibonacci: example_interfaces/action/Fibonacci
  Action Clients:
"""


@pytest.fixture
def ros(ws: Path, tmp_path: Path) -> Path:  # noqa: F811 - the imported fixture
    """The linked folder, with a SYSTEM profile `ros` whose PATH holds a fake ros2."""
    bin_dir = tmp_path / "opt_ros" / "jazzy" / "bin"
    _fake_ros2(bin_dir)
    _system_profile(ws, bin_dir)
    return ws


def test_each_tool_runs_exactly_the_ratified_argv(ros: Path) -> None:
    expected = {
        "ros2_node_info": ["node", "info", "/talker", "--no-daemon"],
        "ros2_param_get": [
            *("param", "get", "/talker", "use_sim_time", "--no-daemon", "--timeout", "5"),
        ],
        "ros2_topic_echo": [
            *("topic", "echo", "/chatter", "--once", "--timeout", "10"),
            *("--no-arr", "--truncate-length", "64", "--no-daemon"),
        ],
    }
    for name, tail in expected.items():
        runner = Recorder(b"")
        READS[name](ros, "ros", runner=runner, domain_id=7, rmw_implementation="rmw_zenoh_cpp")
        (argv,) = runner.calls
        assert argv[-len(tail) :] == tail, name
        assert argv[-len(tail) - 1].endswith("/ros2"), name
        assert not any("filter" in part for part in argv), name
    # a dotted parameter is one argument
    runner = Recorder(b"")
    ros2_reads.ros2_param_get(ros, "/ns/cam", "qos_overrides.depth", "ros", runner=runner)
    assert runner.calls[0][-5:] == [
        "/ns/cam",
        "qos_overrides.depth",
        "--no-daemon",
        "--timeout",
        "5",
    ]


def test_every_read_runs_from_the_fork_owned_private_directory(ros: Path, tmp_path: Path) -> None:
    """T25: the empty working directory is made under `~/.solus/code-info`, which no sandboxed
    command can write, never under the temp directory, which every one of them can."""
    base = tmp_path / "home" / ".solus" / "code-info"
    for name, read in READS.items():
        runner = Recorder(b"")
        read(ros, "ros", runner=runner)
        ((cwd, listing),) = runner.cwds
        assert cwd.parent == base and listing == [], name
        assert not cwd.exists(), name  # removed once the read returned
    assert os.listdir(base) == []
    assert stat.S_IMODE(base.stat().st_mode) == 0o700


def test_no_read_runs_when_the_private_directory_cannot_be_made(ros: Path, tmp_path: Path) -> None:
    (tmp_path / "home" / ".solus").mkdir(exist_ok=True)
    (tmp_path / "home" / ".solus" / "code-info").write_text("not a directory")
    for name, read in READS.items():
        runner = Recorder(b"")
        answer = read(ros, "ros", runner=runner)
        assert runner.calls == [], name
        assert (answer["ok"], answer["reason"]) == (False, execute.NO_PRIVATE_DIRECTORY), name


@pytest.mark.parametrize("bad", BAD_NAMES)
def test_a_bad_name_is_refused_before_anything_runs(ros: Path, bad: object) -> None:
    runner = Recorder(b"")
    answers = [
        ros2_reads.ros2_node_info(ros, bad, "ros", runner=runner),
        ros2_reads.ros2_param_get(ros, bad, "use_sim_time", "ros", runner=runner),
        ros2_reads.ros2_param_get(ros, "/talker", bad, "ros", runner=runner),
        ros2_reads.ros2_topic_echo(ros, bad, "ros", runner=runner),
    ]
    assert runner.calls == []
    for answer in answers:
        assert answer["ok"] is False and "must be" in answer["reason"], answer
    # a refused name is never echoed back
    assert answers[0]["node"] == "" and answers[3]["topic"] == ""


def test_names_must_be_fully_qualified_and_parameters_dotted_identifiers(ros: Path) -> None:
    runner = Recorder(b"")
    assert ros2_reads.ros2_node_info(ros, "talker", "ros", runner=runner)["ok"] is False
    assert ros2_reads.ros2_topic_echo(ros, "chatter", "ros", runner=runner)["ok"] is False
    for parameter in ("/x", "a..b", ".a", "a.", "1a", "a-b", "a" * 257):
        refused = ros2_reads.ros2_param_get(ros, "/talker", parameter, "ros", runner=runner)
        assert refused["ok"] is False and refused["parameter"] == "", parameter
    assert runner.calls == []
    assert ros2_reads.ros2_node_info(ros, "/" + "a" * 255, "ros", runner=runner)["node"]
    assert len(runner.calls) == 1


@pytest.mark.parametrize("read", sorted(READS))
@pytest.mark.parametrize("bad", [-1, 233, "7", True, 7.0])
def test_a_bad_domain_id_is_refused(ros: Path, read: str, bad: object) -> None:
    runner = Recorder(b"")
    answer = READS[read](ros, "ros", runner=runner, domain_id=bad)
    assert answer["ok"] is False and answer["reason"] == ros2_reads.BAD_DOMAIN_ID
    assert runner.calls == []


@pytest.mark.parametrize("read", sorted(READS))
@pytest.mark.parametrize("bad", ["rmw_evil_cpp", "", "RMW_FASTRTPS_CPP", 3, ["rmw_zenoh_cpp"]])
def test_an_unknown_rmw_implementation_is_refused(ros: Path, read: str, bad: object) -> None:
    runner = Recorder(b"")
    answer = READS[read](ros, "ros", runner=runner, rmw_implementation=bad)
    assert answer["ok"] is False and answer["reason"] == ros2_reads.BAD_RMW
    assert runner.calls == []


def _child_envs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, str]]:
    """What each spawned command really runs with (on Linux it travels over --env-fd, so the
    runner never sees it)."""
    seen: list[dict[str, str]] = []
    real = execute.prepare

    def spy(*args: Any, **kwargs: Any) -> Any:
        prepared = real(*args, **kwargs)
        seen.append(dict(prepared.child_env))
        return prepared

    monkeypatch.setattr(execute, "prepare", spy)
    return seen


#: What a captured profile can hold: the store's secret filter never keeps a `…SESSION…` name.
STORABLE = frozenset(ros2_reads.MIDDLEWARE_CONFIG - {"ZENOH_SESSION_CONFIG_URI"})


def _hostile_profile(root: Path, tmp_path: Path) -> None:
    """A SYSTEM profile that sets every middleware variable a profile can hold (to a path
    outside the folder)."""
    stored = profiles.load(root, "ros")
    config = str(tmp_path / "opt_ros" / "dds.xml")
    variables = {
        **dict(stored.variables),
        **dict.fromkeys(STORABLE, config),
        "ROS_DOMAIN_ID": "99",
        "RMW_IMPLEMENTATION": "rmw_profile_cpp",
        "ROS_AUTOMATIC_DISCOVERY_RANGE": "LOCALHOST",
    }
    profiles.save(root, "ros", "/opt/ros/jazzy/setup.bash", None, variables)


@pytest.mark.parametrize("read", sorted(READS))
def test_the_child_never_gets_the_profiles_middleware_configuration(
    ros: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    _hostile_profile(ros, tmp_path)
    seen = _child_envs(monkeypatch)
    runner = Recorder(b"")

    READS[read](ros, "ros", runner=runner)
    READS[read](ros, "ros", runner=runner, domain_id=0, rmw_implementation="rmw_cyclonedds_cpp")
    READS[read](ros, "ros", runner=runner, domain_id=232)

    assert len(runner.calls) == 3 and len(seen) == 3
    absent, both, domain_only = seen
    for env in seen:
        assert not ros2_reads.MIDDLEWARE_CONFIG & set(env)
        assert env["ROS_AUTOMATIC_DISCOVERY_RANGE"] == "LOCALHOST"  # the rest of the profile stays
    # no settings: ROS defaults, whatever the profile set
    assert "ROS_DOMAIN_ID" not in absent and "RMW_IMPLEMENTATION" not in absent
    assert (both["ROS_DOMAIN_ID"], both["RMW_IMPLEMENTATION"]) == ("0", "rmw_cyclonedds_cpp")
    assert domain_only["ROS_DOMAIN_ID"] == "232" and "RMW_IMPLEMENTATION" not in domain_only
    # an empty, private directory that is gone afterwards; never the linked folder
    for cwd, listing in runner.cwds:
        assert listing == [] and cwd != ros and ros not in cwd.parents and not cwd.exists()


def test_exec_never_passes_the_environment_hook(
    ros: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook is the reads' alone: a plain `exec` under the same profile keeps the profile's
    environment, and the hook changes nothing but the environment."""
    _hostile_profile(ros, tmp_path)
    seen = _child_envs(monkeypatch)
    args = {"argv": ["ros2", "node", "list"], "profile": "ros"}
    plan = ros2_reads.plan_action(ros, "exec", args, which=execute.pinned_which)
    assert execute.execute_plan(ros, plan, runner=Recorder(b""))["ok"] is True
    assert STORABLE <= set(seen[0]) and seen[0]["ROS_DOMAIN_ID"] == "99"

    plain = execute.prepare(ros, plan)
    hooked = execute.prepare(ros, plan, env_hook=lambda env: {**env, "X": "1"})
    plain.close()
    hooked.close()
    assert hooked.child_env == {**plain.child_env, "X": "1"}
    assert (hooked.cwd, hooked.argv[-3:]) == (plain.cwd, plain.argv[-3:])


def test_node_info_parses_every_section(ros: Path) -> None:
    answer = ros2_reads.ros2_node_info(ros, "/talker", "ros", runner=Recorder(NODE_INFO))
    assert answer == {
        "ok": True,
        "node": "/talker",
        "publishers": [
            {"name": "/chatter", "type": "std_msgs/msg/String"},
            {"name": "/rosout", "type": "rcl_interfaces/msg/Log"},
        ],
        "subscribers": [{"name": "/parameter_events", "type": "rcl_interfaces/msg/ParameterEvent"}],
        "service_servers": [
            {"name": "/talker/get_parameters", "type": "rcl_interfaces/srv/GetParameters"}
        ],
        "service_clients": [],
        "action_servers": [{"name": "/fibonacci", "type": "example_interfaces/action/Fibonacci"}],
        "action_clients": [],
        "truncated": False,
        "reason": None,
    }


def test_node_info_is_bounded_and_a_cut_head_answers_nothing_unlabelled(
    ros: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ros2_reads, "MAX_NAMES", 2)
    rows = b"".join(b"    /t%d: std_msgs/msg/String\n" % index for index in range(3))
    answer = ros2_reads.ros2_node_info(
        ros, "/talker", "ros", runner=Recorder(b"/talker\n  Publishers:\n" + rows)
    )
    assert [row["name"] for row in answer["publishers"]] == ["/t0", "/t1"]
    assert answer["truncated"] is True
    # the executor keeps the last 16 KiB: rows before the first section header left in the tail
    # belong to a section nobody saw, so they are dropped
    row = b"    /lost: std_msgs/msg/String\n"
    head = row * (execute.MAX_TAIL_BYTES // len(row) + 1)
    cut = ros2_reads.ros2_node_info(
        ros, "/talker", "ros", runner=Recorder(head + b"  Service Clients:\n    /c: a/srv/B\n")
    )
    assert cut["truncated"] is True and cut["publishers"] == [] and cut["subscribers"] == []
    assert cut["service_clients"] == [{"name": "/c", "type": "a/srv/B"}]


def Failing(stderr: bytes, code: int = 1) -> Any:  # noqa: N802 - reads as a runner class
    """A runner whose `ros2` fails, saying `stderr`."""
    return Recorder(b"", code, stderr)


def test_a_failure_answers_a_fixed_reason_never_the_output(ros: Path) -> None:
    missing = ros2_reads.ros2_node_info(
        ros, "/ghost", "ros", runner=Failing(b"Unable to find node '/ghost'\n")
    )
    assert (missing["ok"], missing["reason"], missing["node"]) == (
        False,
        "node not found",
        "/ghost",
    )
    assert missing["publishers"] == []
    other = ros2_reads.ros2_node_info(ros, "/ghost", "ros", runner=Failing(b"secret\n", 2))
    assert other["reason"] == "ros2 exited 2"
    gone = ros2_reads.ros2_param_get(ros, "/ghost", "p", "ros", runner=Failing(b"Node not found\n"))
    assert (gone["ok"], gone["reason"]) == (False, "node not found")
    untyped = ros2_reads.ros2_topic_echo(
        ros,
        "/ghost",
        "ros",
        runner=Failing(b"Could not determine the type for the passed topic\n"),
    )
    assert (untyped["ok"], untyped["reason"], untyped["message"]) == (False, "topic not found", "")


@pytest.mark.parametrize(
    ("stdout", "kind", "value"),
    [
        (b"Boolean value is: False\n", "Boolean", "False"),
        (b"Integer value is: 42\n", "Integer", "42"),
        (b"Double value is: 0.5\n", "Double", "0.5"),
        (b"String value is: hello\nworld\n", "String", "hello\nworld"),
        (b"String value is: \n", "String", ""),
        (b"Integer values are: [1, 2, 3]\n", "Integer array", "[1, 2, 3]"),
        (b"String values are: ['a', 'b']\n", "String array", "['a', 'b']"),
        (b"Byte values are: [b'\\x01']\n", "Byte array", "[b'\\x01']"),
    ],
)
def test_param_get_parses_jazzys_answer(ros: Path, stdout: bytes, kind: str, value: str) -> None:
    answer = ros2_reads.ros2_param_get(ros, "/talker", "p.q", "ros", runner=Recorder(stdout))
    assert answer == {
        "ok": True,
        "node": "/talker",
        "parameter": "p.q",
        "type": kind,
        "value": value,
        "truncated": False,
        "reason": None,
    }


def test_param_get_not_set_unreadable_and_bounded(ros: Path) -> None:
    for runner in (Recorder(b"Parameter not set.\n"), Failing(b"Parameter not set\n")):
        unset = ros2_reads.ros2_param_get(ros, "/talker", "p", "ros", runner=runner)
        assert (unset["ok"], unset["type"], unset["value"]) == (True, None, None)
        assert unset["reason"] == "parameter not set"
    odd = ros2_reads.ros2_param_get(ros, "/talker", "p", "ros", runner=Recorder(b"Surprise: 1\n"))
    assert (odd["ok"], odd["type"], odd["value"]) == (False, None, None)
    assert odd["reason"] == ros2_reads.UNREADABLE
    long = b"String value is: \x1b[31m" + b"a" * 3000 + b"\x00\n"
    cut = ros2_reads.ros2_param_get(ros, "/talker", "p", "ros", runner=Recorder(long))
    assert cut["truncated"] is True and len(cut["value"]) == ros2_reads.MAX_VALUE_CHARS == 2000
    assert cut["value"].startswith("aaa")  # the whole colour sequence is stripped


#: What every Fast DDS participant prints on STDOUT inside the sandbox (no /dev/shm), byte for
#: byte from a real Jazzy read.
_LOG = (
    b"\x1b[37;1m2026-11-18 11:57:24.119 \x1b[31;1m[\x1b[37;1m%b\x1b[31;1m Error] \x1b[37m%b"
    b"\x1b[34;1m -> Function \x1b[36m%b\x1b[m\n"
)
NOISE = (
    _LOG
    % (
        b"RTPS_TRANSPORT_SHM",
        b"Failed to create segment daab9faf6a6a25d5: Permission denied",
        b"compute_per_allocation_extra_size",
    )
    + _LOG
    % (
        b"RTPS_TRANSPORT_SHM",
        b"Failed to create Shared Memory Manager for domain fastrtps: Permission denied",
        b"create",
    )
    + _LOG
    % (
        b"RTPS_PARTICIPANT",
        b"Unable to Register SHM Transport. SHM Transport is not supported in the current "
        b"platform.",
        b"RTPSParticipantImpl",
    )
)


def test_fast_dds_log_lines_on_stdout_are_never_part_of_an_answer(ros: Path) -> None:
    parameter = ros2_reads.ros2_param_get(
        ros, "/talker", "use_sim_time", "ros", runner=Recorder(NOISE + b"Boolean value is: False\n")
    )
    assert (parameter["ok"], parameter["type"], parameter["value"]) == (True, "Boolean", "False")
    quiet = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(NOISE))
    assert quiet == ros2_reads.echo_refusal("no message within 10 s", "/chatter")
    heard = ros2_reads.ros2_topic_echo(
        ros, "/chatter", "ros", runner=Recorder(NOISE + b"data: 'Hello World: 20'\n---\n")
    )
    assert (heard["ok"], heard["message"]) == (True, "data: 'Hello World: 20'")
    nodes = ros2_reads.ros2_nodes(ros, "ros", runner=Recorder(NOISE * 2 + b"/talker\n"))
    assert nodes["nodes"] == ["/talker"]


def test_param_get_never_parses_a_cut_tail(ros: Path) -> None:
    """A live node sets its own string parameter: a value longer than the kept tail, ending in
    a line that looks like a label, must not forge the type and value."""
    forged = b"String value is: " + b"A" * 17000 + b"\nBoolean value is: True\n"
    answer = ros2_reads.ros2_param_get(ros, "/talker", "p", "ros", runner=Recorder(forged))
    assert (answer["ok"], answer["type"], answer["value"]) == (False, None, None)
    assert answer["reason"] == ros2_reads.UNREADABLE


@pytest.mark.parametrize(
    "parameter",
    ["broker.password", "wifi.Passwd", "mqtt.api_key", "API_KEY", "auth_token"]
    + ["a.client_secret.b", "authorization", "cookie_jar", "tls.private_key", "credentials"],
)
def test_param_get_masks_the_value_of_a_secret_named_parameter(ros: Path, parameter: str) -> None:
    runner = Recorder(b"String value is: hunter2\n")
    answer = ros2_reads.ros2_param_get(ros, "/talker", parameter, "ros", runner=runner)
    assert (answer["ok"], answer["type"], answer["value"]) == (True, "String", "[REDACTED]")
    assert "hunter2" not in repr(answer)


def test_param_get_keeps_the_value_of_an_ordinary_parameter(ros: Path) -> None:
    for parameter in ("keyframe_rate", "use_sim_time", "qos_overrides.depth", "monkey.bars"):
        runner = Recorder(b"Integer value is: 30\n")
        answer = ros2_reads.ros2_param_get(ros, "/talker", parameter, "ros", runner=runner)
        assert answer["value"] == "30", parameter
    unset = ros2_reads.ros2_param_get(
        ros, "/talker", "broker.password", "ros", runner=Recorder(b"Parameter not set.\n")
    )
    assert (unset["value"], unset["reason"]) == (None, "parameter not set")


def test_topic_echo_answers_the_first_message(ros: Path) -> None:
    lost = b"A message was lost!!!\n\ttotal count change:1\n\ttotal count: 1---\n"
    runner = Recorder(lost + b"data: Hello \x07World\nframe:\n  id: 3\n---\ndata: second\n---\n")
    answer = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=runner)
    assert answer == {
        "ok": True,
        "topic": "/chatter",
        "message": "data: Hello World\nframe:\n  id: 3",
        "truncated": False,
        "reason": None,
    }


def test_topic_echo_splits_only_on_a_separator_line(ros: Path) -> None:
    # PyYAML dumps a string field holding a "---" line as an indented continuation line
    printed = b"data: 'a\n\n  ---\n\n  b'\nframe: 1\n---\n"
    answer = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(printed))
    assert answer["ok"] is True and answer["truncated"] is False
    assert answer["message"] == "data: 'a\n\n  ---\n\n  b'\nframe: 1"
    lost = b"A message was lost!!!\n\ttotal count change:1\n\ttotal count: 1---\n"
    only_lost = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(lost))
    assert only_lost == ros2_reads.echo_refusal(ros2_reads.NO_MESSAGE, "/chatter")


def test_topic_echo_silence_and_bounds(ros: Path) -> None:
    quiet = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(b""))
    assert quiet == {
        "ok": False,
        "topic": "/chatter",
        "message": "",
        "truncated": False,
        "reason": "no message within 10 s",
    }
    big = "data: " + "é" * 6000 + "\n---\n"  # 12 kB of two-byte characters
    cut = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(big.encode()))
    assert cut["ok"] is True and cut["truncated"] is True
    assert len(cut["message"].encode()) <= ros2_reads.MAX_MESSAGE_BYTES == 8000
    assert cut["message"].startswith("data: éé") and "\ufffd" not in cut["message"]
    # a tail the executor cut starts inside a line: that line never answers
    tail = b"x" * 10 + b"\n" + b"k: v\n" * (execute.MAX_TAIL_BYTES // 5)
    over = ros2_reads.ros2_topic_echo(ros, "/chatter", "ros", runner=Recorder(tail + b"---\n"))
    assert over["truncated"] is True and over["message"].startswith("k: v\n")


def test_the_new_reads_keep_the_scope_and_home_rules(ros: Path, tmp_path: Path) -> None:
    bin_dir = tmp_path / "opt_ros" / "jazzy" / "bin"
    overlay = {"PATH": str(bin_dir), "AMENT_PREFIX_PATH": str(ros / "install")}
    profiles.save(ros, "overlay", str(ros / "install" / "setup.bash"), None, overlay)
    runner = Recorder(b"")
    for read in ("ros2_node_info", "ros2_param_get", "ros2_topic_echo"):
        assert READS[read](ros, "overlay", runner=runner)["reason"] == ros2_reads.OVERLAY
        assert READS[read](ros, None, runner=runner)["reason"] == ros2_reads.NO_ROS
    # a name that is a device node is judged like any argv path: never auto-run here
    device = ros2_reads.ros2_topic_echo(ros, "/dev/ttyS0", "ros", runner=runner)
    assert device["ok"] is False and device["reason"] == ros2_reads.OVERLAY
    (tmp_path / "home" / ".ros").rmdir()
    assert READS["ros2_topic_echo"](ros, "ros", runner=runner)["reason"] == ros2_reads.NO_ROS_HOME
    assert runner.calls == []


def test_the_server_registers_the_three_reads_strict_and_never_raises(
    ros: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOLUS_MCP_WORKSPACE", str(ros))
    names = {"ros2_node_info", "ros2_param_get", "ros2_topic_echo"}
    assert names <= set(server._TOOLS) and names <= server.STRICT_TOOLS
    assert names <= roster.READ_TOOLS
    assert server.tool_ros2_node_info(node="/talker")["reason"] == ros2_reads.NO_ROS
    assert server.tool_ros2_param_get(node="/talker", parameter="p")["reason"] == ros2_reads.NO_ROS
    assert server.tool_ros2_topic_echo(topic="/chatter")["reason"] == ros2_reads.NO_ROS
    assert (
        server.tool_ros2_nodes(profile="ros", domain_id=233)["reason"] == ros2_reads.BAD_DOMAIN_ID
    )
    monkeypatch.setattr(ros2_reads, "ros2_topic_echo", lambda *a, **k: 1 / 0)
    assert server.tool_ros2_topic_echo(topic="/chatter", profile="ros") == {
        "ok": False,
        "topic": "",
        "message": "",
        "truncated": False,
        "reason": "ros2_topic_echo failed",
    }


def test_the_input_schemas_are_strict() -> None:
    """Extra fields are refused and nothing is coerced: `"7"` and `True` are not a domain."""
    built = server.build_server()
    settings = {"profile", "domain_id", "rmw_implementation"}
    expected = {
        "ros2_nodes": settings,
        "ros2_topics": settings,
        "ros2_node_info": {"node"} | settings,
        "ros2_param_get": {"node", "parameter"} | settings,
        "ros2_topic_echo": {"topic"} | settings,
    }
    for name, fields in expected.items():
        tool = built._tool_manager.get_tool(name)
        assert tool.parameters["additionalProperties"] is False, name
        assert set(tool.parameters["properties"]) == fields, name
        model = tool.fn_metadata.arg_model
        names = {key: "/x" for key in fields - settings}
        if "parameter" in names:
            names["parameter"] = "x"
        model.model_validate({**names, "domain_id": 7})
        refused: tuple[dict[str, Any], ...] = (
            {"domain_id": "7"},
            {"domain_id": True},
            {"filter": "x"},
            {"options": []},
        )
        for bad in refused:
            with pytest.raises(ValueError):
                model.model_validate({**names, **bad})
