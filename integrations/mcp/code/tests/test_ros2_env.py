"""SOLUSDEV-326 P5 T23a — the one middleware environment rule of the five ROS 2 reads
(`solus/ros2_env.py`; docs/api/code-command-execution.md §12), on its own: the documented
variable names, the strict settings check, and the rewrite of a child environment."""

from code_paths import overlay_module  # isort: skip

ros2_env = overlay_module("ros2_env")


def test_the_documented_middleware_variables_are_exactly_these() -> None:
    assert ros2_env.MIDDLEWARE_CONFIG == frozenset(
        {
            "FASTRTPS_DEFAULT_PROFILES_FILE",
            "FASTDDS_DEFAULT_PROFILES_FILE",
            "FASTDDS_ENVIRONMENT_FILE",
            "CYCLONEDDS_URI",
            "NDDS_QOS_PROFILES",
            "ZENOH_ROUTER_CONFIG_URI",
            "ZENOH_SESSION_CONFIG_URI",
            "ZENOH_CONFIG_OVERRIDE",
        }
    )
    assert ros2_env.RMW_IMPLEMENTATIONS == frozenset(
        {"rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp"}
    )
    # the rule itself, over every name (a profile cannot store all of them)
    env = {**dict.fromkeys(ros2_env.MIDDLEWARE_CONFIG, "x"), "ROS_DOMAIN_ID": "9", "PATH": "/b"}
    assert ros2_env.middleware_env({}, env) == {"PATH": "/b"}
    assert ros2_env.middleware_env({"ROS_DOMAIN_ID": "1"}, env) == {
        "PATH": "/b",
        "ROS_DOMAIN_ID": "1",
    }
    assert "ROS_DOMAIN_ID" in env  # the input is not mutated


def test_the_settings_of_a_call_are_strict() -> None:
    assert ros2_env.ros_settings(None, None) == {}
    assert ros2_env.ros_settings(232, "rmw_zenoh_cpp") == {
        "ROS_DOMAIN_ID": "232",
        "RMW_IMPLEMENTATION": "rmw_zenoh_cpp",
    }
    for bad in (-1, 233, "7", True, 7.0):
        assert ros2_env.ros_settings(bad, None) == ros2_env.BAD_DOMAIN_ID
    for unknown in ("rmw_evil_cpp", "", 3):
        assert ros2_env.ros_settings(None, unknown) == ros2_env.BAD_RMW
