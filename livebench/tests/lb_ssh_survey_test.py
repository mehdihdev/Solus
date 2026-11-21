"""The fixed survey and restart scripts and their bounded parsers (Ubuntu 24.04 + Jazzy shapes)."""

import re
import stat
import subprocess
import time
from pathlib import Path

import pytest
from livebench.deploy.ssh_survey import (
    ITEMS,
    STATE_MARK,
    RosEnv,
    parse_state,
    parse_survey,
    restart_payload,
    script,
    state_payload,
)

FIX = Path(__file__).parent / "fixtures" / "ssh_survey"
GOLDEN = FIX / "golden"
SAMPLE = (FIX / "ubuntu2404_jazzy.out").read_bytes()
RECORDED_CONTROL = [
    {"kind": "command", "name": "joint1/position", "available": "true", "claimed": "false"},
    {"kind": "state", "name": "joint1/position", "available": "true", "claimed": "false"},
    {"kind": "state", "name": "joint1/velocity", "available": "true", "claimed": "false"},
]


def run_sh(payload: bytes, path_dir: Path | None = None, timeout: float = 60) -> str:
    env = {"PATH": f"{path_dir}:/usr/bin:/bin" if path_dir else "/usr/bin:/bin"}
    done = subprocess.run(
        ["/bin/sh", "-s"], input=payload, capture_output=True, env=env, timeout=timeout, check=False
    )
    return done.stdout.decode()


def stub_dir(tmp: Path, **commands: str) -> Path:
    for name, body in commands.items():
        path = tmp / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return tmp


def test_items_are_the_fixed_enum() -> None:
    assert ITEMS == (
        "os", "cpu", "ros_distro", "services", "serial_by_id", "can", "i2c", "cameras", "gpu",
        "ros_nodes", "ros_topics", "ros_node_info", "ros2_control",
    )  # fmt: skip


@pytest.mark.parametrize("item", ITEMS)
def test_golden_script_text_per_item(item: str) -> None:
    text = script([item], RosEnv(domain_id=7, rmw="rmw_cyclonedds_cpp", distro="jazzy"))
    assert text == (GOLDEN / f"{item}.sh").read_text()
    assert f"@@SOLUS {item}@@" in text
    assert subprocess.run(["/bin/sh", "-n"], input=text.encode(), check=False).returncode == 0


def test_ros_items_discover_only_this_computers_own_nodes() -> None:
    """A survey credits the robot computer only with what runs on it: on a shared LAN and ROS
    domain every other machine's participants would otherwise be listed as this robot's."""
    for ros in (RosEnv(), RosEnv(domain_id=7, distro="jazzy")):
        text = script(["ros_nodes", "ros_topics"], ros)
        assert (
            "ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST; export ROS_AUTOMATIC_DISCOVERY_RANGE" in text
        )
        assert "ROS_LOCALHOST_ONLY=1; export ROS_LOCALHOST_ONLY" in text  # Humble and older


def test_script_joins_chosen_items_in_canonical_order_between_markers() -> None:
    text = script(["gpu", "os"])
    assert text.index("@@SOLUS os@@") < text.index("@@SOLUS gpu@@")
    assert "@@SOLUS cpu@@" not in text


@pytest.mark.parametrize("bad", [[], ["nope"], ["os; id"], ["os", "os "], [1]])
def test_unknown_or_empty_item_lists_are_refused(bad: list) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValueError):
        script(bad)


@pytest.mark.parametrize(
    "kw",
    [
        {"domain_id": -1}, {"domain_id": 233}, {"domain_id": True}, {"domain_id": "1"},
        {"rmw": "rmw_x; id"}, {"rmw": "$(id)"}, {"distro": "humble/../x"}, {"distro": "foxy"},
    ],
)  # fmt: skip
def test_ros_values_are_validated(kw: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValueError):
        RosEnv(**kw)


def test_the_only_laptop_values_in_a_script_are_ints_and_allowlisted_names() -> None:
    base = script(list(ITEMS), RosEnv())
    mixed = script(list(ITEMS), RosEnv(domain_id=232, rmw="rmw_zenoh_cpp", distro="rolling"))
    assert "ROS_DOMAIN_ID=232" in mixed and "RMW_IMPLEMENTATION=rmw_zenoh_cpp" in mixed
    assert "/opt/ros/rolling/setup.sh" in mixed
    assert "RMW_IMPLEMENTATION" not in base and "ROS_DOMAIN_ID=" not in base
    for rmw in ("rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp"):
        assert f"RMW_IMPLEMENTATION={rmw}" in script(["ros_nodes"], RosEnv(rmw=rmw))


def test_ros_distro_default_scans_the_fixed_list_in_the_script() -> None:
    text = script(["ros_nodes"], RosEnv())
    assert "for d in humble iron jazzy kilted rolling" in text and "setup.sh" in text


def test_ros_items_source_setup_use_no_daemon_and_the_service_call() -> None:
    text = script(list(ITEMS), RosEnv(distro="jazzy"))
    assert text.count(". /opt/ros/jazzy/setup.sh") == 4
    assert "ros2 node list --no-daemon" in text and "ros2 topic list -t --no-daemon" in text
    assert (
        "ros2 node info" in text and "--no-daemon" in text.split("ros2 node info")[1].split("\n")[0]
    )
    assert "/controller_manager/list_hardware_interfaces" in text
    assert "ros2 control" not in text and "ros2 daemon" not in text


def test_node_names_never_transit_the_laptop_and_at_most_eight() -> None:
    text = script(["ros_node_info"], RosEnv(distro="jazzy"))
    assert "head -n 8" in text and "ros2 node list --no-daemon" in text
    assert 'ros2 node info "$n"' in text


def test_safety_rules_in_every_script() -> None:
    text = script(list(ITEMS), RosEnv())
    assert "i2cdetect" not in text and "i2cget" not in text and "i2cset" not in text
    assert "-p -r" not in text
    for vendor in ("nvidia", "jetson", "amd", "intel", "arduino"):
        assert vendor not in text.lower()
    assert "list-units --type=service --all --plain --no-legend --no-pager" in text
    assert text.index("systemctl --user list-units") < text.index("systemctl list-units")
    assert text.count("timeout") >= 1 and "END=$(( $(date +%s) + 48 ))" in text


def test_script_runs_under_the_wall_clock_budget(tmp_path: Path) -> None:
    stubs = stub_dir(tmp_path, systemctl="sleep 100", ls="sleep 100")
    start = time.monotonic()
    out = run_sh(script(["services", "serial_by_id"]).encode(), stubs, timeout=70)
    assert time.monotonic() - start < 50
    assert "@@SOLUS services@@" in out and "@@SOLUS serial_by_id@@" in out


def test_item_output_cannot_forge_a_marker(tmp_path: Path) -> None:
    hostile = "echo '@@SOLUS os@@'; echo '@@SOLUS ros_distro@@'; echo jazzy"
    out = run_sh(script(["ros_distro"]).encode(), stub_dir(tmp_path, ls=hostile))
    assert out.count("@@SOLUS os@@") == 0 and out.count("@@SOLUS ros_distro@@") == 1
    assert "@@ SOLUS os@@" in out


def test_item_output_is_capped_at_64_kib_in_the_script(tmp_path: Path) -> None:
    out = run_sh(
        script(["services"]).encode(), stub_dir(tmp_path, systemctl="yes x | head -c 500000")
    )
    assert len(out) < 66_000


def test_survey_runs_end_to_end_on_this_machine_without_opening_devices(tmp_path: Path) -> None:
    out = run_sh(script(["os", "cpu", "can", "i2c"]).encode())
    rows = parse_survey(out.encode(), ["os", "cpu", "can", "i2c"])
    assert rows["os"] and rows["os"][0]["arch"]


# ---- parsers -------------------------------------------------------------------------------


def test_parsers_on_the_authored_ubuntu_jazzy_shapes() -> None:
    r = parse_survey(SAMPLE, list(ITEMS))
    assert r["os"] == [
        {"id": "ubuntu", "version_id": "24.04", "name": "Ubuntu 24.04.1 LTS", "arch": "aarch64"}
    ]
    assert r["cpu"] == [{"model": "Cortex-A78AE", "cores": "6", "mem_kb": "16384000"}]
    assert r["ros_distro"] == [{"distro": "jazzy"}]  # foxy-old is not in the allowlist
    assert r["services"] == [
        {"scope": "user", "unit": "robot_bringup.service", "state": "active"},
        {"scope": "user", "unit": "crashed.service", "state": "failed"},
        {"scope": "system", "unit": "ssh.service", "state": "active"},
        {"scope": "system", "unit": "systemd-journald.service", "state": "active"},
        {"scope": "system", "unit": "cups.service", "state": "inactive"},
        {"scope": "system", "unit": "weird.service", "state": "unknown"},
    ]  # not-found units are not loaded: dropped
    assert r["ros_domain"] == 30
    assert r["serial_by_id"][0] == {
        "name": "usb-Arduino__www.arduino.cc__0043_75830333438351E0E1E1-if00",
        "target": "ttyACM0",
    }
    assert [x["name"] for x in r["can"]] == ["can0", "vcan0"]
    assert [x["name"] for x in r["i2c"]] == ["i2c-1", "i2c-7"]
    assert r["cameras"][0] == {"node": "video0", "name": "UVC Camera (046d:0825)"}
    assert {
        "kind": "card",
        "name": "card0",
        "driver": "tegra",
        "vendor": "0x10de",
        "device": "0x2330",
    } in r["gpu"]
    assert {"kind": "node", "path": "/dev/dri/renderD128"} in r["gpu"]
    assert [x["name"] for x in r["ros_nodes"]] == [
        "/camera_node",
        "/controller_manager",
        "/robot_state_publisher",
    ]
    assert r["ros_topics"][1] == {"name": "/cmd_vel", "type": "geometry_msgs/msg/Twist"}
    info = r["ros_node_info"]
    assert {
        "node": "/camera_node",
        "kind": "publishers",
        "name": "/camera/image_raw",
        "type": "sensor_msgs/msg/Image",
    } in info
    # the fixture's node subscribes to /parameter_events, as every ROS 2 node does: left out
    assert not [row for row in info if row["name"] in ("/parameter_events", "/rosout")]
    assert r["ros2_control"] == RECORDED_CONTROL


def sect(item: str, *lines: str) -> bytes:
    return (f"@@SOLUS {item}@@\n" + "\n".join(lines) + "\n").encode()


HOSTILE = [
    "/ok`id`", "/bad\x00name", "/x\x1b[31m", "/" + "a" * 10_240, "/new\rline", "name with space",
    "$(touch x)", "/café", "-flag",
]  # fmt: skip


def test_hostile_node_topic_unit_and_product_names_are_dropped_or_clipped() -> None:
    nodes = parse_survey(sect("ros_nodes", "/fine", *HOSTILE), ["ros_nodes"])["ros_nodes"]
    assert [n["name"] for n in nodes] == ["/fine"]
    topics = parse_survey(
        sect("ros_topics", "/t [a/msg/B]", *(f"{h} [a/msg/B]" for h in HOSTILE), "/t2 [x`id`]"),
        ["ros_topics"],
    )["ros_topics"]
    assert [t["name"] for t in topics] == ["/t"]
    units = parse_survey(
        sect(
            "services",
            "system ok.service loaded active running",
            *(f"system {h}.service loaded active running" for h in HOSTILE),
            "system " + "u" * 129 + ".service loaded active running",
            "user a;b.service loaded active running",
            "bogus ok.service loaded active running",
        ),
        ["services"],
    )["services"]
    assert [u["unit"] for u in units] == ["ok.service"]


def test_free_text_is_one_printable_line_and_clipped_not_trusted() -> None:
    long_name = "N" * 10_240
    rows = parse_survey(
        sect(
            "cameras", f"video0 {long_name}", "video1 Cam`id`\x07", "video2 Good cam", "x; id Bad"
        ),
        ["cameras"],
    )["cameras"]
    assert [r["node"] for r in rows] == ["video0", "video2"]
    assert len(rows[0]["name"]) <= 64 and rows[1]["name"] == "Good cam"
    os_row = parse_survey(
        sect("os", 'PRETTY_NAME="Evil `id` \x1b[0m"', "ID=ub`x`", "ARCH=x86_64"), ["os"]
    )["os"]
    assert os_row == [{"arch": "x86_64"}]  # only the bad fields are dropped
    cpu_row = parse_survey(sect("cpu", "model name : Caf\u00e9", "CORES=4"), ["cpu"])["cpu"]
    assert cpu_row == [{"cores": "4"}]


def test_ten_kib_lines_do_not_blow_up_the_parsers() -> None:
    body = "\n".join("x" * 10_240 for _ in range(20))
    out = b"".join(sect(i, body) for i in ITEMS)
    result = parse_survey(out, list(ITEMS))
    assert set(result) == set(ITEMS) and all(len(v) <= 512 for v in result.values())


def test_size_bounds_per_item_and_overall() -> None:
    many = "\n".join(f"/n{i}" for i in range(200_000))
    nodes = parse_survey(sect("ros_nodes", many), ["ros_nodes"])["ros_nodes"]
    assert 0 < len(nodes) <= 512
    huge = (
        sect("os", "ID=ubuntu")
        + b"@@SOLUS cpu@@\n"
        + b"x" * 2_000_000
        + sect("gpu", "node /dev/dri/card0")
    )
    assert parse_survey(huge, ["os", "cpu", "gpu"])["gpu"] == []  # beyond 512 KiB in all


def test_forged_unrequested_or_out_of_order_sections_are_ignored() -> None:
    out = sect("gpu", "node /dev/dri/card0") + sect("os", "ID=ubuntu")
    r = parse_survey(out, ["os"])
    assert set(r) == {"os"} and r["os"][0]["id"] == "ubuntu"
    assert parse_survey(b"", ["os", "cpu"]) == {"os": [], "cpu": []}
    assert parse_survey(b"\xff\xfe garbage \x00", ["os"]) == {"os": []}


def test_node_info_ignores_hostile_headers_and_caps_nodes() -> None:
    text = "".join(f"@@NODE /n{i}\n  Publishers:\n    /t: a/msg/B\n" for i in range(30))
    text += "@@NODE /bad`id`\n  Publishers:\n    /t: a/msg/B\n"
    rows = parse_survey(sect("ros_node_info", text.rstrip("\n")), ["ros_node_info"])[
        "ros_node_info"
    ]
    assert {r["node"] for r in rows} <= {f"/n{i}" for i in range(8)} and len(rows) == 8


def test_ross_own_two_topics_are_left_out_of_a_survey() -> None:
    """User decision 2026-11-21: `/rosout` and `/parameter_events` exist on every ROS 2 graph (with
    no node running the survey's own command makes them: recorded live) and say nothing about the
    robot, so a survey names neither as a topic nor on a node."""
    topics = sect(
        "ros_topics",
        "/parameter_events [rcl_interfaces/msg/ParameterEvent]",
        "/rosout [rcl_interfaces/msg/Log]",
        "/scan [sensor_msgs/msg/LaserScan]",
        "/arm/rosout [rcl_interfaces/msg/Log]",
    )
    assert parse_survey(topics, ["ros_topics"])["ros_topics"] == [
        {"name": "/scan", "type": "sensor_msgs/msg/LaserScan"},
        {"name": "/arm/rosout", "type": "rcl_interfaces/msg/Log"},  # another name: kept
    ]
    info = sect(
        "ros_node_info",
        "@@NODE /lidar",
        "  Subscribers:",
        "    /parameter_events: rcl_interfaces/msg/ParameterEvent",
        "  Publishers:",
        "    /parameter_events: rcl_interfaces/msg/ParameterEvent",
        "    /rosout: rcl_interfaces/msg/Log",
        "    /scan: sensor_msgs/msg/LaserScan",
        "  Service Servers:",
        "    /lidar/get_parameters: rcl_interfaces/srv/GetParameters",
    )
    assert parse_survey(info, ["ros_node_info"])["ros_node_info"] == [
        {
            "node": "/lidar",
            "kind": "publishers",
            "name": "/scan",
            "type": "sensor_msgs/msg/LaserScan",
        },
        {
            "node": "/lidar",
            "kind": "service_servers",
            "name": "/lidar/get_parameters",
            "type": "rcl_interfaces/srv/GetParameters",
        },
    ]


def test_gpu_nodes_are_device_nodes_only() -> None:
    """RECORDED 2026-11-21 (P6 live run): `/dev/dri/*` also lists the `by-path` directory, which
    read as a GPU device node."""
    out = sect("gpu", "node /dev/dri/by-path", "node /dev/dri/card0", "node /dev/dri/renderD128")
    assert parse_survey(out, ["gpu"])["gpu"] == [
        {"kind": "node", "path": "/dev/dri/card0"},
        {"kind": "node", "path": "/dev/dri/renderD128"},
    ]


def test_ros2_control_with_no_controller_manager_is_empty() -> None:
    assert parse_survey(sect("ros2_control", "service not available"), ["ros2_control"]) == {
        "ros2_control": []
    }


# ---- restart and state scripts ---------------------------------------------------------------


def test_restart_payload_reads_the_unit_as_data_and_runs_the_fixed_command(tmp_path: Path) -> None:
    stubs = stub_dir(tmp_path, systemctl='echo "systemctl $*"', journalctl='echo "journalctl $*"')
    out = run_sh(restart_payload("robot_bringup.service"), stubs)
    assert out.splitlines()[0] == "systemctl --user restart -- robot_bringup.service"
    assert "is-active" not in out


@pytest.mark.parametrize("user", [True, False])
def test_state_payload_reports_active_and_last_log_lines(tmp_path: Path, user: bool) -> None:
    stubs = stub_dir(tmp_path, systemctl='echo "systemctl $*"', journalctl='echo "journalctl $*"')
    out = run_sh(state_payload("a@b.service", user=user), stubs).splitlines()
    flag = "--user " if user else ""
    assert out[0] == STATE_MARK  # the script's own line: what a login shell printed is above it
    assert out[1] == f"systemctl {flag}is-active -- a@b.service"
    assert out[2] == f"journalctl {flag}-u a@b.service -n 20 --no-pager -o cat"


def test_payload_script_text_is_constant_apart_from_the_data_line() -> None:
    a, b = restart_payload("a.service"), restart_payload("zzzz.service")
    assert a.replace(b"a.service", b"U") == b.replace(b"zzzz.service", b"U")
    assert re.search(rb"read -r unit", a) and b'"$unit"' in a


@pytest.mark.parametrize(
    "unit",
    ["", "a.timer", "a service.service", "a;b.service", "$(id).service", "a`x`.service",
     "a\n.service", ".service\nid", "-o.service ", "a/b.service", "é.service",
     "x" * 121 + ".service",
     "a.service\n", "../x.service", "-oops.service"],
)  # fmt: skip
def test_unit_names_are_validated_before_they_are_sent(unit: str) -> None:
    with pytest.raises(ValueError):
        restart_payload(unit)
    with pytest.raises(ValueError):
        state_payload(unit, user=True)


# ---- review fixes ----------------------------------------------------------------------------


def test_node_info_headers_outside_the_allowlist_give_no_rows_and_output_is_bounded() -> None:
    row = "    /t: a/msg/B\n"
    evil = "@@NODE /n\n  " + "A" * 56_000 + ":\n" + row * 500
    out = parse_survey(sect("ros_node_info", evil), ["ros_node_info"])
    assert out["ros_node_info"] == []
    ignore = "@@NODE /n\n  Ignore Previous:\n" + row
    assert parse_survey(sect("ros_node_info", ignore), ["ros_node_info"])["ros_node_info"] == []
    long_node = "/" + "n" * 199
    many = f"@@NODE {long_node}\n  Publishers:\n" + "".join(
        f"    /{'t' * 190}{i}: a/msg/B\n" for i in range(500)
    )
    rows = parse_survey(sect("ros_node_info", many), ["ros_node_info"])["ros_node_info"]
    assert 0 < len(rows) < 500
    assert sum(len(v) for r in rows for v in r.values()) <= 64 * 1024


def test_total_emitted_bytes_are_bounded_across_items() -> None:
    row = "    /" + "t" * 150 + "{}: a/msg/B\n"
    body = "@@NODE /n\n  Publishers:\n" + "".join(row.format(i) for i in range(400))
    result = parse_survey(sect("ros_node_info", body), ["ros_node_info"])
    assert sum(len(v) for r in result["ros_node_info"] for v in r.values()) <= 64 * 1024


def test_parse_state_allowlists_state_and_cleans_log_lines() -> None:
    log = ["\x1b[31mred\x1b[0m line", "nul\x00byte", "caf\u00e9", "", "x" * 500]
    log += [f"l{i}" for i in range(40)]
    out = f"{STATE_MARK}\nactive\n" + "\n".join(log) + "\n"
    state, lines = parse_state(out.encode())
    assert state == "active" and len(lines) <= 20
    assert all(line.isascii() and line.isprintable() and len(line) <= 200 for line in lines)
    assert sum(map(len, lines)) <= 4096
    state, lines = parse_state((f"{STATE_MARK}\nfailed\n" + "\n".join(log[:4])).encode())
    assert lines[0] == "red line" and lines[1] == "nulbyte"
    assert parse_state(f"{STATE_MARK}\nweird\nx".encode())[0] == "unknown"
    assert parse_state(b"")[0] == "unknown"
    for ok in ("inactive", "activating", "deactivating", "reloading", "unknown"):
        assert parse_state(f"{STATE_MARK}\n{ok}".encode())[0] == ok


def test_parse_state_reads_only_what_follows_the_scripts_own_marker() -> None:
    """RECORDED 2026-11-21 (P6 live run): a login shell whose startup file prints a line put that
    line where the state was read, so a running unit read as "unknown" and its real state as a
    log line."""
    noisy = f"Welcome to the robot (startup noise on stdout)\n{STATE_MARK}\nactive\nStarted x\n"
    assert parse_state(noisy.encode()) == ("active", ["Started x"])
    # nothing is a state or a log line without the marker
    assert parse_state(b"active\nStarted x\n") == ("unknown", [])
    assert parse_state(b"Welcome\nactive\n") == ("unknown", [])
    # the script's marker is the LAST one: a startup file that prints its own decides nothing
    forged = f"{STATE_MARK}\nactive\nfake log\n{STATE_MARK}\nfailed\nreal log\n"
    assert parse_state(forged.encode()) == ("failed", ["real log"])
    # the parser has no cap of its own: over a megabyte of startup text before the marker costs
    # the log nothing (the runner keeps the first MAX_STDOUT bytes; with the marker past that,
    # there is none, which reads as unknown, above)
    flood = "x" * 70 + "\n"
    assert len(flood * 15_000) > 1024 * 1024
    assert parse_state((flood * 15_000 + f"{STATE_MARK}\ninactive\nlast\n").encode()) == (
        "inactive",
        ["last"],
    )


def test_the_state_line_is_the_scripts_own_when_is_active_prints_nothing(tmp_path: Path) -> None:
    """Review of the live fixes (2026-11-21): with no bus, or on a timeout, `systemctl is-active`
    prints nothing on stdout, and the unit's first journal line stood where the state is read."""
    stubs = stub_dir(tmp_path, systemctl="exit 1", journalctl="printf '%s\\n' active log")
    out = run_sh(state_payload("a.service", user=True), stubs)
    assert out.splitlines()[:2] == [STATE_MARK, "unknown"]
    assert parse_state(out.encode()) == ("unknown", ["active", "log"])
    # more than one line from is-active is still one state line
    stubs = stub_dir(tmp_path, systemctl="printf '%s\\n' failed active", journalctl="echo log")
    out = run_sh(state_payload("a.service", user=False), stubs)
    assert parse_state(out.encode()) == ("failed", ["log"])


def test_a_units_log_cannot_hold_the_state_marker(tmp_path: Path) -> None:
    journal = f"printf '%s\\n' '{STATE_MARK}' failed 'after'"
    stubs = stub_dir(tmp_path, systemctl="echo active", journalctl=journal)
    out = run_sh(state_payload("a.service", user=True), stubs)
    assert out.count(f"{STATE_MARK}\n") == 1  # the log's copy is defused, as in the survey
    state, lines = parse_state(out.encode())
    assert state == "active" and lines == ["@@ SOLUS state@@", "failed", "after"]


def test_state_payload_bounds_the_journal_on_the_robot(tmp_path: Path) -> None:
    stubs = stub_dir(tmp_path, systemctl="echo active", journalctl="yes x | head -c 100000")
    out = run_sh(state_payload("a.service", user=False), stubs)
    assert len(out) < 8300 + len(STATE_MARK)


@pytest.mark.parametrize("shell", ["dash", "bash", "busybox"])
def test_an_unterminated_item_does_not_swallow_the_next_marker(tmp_path: Path, shell: str) -> None:
    import shutil

    exe = shutil.which(shell)
    if exe is None:
        pytest.skip(f"{shell} not installed")
    stubs = stub_dir(tmp_path, ls="head -c 70000 /dev/zero | tr '\\0' x")
    argv = [exe, "-s"] if shell != "busybox" else [exe, "sh", "-s"]
    env = {"PATH": f"{stubs}:/usr/bin:/bin"}
    done = subprocess.run(
        argv, input=script(["ros_distro", "can"]).encode(), capture_output=True, env=env,
        check=False, timeout=60,
    )  # fmt: skip
    rows = parse_survey(done.stdout, ["ros_distro", "can"])
    assert "@@SOLUS can@@" in done.stdout.decode() and "can" in rows


def test_unterminated_item_then_next_item_parses() -> None:
    out = b"@@SOLUS ros_distro@@\nxxxx\n@@SOLUS can@@\ncan0\nvcan0\n"
    assert [r["name"] for r in parse_survey(out, ["ros_distro", "can"])["can"]] == ["can0", "vcan0"]


@pytest.mark.parametrize("shell", ["dash", "bash", "busybox"])
def test_a_node_name_with_an_escape_cannot_forge_a_node(tmp_path: Path, shell: str) -> None:
    import shutil

    exe = shutil.which(shell)
    if exe is None:
        pytest.skip(f"{shell} not installed")
    body = (
        r"""case "$2" in list) printf '%s\n' /real_node '/a\n@@NODE /forged' ;; """
        r"""info) printf '  Publishers:\n    /t: a/msg/B\n' ;; esac"""
    )
    stubs = stub_dir(tmp_path, ros2=body)
    text = script(["ros_node_info"], RosEnv(distro="jazzy"))
    text = text.replace("[ -f /opt/ros/jazzy/setup.sh ] || exit 0", "true").replace(
        ". /opt/ros/jazzy/setup.sh", "true"
    )
    argv = [exe, "-s"] if shell != "busybox" else [exe, "sh", "-s"]
    done = subprocess.run(
        argv, input=text.encode(), capture_output=True, check=False, timeout=60,
        env={"PATH": f"{stubs}:/usr/bin:/bin"},
    )  # fmt: skip
    rows = parse_survey(done.stdout, ["ros_node_info"])["ros_node_info"]
    assert {r["node"] for r in rows} <= {"/real_node"} and rows


def test_serial_by_id_drops_dot_dash_and_prefixed_rows() -> None:
    lines = [
        "lrwxrwxrwx 1 root root 13 Jan 1 usb-Real-if00 -> ../../ttyACM0",
        "lrwxrwxrwx 1 root root 13 Jan 1 usb-Dots-if00 -> ../..",
        "lrwxrwxrwx 1 root root 13 Jan 1 -oX -> ../../ttyACM1",
        "lrwxrwxrwx 1 root root 13 Jan 1 .. -> ../../ttyACM2",
        "lrwxrwxrwx 1 root root 13 Jan 1 usb-T-if00 -> ../../-x",
        "lrwxrwxrwx 1 root root 13 Jan 1 evil`id`usb-Real-if00 -> ../../ttyACM3",
        "lrwxrwxrwx 1 root root 13 Jan 1 usb-Foo\\x20Bar-if00 -> ../../ttyACM4",
    ]
    rows = parse_survey(sect("serial_by_id", *lines), ["serial_by_id"])["serial_by_id"]
    assert rows == [{"name": "usb-Real-if00", "target": "ttyACM0"}]


# ---- phase review fixes (lane A1) ---------------------------------------------------------------


@pytest.mark.parametrize("name", ["ros2_control_pre_data_type", "ros2_control_jazzy_recorded"])
def test_ros2_control_parses_both_message_shapes(name: str) -> None:
    body = (FIX / f"{name}.txt").read_bytes().split(b"\n", 1)[1]
    rows = parse_survey(b"@@SOLUS ros2_control@@\n" + body, ["ros2_control"])["ros2_control"]
    assert rows
    assert {
        "kind": "command",
        "name": "joint1/position",
        "available": "true",
        "claimed": "false",
    } in rows


def test_services_snippet_lists_all_loaded_units_user_first_with_caps() -> None:
    text = script(["services"])
    assert "--state=running" not in text
    assert text.count("head -n 200") == 2


def test_service_rows_keep_scope_unit_and_a_closed_state_set() -> None:
    lines = [f"user {s}.service loaded {s} x" for s in ("active", "failed", "inactive")]
    lines += ["user a.service loaded activating x", "user b.service loaded deactivating x"]
    lines += ["user c.service loaded reloading x", "user d.service loaded `id` x"]
    lines += ["user e.service loaded", "user f.service masked inactive dead"]
    rows = parse_survey(sect("services", *lines), ["services"])["services"]
    assert [(r["unit"], r["state"]) for r in rows] == [
        ("active.service", "active"), ("failed.service", "failed"),
        ("inactive.service", "inactive"),
        ("a.service", "activating"), ("b.service", "deactivating"), ("c.service", "reloading"),
        ("d.service", "unknown"), ("e.service", "unknown"),
    ]  # fmt: skip
    assert all(set(r) == {"scope", "unit", "state"} for r in rows)


def test_system_units_cannot_crowd_out_user_units() -> None:
    system = [f"system s{i}.service loaded active running" for i in range(300)]
    user = [f"user u{i}.service loaded active running" for i in range(300)]
    rows = parse_survey(sect("services", *system, *user), ["services"])["services"]
    assert sum(r["scope"] == "user" for r in rows) == 200
    assert sum(r["scope"] == "system" for r in rows) == 200


def test_no_domain_is_exported_unless_asked_and_a_given_one_is_validated() -> None:
    assert RosEnv().domain_id is None and "ROS_DOMAIN_ID=" not in script(["ros_nodes"])
    assert "ROS_DOMAIN_ID=0; export" in script(["ros_nodes"], RosEnv(domain_id=0))
    with pytest.raises(ValueError):
        RosEnv(domain_id=233)


def test_the_domain_fact_is_validated_and_only_read_from_the_first_line_of_a_ros_item() -> None:
    def dom(*lines: str, item: str = "ros_nodes") -> object:
        return parse_survey(sect(item, *lines), [item]).get("ros_domain")

    assert dom("DOMAIN=30", "/n") == 30 and dom("DOMAIN=0") == 0 and dom("DOMAIN=232") == 232
    for bad in ("DOMAIN=233", "DOMAIN=-1", "DOMAIN=abc", "DOMAIN=1 2", "DOMAIN=", "DOMAIN=٣"):
        assert dom(bad) is None
    assert dom("/n", "DOMAIN=5") is None  # a robot-controlled later line cannot set it
    assert dom("DOMAIN=7", item="os") is None  # only ROS items carry it
    assert parse_survey(b"", ["ros_nodes"]) == {"ros_nodes": []}


def ros_run(
    tmp: Path, ros2: str, *, extra: dict[str, str] | None = None, **stubs: str
) -> tuple[subprocess.Popen[bytes], Path, Path]:
    home, tmpdir = tmp / "home", tmp / "tmpdir"
    home.mkdir()
    tmpdir.mkdir()
    (tmp / "bin").mkdir()
    stub = stub_dir(tmp / "bin", ros2=ros2, **stubs)
    env = {
        "PATH": f"{stub}:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(tmpdir),
        **(extra or {}),
    }
    text = (
        script(["ros_nodes", "ros_topics"], RosEnv(distro="jazzy"))
        .replace("[ -f /opt/ros/jazzy/setup.sh ] || exit 0", "true")
        .replace(". /opt/ros/jazzy/setup.sh", "true")
    )
    proc = subprocess.Popen(
        ["/bin/sh", "-s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=tmp
    )
    assert proc.stdin
    proc.stdin.write(text.encode())
    proc.stdin.close()
    return proc, home, tmpdir


def finish(proc: subprocess.Popen[bytes]) -> bytes:
    assert proc.stdout
    out = proc.stdout.read()
    proc.wait(timeout=60)
    return out


LOG = "${ROS_LOG_DIR:-$HOME/.ros/log}"
RCL = f'mkdir -p "{LOG}" && : > "{LOG}/x$$.log"; echo /n'


def test_a_ros_survey_leaves_nothing_on_the_robot_computer(tmp_path: Path) -> None:
    proc, home, tmpdir = ros_run(tmp_path, RCL, extra={"ROS_LOG_DIR": str(tmp_path / "robot_own")})
    out = finish(proc)
    assert b"/n" in out and b"DOMAIN=0" in out
    assert list(home.rglob("*")) == [] and not (home / ".ros").exists()
    assert list(tmpdir.iterdir()) == []  # the temporary log directory is removed
    assert not (tmp_path / "robot_own").exists()  # the robot's own ROS_LOG_DIR is not used


def test_a_terminated_survey_still_removes_its_log_directory(tmp_path: Path) -> None:
    proc, home, tmpdir = ros_run(tmp_path, RCL + "; exec sleep 3")
    for _ in range(300):
        if any(tmpdir.rglob("x*.log")):
            break
        time.sleep(0.05)
    assert any(tmpdir.rglob("x*.log"))
    proc.terminate()
    proc.wait(timeout=30)
    assert list(home.rglob("*")) == [] and list(tmpdir.iterdir()) == []


def test_ros_items_print_nothing_when_the_log_directory_cannot_be_made(tmp_path: Path) -> None:
    ran = tmp_path / "ran"
    proc, home, tmpdir = ros_run(tmp_path, f"{RCL}; : > {ran}", mktemp="exit 1")
    out = finish(proc)
    assert b"/n" not in out and not ran.exists()
    assert list(home.rglob("*")) == []


def test_the_robots_own_domain_is_reported_not_overridden(tmp_path: Path) -> None:
    proc, _, _ = ros_run(tmp_path, "echo /n", extra={"ROS_DOMAIN_ID": "30"})
    out = finish(proc)
    assert parse_survey(out, ["ros_nodes", "ros_topics"])["ros_domain"] == 30


def test_a_survey_whose_output_goes_away_still_removes_its_log_directory(tmp_path: Path) -> None:
    proc, home, tmpdir = ros_run(tmp_path, RCL + "; sleep 1; echo /n2")
    for _ in range(300):
        if any(tmpdir.rglob("x*.log")):
            break
        time.sleep(0.05)
    assert proc.stdout
    proc.stdout.close()  # the link drops: the next write raises SIGPIPE
    proc.wait(timeout=30)
    assert list(home.rglob("*")) == [] and list(tmpdir.iterdir()) == []


def test_traps_are_installed_before_the_log_directory_is_made() -> None:
    text = script(["ros_nodes"], RosEnv())
    assert text.index("trap 'exit 1' HUP INT PIPE TERM") < text.index("mktemp")


def test_service_cap_counts_loaded_units_only() -> None:
    text = script(["services"], RosEnv())
    assert text.count('grep -E "^[^ ]+ +loaded " | head -n 200') == 2
