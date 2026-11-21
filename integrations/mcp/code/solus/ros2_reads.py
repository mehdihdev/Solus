"""The five fixed-argv ROS 2 reads: `ros2_nodes`, `ros2_topics` (SOLUSDEV-321 P6) and
`ros2_node_info`, `ros2_param_get`, `ros2_topic_echo` (SOLUSDEV-326 P5;
docs/api/code-command-execution.md §12).

Each tool runs ONE fixed argument list through the same planner, sandbox and executor as `exec`;
the only parts that come from input are grammar-checked ROS names, never an option. `ros2`
resolves only through the captured profile the call names (this server's PATH is `/usr/bin:/bin`),
and a call is ungated only because the fork's own judge (`command_plan.program_scope`, over every
search-path variable of the profile and every argument) finds SYSTEM scope: a profile that
reaches the linked folder (a workspace overlay) can load project code, so it is refused here and
`code.exec` keeps its card. The executor kills the command's process group and every descendant
once the leader exits, so nothing the read starts outlives it. All five pass `--no-daemon`
(the echo since its argv was re-ratified 2026-11-18): none asks or starts a ROS 2 daemon.
Each runs from a fresh, empty directory made by `execute.private_directory`.

One environment rule for all five (`ros2_env.middleware_env`): the child never gets the middleware
configuration variables, whatever the profile captured, and `ROS_DOMAIN_ID` / `RMW_IMPLEMENTATION`
come only from the call (the API fills them from the project's ROS settings), never the profile.

The answers are bounded data with colour sequences, Fast DDS log lines and control characters
stripped: names and types are checked against the ROS grammar, and a parameter named like a
secret answers `[REDACTED]`. The cloud wraps all five (`agent/tools/ros_live.py`, T23b): it
rebuilds the three single answers from known keys, passes their text through `redact_text` and
masks a secret-named parameter by a broader rule than the one here (§12).
"""

import functools
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .command_plan import SYSTEM_SCOPE
from .execute import (
    MAX_TAIL_BYTES,
    NO_PRIVATE_DIRECTORY,
    Runner,
    default_runner,
    execute_plan,
    pinned_which,
    private_directory,
)
from .plan import Plan, Which, plan_action
from .ros2_env import BAD_DOMAIN_ID, BAD_RMW, MIDDLEWARE_CONFIG, middleware_env, ros_settings
from .sandbox import default_home

#: The environment rule lives in `ros2_env`; its refusals and names are read through here too.
__all__ = ["BAD_DOMAIN_ID", "BAD_RMW", "MIDDLEWARE_CONFIG"]

NODE_ARGV = ("ros2", "node", "list", "--no-daemon", "--spin-time", "2")
TOPIC_ARGV = ("ros2", "topic", "list", "--no-daemon", "-t")
TIMEOUT_SECONDS = 20
MAX_NAMES = 512
MAX_NAME_CHARS = 256
MAX_VALUE_CHARS = 2000
MAX_MESSAGE_BYTES = 8000
#: A ROS graph name as the cloud keeps one (R3).
ROS_NAME = re.compile(r"^/?[A-Za-z_][A-Za-z0-9_/]*$")
#: A parameter name: dotted identifiers.
PARAMETER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
#: One `topic list -t` line: a name, then its message type in brackets.
TOPIC_LINE = re.compile(r"^(\S+) \[([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*){1,2})\]$")
#: An interface type as `node info` prints one.
INTERFACE_TYPE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*/(msg|srv|action)/[A-Za-z_][A-Za-z0-9_]*")
#: `ros2 node info` section headers, and the answer's key for each.
INFO_SECTIONS = {
    "Subscribers:": "subscribers",
    "Publishers:": "publishers",
    "Service Servers:": "service_servers",
    "Service Clients:": "service_clients",
    "Action Servers:": "action_servers",
    "Action Clients:": "action_clients",
}
#: Jazzy's `ros2 param get` answer: "<Type> value is: <v>" or "<Type> values are: <v>".
PARAMETER_ANSWER = re.compile(
    r"(Boolean|Integer|Double|String|Byte) (value is|values are):[ ]?(.*)", re.DOTALL
)
#: Everything a terminal would act on; tab and newline stay (YAML needs them).
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
#: A whole colour sequence (stripping only its ESC byte would leave "[37;1m" in the answer).
ANSI = re.compile(r"\x1b\[[0-9;]*m")
#: A Fast DDS log line. The sandbox denies /dev/shm, so every participant of a read prints
#: three of them on STDOUT ("[RTPS_TRANSPORT_SHM Error] Failed to create segment …") before
#: `ros2`'s own output; none is ever part of an answer.
LOG_LINE = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+ \[[A-Z_]+ (?:Error|Warning|Info)\] .*\n?", re.MULTILINE
)
#: A parameter whose name says it holds a secret answers `REDACTED`, never its value. The
#: cloud's label list (`agent/tools/untrusted.py:_SECRET_LABEL`), not `profiles._SECRET`, whose
#: bare KEY would mask `keyframe_rate`. A label pattern, not a credential (hence S105).
SECRET_LABEL = re.compile(
    r"token|secret|passw(?:or)?d|api[_-]?key|authorization|cookie|private[_-]?key|credential",  # noqa: S105
    re.IGNORECASE,
)
REDACTED = "[REDACTED]"
#: A lost-message notice of `ros2 topic echo`: it ends "---" with no newline before the dashes.
LOST_NOTICE = re.compile(
    r"^A message was lost!!!\n\ttotal count change:\d+\n\ttotal count: \d+---\n", re.MULTILINE
)
#: The line `ros2 topic echo` prints after each message. A "---" inside a string field is
#: printed indented, so only a line that is exactly the dashes separates.
SEPARATOR_LINE = re.compile(r"^---\n", re.MULTILINE)
NO_ROS = "ros2 not available: capture a ROS profile first"
OVERLAY = "the profile reaches the linked folder (a workspace overlay): use code.exec"
#: rcl logs under `~/.ros/log`, and the sandbox grants a HOME cache only when it exists.
NO_ROS_HOME = (
    "ros2 needs its log directory ~/.ros, which the sandbox lets it write only when it "
    "exists: create it (or run ros2 once on this machine) and ask again"
)
BAD_NODE = "node must be a fully qualified ROS name (/ns/name, at most 256 characters)"
BAD_TOPIC = "topic must be a fully qualified ROS name (/ns/name, at most 256 characters)"
BAD_PARAMETER = "parameter must be dotted identifiers (a.b_c, at most 256 characters)"
NO_NODE = "node not found"
NOT_SET = "parameter not set"
NO_MESSAGE = "no message within 10 s"
UNREADABLE = "ros2 param get answered in a form Solus does not read"
#: What a failing `ros2` says on stderr, and the fixed reason answered for it (never its text).
KNOWN_FAILURES = (
    ("Unable to find node", NO_NODE),
    ("Node not found", NO_NODE),
    ("Parameter not set", NOT_SET),
    ("Could not determine the type", "topic not found"),
)


def read_refusal(key: str, reason: str) -> dict[str, Any]:
    return {"ok": False, key: [], "truncated": False, "reason": reason}


def node_info_refusal(reason: str, node: str = "") -> dict[str, Any]:
    lists: dict[str, Any] = {key: [] for key in INFO_SECTIONS.values()}
    return {"ok": False, "node": node, **lists, "truncated": False, "reason": reason}


def param_answer(reason: str | None, node: str = "", parameter: str = "") -> dict[str, Any]:
    """The `ros2_param_get` answer without a value: a refusal, or ok for "parameter not set"."""
    return {
        "ok": reason == NOT_SET,
        "node": node,
        "parameter": parameter,
        "type": None,
        "value": None,
        "truncated": False,
        "reason": reason,
    }


def echo_refusal(reason: str, topic: str = "") -> dict[str, Any]:
    return {"ok": False, "topic": topic, "message": "", "truncated": False, "reason": reason}


def _plan_read(root: Path, argv: Sequence[str], profile: str | None, which: Which) -> Plan | str:
    """The fixed argv's plan, or why it may not run here without a card."""
    if not profile:
        return NO_ROS
    args = {"argv": list(argv), "profile": profile, "timeout_seconds": TIMEOUT_SECONDS}
    plan = plan_action(root, "exec", args, which=which)
    if not plan.ok:
        reason = plan.reason or "refused"
        return NO_ROS if reason.startswith(("program not found", "no profile named")) else reason
    if plan.program_scope != SYSTEM_SCOPE:
        return OVERLAY
    return plan


def _failure(result: Mapping[str, Any]) -> str:
    if result["reason"]:
        return str(result["reason"])
    stderr = str(result["stderr_tail"])
    known = (reason for marker, reason in KNOWN_FAILURES if marker in stderr)
    return next(known, f"ros2 exited {result['exit_code']}")


def _read(
    root: Path,
    argv: Sequence[str],
    profile: str | None,
    settings: tuple[object, object],
    runner: Runner,
    which: Which,
) -> tuple[str, bool] | str:
    """The command's cleaned stdout and whether its tail was cut, or why there is none.
    `settings` is the call's (domain_id, rmw_implementation). The read runs from a fresh, empty,
    private directory (R136, R137), since a program treats its working directory as its own
    (Fast DDS loads `DEFAULT_FASTRTPS_PROFILES.xml` from it), and with `middleware_env` as its
    environment; resolution, the sandbox and the scope re-check right before spawn all stay on
    the linked folder. The directory is `execute.private_directory`'s (under `~/.solus`, which
    no sandboxed command can write; the temp directory is one every such command can), removed
    afterwards; when it cannot be made, nothing runs."""
    chosen = ros_settings(*settings)
    if isinstance(chosen, str):
        return chosen
    planned = _plan_read(root, argv, profile, which)
    if isinstance(planned, str):
        return planned
    if not (default_home() / ".ros").is_dir():
        return NO_ROS_HOME
    hook = functools.partial(middleware_env, chosen)
    neutral = private_directory(root)
    if neutral is None:
        return NO_PRIVATE_DIRECTORY
    try:
        result = execute_plan(
            root, planned, runner=runner, which=which, cwd=Path(neutral), env_hook=hook
        )
    finally:
        shutil.rmtree(neutral, ignore_errors=True)
    if not result["ok"]:
        return _failure(result)
    raw = str(result["stdout_tail"])
    cut = len(raw.encode()) >= MAX_TAIL_BYTES
    # a cut tail starts inside a line (the end of a longer name): that line never answers
    text = raw.partition("\n")[2] if cut else raw
    return CONTROL.sub("", LOG_LINE.sub("", ANSI.sub("", text))), cut


def _valid_name(name: str) -> bool:
    return len(name) <= MAX_NAME_CHARS and ROS_NAME.fullmatch(name) is not None


def _qualified(name: object) -> bool:
    """A fully qualified graph name; so it can never start with "-" and be read as an option."""
    return isinstance(name, str) and name.startswith("/") and _valid_name(name)


def _parameter(name: object) -> bool:
    return (
        isinstance(name, str)
        and len(name) <= MAX_NAME_CHARS
        and PARAMETER_NAME.fullmatch(name) is not None
    )


def ros2_nodes(
    root: Path,
    profile: str | None,
    *,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
    runner: Runner = default_runner,
    which: Which = pinned_which,
) -> dict[str, Any]:
    """`{ok, nodes, truncated, reason}`: the live node names."""
    read = _read(root, NODE_ARGV, profile, (domain_id, rmw_implementation), runner, which)
    if isinstance(read, str):
        return read_refusal("nodes", read)
    text, cut = read
    names = [line.strip() for line in text.splitlines() if _valid_name(line.strip())]
    truncated = cut or len(names) > MAX_NAMES
    return {"ok": True, "nodes": names[:MAX_NAMES], "truncated": truncated, "reason": None}


def ros2_topics(
    root: Path,
    profile: str | None,
    *,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
    runner: Runner = default_runner,
    which: Which = pinned_which,
) -> dict[str, Any]:
    """`{ok, topics: [{name, type}], truncated, reason}`: the live topics and their types."""
    read = _read(root, TOPIC_ARGV, profile, (domain_id, rmw_implementation), runner, which)
    if isinstance(read, str):
        return read_refusal("topics", read)
    text, cut = read
    topics = [
        {"name": match.group(1), "type": match.group(2)}
        for line in text.splitlines()
        if (match := TOPIC_LINE.match(line.strip())) and _valid_name(match.group(1))
    ]
    truncated = cut or len(topics) > MAX_NAMES
    return {"ok": True, "topics": topics[:MAX_NAMES], "truncated": truncated, "reason": None}


def _info_row(line: str) -> dict[str, str] | None:
    """One `    /name: pkg/msg/Type[, …]` row (the first type), or None."""
    name, _, types = line.partition(": ")
    kind = types.split(", ")[0]
    if not _qualified(name) or INTERFACE_TYPE.fullmatch(kind) is None:
        return None
    return {"name": name, "type": kind}


def ros2_node_info(
    root: Path,
    node: str,
    profile: str | None,
    *,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
    runner: Runner = default_runner,
    which: Which = pinned_which,
) -> dict[str, Any]:
    """`{ok, node, publishers, subscribers, service_servers, service_clients, action_servers,
    action_clients, truncated, reason}`: each list `{name, type}` rows of one live node."""
    if not _qualified(node):
        return node_info_refusal(BAD_NODE)
    argv = ("ros2", "node", "info", node, "--no-daemon")
    read = _read(root, argv, profile, (domain_id, rmw_implementation), runner, which)
    if isinstance(read, str):
        return node_info_refusal(read, node)
    text, cut = read
    lists: dict[str, list[dict[str, str]]] = {key: [] for key in INFO_SECTIONS.values()}
    section: list[dict[str, str]] | None = None  # rows before the first header are nobody's
    for line in map(str.strip, text.splitlines()):
        if line in INFO_SECTIONS:
            section = lists[INFO_SECTIONS[line]]
        elif section is not None and (row := _info_row(line)) is not None:
            section.append(row)
    truncated = cut or any(len(rows) > MAX_NAMES for rows in lists.values())
    bounded = {key: rows[:MAX_NAMES] for key, rows in lists.items()}
    return {"ok": True, "node": node, **bounded, "truncated": truncated, "reason": None}


def ros2_param_get(
    root: Path,
    node: str,
    parameter: str,
    profile: str | None,
    *,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
    runner: Runner = default_runner,
    which: Which = pinned_which,
) -> dict[str, Any]:
    """`{ok, node, parameter, type, value, truncated, reason}`: one parameter of one live node,
    the value as `ros2` printed it (at most 2000 characters)."""
    if not _qualified(node):
        return param_answer(BAD_NODE)
    if not _parameter(parameter):
        return param_answer(BAD_PARAMETER)
    argv = ("ros2", "param", "get", node, parameter, "--no-daemon", "--timeout", "5")
    read = _read(root, argv, profile, (domain_id, rmw_implementation), runner, which)
    if isinstance(read, str):
        return param_answer(read, node, parameter)
    text, cut = read
    if text.strip() == "Parameter not set.":
        return param_answer(NOT_SET, node, parameter)
    # a cut tail has lost its label line: a later line of the value that looks like a label
    # (the node chooses its own string) must never be read as the type and value
    match = None if cut else PARAMETER_ANSWER.fullmatch(text.rstrip("\n"))
    if match is None:
        return param_answer(UNREADABLE, node, parameter)
    kind, plural, value = match.groups()
    if SECRET_LABEL.search(parameter):
        value = REDACTED
    return {
        "ok": True,
        "node": node,
        "parameter": parameter,
        "type": f"{kind} array" if plural == "values are" else kind,
        "value": value[:MAX_VALUE_CHARS],
        "truncated": len(value) > MAX_VALUE_CHARS,
        "reason": None,
    }


def ros2_topic_echo(
    root: Path,
    topic: str,
    profile: str | None,
    *,
    domain_id: int | None = None,
    rmw_implementation: str | None = None,
    runner: Runner = default_runner,
    which: Which = pinned_which,
) -> dict[str, Any]:
    """`{ok, topic, message, truncated, reason}`: the first message's YAML text (at most
    8000 bytes), arrays left out and strings cut at 64 by `ros2` itself."""
    if not _qualified(topic):
        return echo_refusal(BAD_TOPIC)
    once = ("--once", "--timeout", "10", "--no-arr", "--truncate-length", "64", "--no-daemon")
    argv = ("ros2", "topic", "echo", topic, *once)
    read = _read(root, argv, profile, (domain_id, rmw_implementation), runner, which)
    if isinstance(read, str):
        return echo_refusal(read, topic)
    text, cut = read
    # a lost-message notice is not a message; every message ends with a separator line
    blocks = (block.rstrip("\n") for block in SEPARATOR_LINE.split(LOST_NOTICE.sub("", text)))
    message = next(filter(None, blocks), "")
    if not message:
        return echo_refusal(NO_MESSAGE, topic)
    kept = message.encode()[:MAX_MESSAGE_BYTES].decode(errors="ignore")
    truncated = cut or kept != message
    return {"ok": True, "topic": topic, "message": kept, "truncated": truncated, "reason": None}
