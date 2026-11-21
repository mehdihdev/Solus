"""The one environment rule of the five fixed-argv ROS 2 reads (`ros2_reads`;
docs/api/code-command-execution.md §12): the child never gets the middleware configuration
variables, whatever the profile captured, and `ROS_DOMAIN_ID` / `RMW_IMPLEMENTATION` come only
from the call, never the profile.
"""

from collections.abc import Mapping

#: "The middleware configuration variables": each names a file (or inline configuration) the
#: DDS / Zenoh layer loads at start. Never passed to a read, whatever the profile captured.
MIDDLEWARE_CONFIG: frozenset[str] = frozenset(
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
#: Set from the call alone; dropped when the call gives none (ROS defaults).
SETTING_NAMES = ("ROS_DOMAIN_ID", "RMW_IMPLEMENTATION")
RMW_IMPLEMENTATIONS: frozenset[str] = frozenset(
    {"rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp"}
)
MAX_DOMAIN_ID = 232
BAD_DOMAIN_ID = f"domain_id must be an integer from 0 to {MAX_DOMAIN_ID}"
BAD_RMW = f"rmw_implementation must be one of {', '.join(sorted(RMW_IMPLEMENTATIONS))}"


def ros_settings(domain_id: object, rmw_implementation: object) -> dict[str, str] | str:
    """The two variables a call sets, or why its settings are refused. Strict: `True` and
    `"7"` are not a domain."""
    settings: dict[str, str] = {}
    if domain_id is not None:
        if type(domain_id) is not int or not 0 <= domain_id <= MAX_DOMAIN_ID:
            return BAD_DOMAIN_ID
        settings["ROS_DOMAIN_ID"] = str(domain_id)
    if rmw_implementation is not None:
        if not isinstance(rmw_implementation, str) or rmw_implementation not in RMW_IMPLEMENTATIONS:
            return BAD_RMW
        settings["RMW_IMPLEMENTATION"] = rmw_implementation
    return settings


def middleware_env(settings: Mapping[str, str], env: Mapping[str, str]) -> dict[str, str]:
    """The one environment rule of every read: `env` without the middleware configuration
    variables and without the profile's domain / middleware choice, then the call's own."""
    dropped = MIDDLEWARE_CONFIG.union(SETTING_NAMES)
    return {**{name: value for name, value in env.items() if name not in dropped}, **settings}
