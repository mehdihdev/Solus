"""The fixed survey and restart scripts for a robot computer, and the parsers for their output.

Every item is a CONSTANT /bin/sh snippet (no single quotes: it runs as `sh -c '...'` under
`timeout`). The only laptop values in a script are validated ints and allowlisted names. A
snippet never opens a device and never runs i2cdetect; node names for `ros2 node info` come from
`ros2 node list` inside the script. Output is untrusted: parsers return bounded rows of printable
one-line ASCII, and drop (identifiers) or clip (free text) anything else.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

ITEMS: Final = (
    "os", "cpu", "ros_distro", "services", "serial_by_id", "can", "i2c", "cameras", "gpu",
    "ros_nodes", "ros_topics", "ros_node_info", "ros2_control",
)  # fmt: skip
ROS_ITEMS: Final = frozenset({"ros_nodes", "ros_topics", "ros_node_info", "ros2_control"})
DISTROS: Final = ("humble", "iron", "jazzy", "kilted", "rolling")
RMWS: Final = ("rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp")
MAX_ITEM_BYTES: Final = 64 * 1024
MAX_TOTAL_BYTES: Final = 512 * 1024
MAX_ROWS: Final = 512
MAX_NODES: Final = 8
MAX_TEXT: Final = 64
MAX_UNITS: Final = 200  # service units kept per scope: system units never crowd out user units
WALL_SECONDS: Final = 48  # the script ends within 50 s
_HEADER: Final = f"""END=$(( $(date +%s) + {WALL_SECONDS} ))
run() {{
  R=$((END - $(date +%s)))
  [ "$R" -gt 0 ] || return 0
  if [ "$R" -lt "$1" ]; then T=$R; else T=$1; fi
  timeout -k 1 "$T" /bin/sh -c "$2" </dev/null 2>/dev/null | head -c {MAX_ITEM_BYTES} | sed 's/^@@SOLUS/@@ SOLUS/'
  echo
}}
"""  # noqa: E501
# ros2 writes a log file per process; keep them in a directory that is removed on exit and on
# HUP, INT and TERM. No directory, no ROS items (the preamble exits). The robot's own ROS_LOG_DIR
# is never used.
_LOG_DIR: Final = """unset ROS_LOG_DIR
L=
trap '[ -z "$L" ] || rm -rf "$L"' EXIT
trap 'exit 1' HUP INT PIPE TERM
L=$(mktemp -d 2>/dev/null) && ROS_LOG_DIR=$L && export ROS_LOG_DIR
"""
_ROS_NODES: Final = "ros2 node list --no-daemon"
_SNIPPETS: Final = {
    "os": 'cat /etc/os-release; echo "ARCH=$(uname -m)"',
    "cpu": 'grep -m1 -E "^(model name|Model)" /proc/cpuinfo; echo "CORES=$(nproc)"; '
    'grep -m1 MemTotal /proc/meminfo',
    "ros_distro": "ls -1 /opt/ros",
    "services": 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"\n'
    f"systemctl --user list-units --type=service --all --plain --no-legend --no-pager "
    f'| grep -E "^[^ ]+ +loaded " | head -n {MAX_UNITS} | sed "s/^/user /"\n'
    f"systemctl list-units --type=service --all --plain --no-legend --no-pager "
    f'| grep -E "^[^ ]+ +loaded " | head -n {MAX_UNITS} | sed "s/^/system /"',
    "serial_by_id": "ls -l /dev/serial/by-id",
    "can": 'ls -1 /sys/class/net | grep -E "^(can|vcan|slcan)[0-9]{1,3}$"',
    "i2c": 'ls -1 /dev | grep -E "^i2c-[0-9]{1,3}$"',
    "cameras": 'for d in /sys/class/video4linux/video*; do\n'
    '  [ -r "$d/name" ] && echo "${d##*/} $(head -n 1 "$d/name")"\ndone',
    "gpu": 'for d in /sys/class/drm/card*; do\n'
    '  case "${d##*/}" in card[0-9]|card[0-9][0-9]) ;; *) continue ;; esac\n'
    '  [ -e "$d/device" ] || continue\n'
    '  echo "card ${d##*/} driver=$(basename "$(readlink "$d/device/driver")")'
    ' vendor=$(cat "$d/device/vendor") device=$(cat "$d/device/device")"\ndone\n'
    'for f in /dev/dri/*; do [ -e "$f" ] && echo "node $f"; done',
    "ros_nodes": _ROS_NODES,
    "ros_topics": "ros2 topic list -t --no-daemon",
    "ros_node_info": f"{_ROS_NODES} | head -n {MAX_NODES} | while IFS= read -r n; do\n"
    '  case "$n" in *\\\\*) continue ;; /*) ;; *) continue ;; esac\n'
    '  printf "@@NODE %s\\n" "$n"\n'
    '  timeout 8 ros2 node info "$n" --no-daemon </dev/null | sed "s/^@@/@ @/"\ndone',
    "ros2_control": "ros2 service call /controller_manager/list_hardware_interfaces "
    'controller_manager_msgs/srv/ListHardwareInterfaces "{}"',
}  # fmt: skip
_BUDGET: Final = {"services": 10, "ros_nodes": 15, "ros_topics": 15, "ros_node_info": 30,
                  "ros2_control": 15}  # fmt: skip
_DEFAULT_BUDGET: Final = 5


@dataclass(frozen=True)
class RosEnv:
    """The ROS side of a survey: validated ints and allowlisted names only."""

    domain_id: int | None = None  # None: the robot's own environment picks the domain
    rmw: str | None = None
    distro: str | None = None

    def __post_init__(self) -> None:
        number = self.domain_id
        if number is not None and (
            isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= 232
        ):
            raise ValueError("ROS_DOMAIN_ID must be an int 0-232")
        if self.rmw is not None and self.rmw not in RMWS:
            raise ValueError("unknown RMW_IMPLEMENTATION")
        if self.distro is not None and self.distro not in DISTROS:
            raise ValueError("unknown ROS distro")

    def preamble(self) -> str:
        # The outer script made ROS_LOG_DIR; without it rcl would log into ~/.ros/log.
        lines = ['[ -n "$ROS_LOG_DIR" ] || exit 0']
        if self.domain_id is not None:
            lines.append(f"ROS_DOMAIN_ID={self.domain_id}; export ROS_DOMAIN_ID")
        lines += [
            # Only this computer's own participants: a shared LAN and domain would otherwise
            # credit every other machine's nodes to this robot (Humble reads the second line).
            "ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST; export ROS_AUTOMATIC_DISCOVERY_RANGE",
            "ROS_LOCALHOST_ONLY=1; export ROS_LOCALHOST_ONLY",
        ]
        if self.rmw:
            lines.append(f"RMW_IMPLEMENTATION={self.rmw}; export RMW_IMPLEMENTATION")
        if self.distro:
            setup = f"/opt/ros/{self.distro}/setup.sh"
            lines += [f"[ -f {setup} ] || exit 0", f". {setup}"]
        else:
            lines += [
                f"for d in {' '.join(DISTROS)}; do",
                '  [ -f "/opt/ros/$d/setup.sh" ] && { . "/opt/ros/$d/setup.sh"; break; }',
                "done",
                "command -v ros2 >/dev/null || exit 0",
            ]
        lines.append('echo "DOMAIN=${ROS_DOMAIN_ID:-0}"')  # the domain this item really used
        return "\n".join(lines)


def script(items: Sequence[str], ros: RosEnv | None = None) -> str:
    """The survey script for the chosen items, in canonical order, fed to `/bin/sh -s`."""
    chosen = set(items)
    if not items or not all(isinstance(i, str) for i in items) or not chosen <= set(ITEMS):
        raise ValueError("unknown or empty survey item list")
    env = ros or RosEnv()
    parts = [_HEADER]
    if chosen & ROS_ITEMS:
        parts.append(_LOG_DIR)
    for item in ITEMS:
        if item not in chosen:
            continue
        body = _SNIPPETS[item]
        if item in ROS_ITEMS:
            body = f"{env.preamble()}\n{body}"
        budget = _BUDGET.get(item, _DEFAULT_BUDGET)
        parts.append(f"echo \"@@SOLUS {item}@@\"\nrun {budget} '{body}'\n")
    return "".join(parts)


# ---- restart and state: constant scripts, the unit is one DATA line --------------------------
# sh reads ahead of a script on stdin, so a bare second stdin line is lost; the data line is the
# body of a quoted here-document (no expansion), after the unit passed validation.

_UNIT: Final = re.compile(r"[A-Za-z0-9_@][A-Za-z0-9@._:-]{0,119}[.]service\Z")  # no leading "-"
_DATA_HEAD: Final = "read -r unit <<'SOLUS_DATA'\n"
_DATA_END: Final = "\nSOLUS_DATA\n"
_RUNTIME: Final = 'export XDG_RUNTIME_DIR="/run/user/$(id -u)"\n'


def _payload(unit: str, tail: str) -> bytes:
    if not isinstance(unit, str) or not _UNIT.fullmatch(unit):
        raise ValueError("invalid unit name")
    return f"{_DATA_HEAD}{unit}{_DATA_END}{tail}".encode("ascii")


def restart_payload(unit: str) -> bytes:
    return _payload(unit, f'{_RUNTIME}timeout 30 systemctl --user restart -- "$unit"\n')


#: The state script's own first line. A login shell's startup files may print before the script
#: does (recorded live 2026-11-21: a `.bashrc` that echoes made a running unit read "unknown"),
#: so only what follows this line is read; the journal lines after it cannot hold one.
STATE_MARK: Final = "@@SOLUS state@@"


def state_payload(unit: str, *, user: bool) -> bytes:
    flag = "--user " if user else ""
    tail = (
        f"{_RUNTIME if user else ''}"
        f'echo "{STATE_MARK}"\n'
        # without a bus, or on a timeout, is-active prints nothing: the line after the marker is
        # always the script's own, never the unit's first journal line
        f's=$(timeout 10 systemctl {flag}is-active -- "$unit" | head -n 1)\n'
        "printf '%s\\n' \"${s:-unknown}\"\n"
        f'timeout 10 journalctl {flag}-u "$unit" -n 20 --no-pager -o cat | head -c 8192'
        " | sed 's/^@@SOLUS/@@ SOLUS/'\n"
    )
    return _payload(unit, tail)


_STATES: Final = frozenset(
    {"active", "inactive", "failed", "activating", "deactivating", "reloading"}
)
_ANSI: Final = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
MAX_LOG_LINES: Final = 20
MAX_LOG_LINE: Final = 200
MAX_LOG_BYTES: Final = 4096


def parse_state(stdout: bytes) -> tuple[str, list[str]]:
    """(state, log lines) from a state_payload run. Log text is robot text: the caller must
    redact it (redact_value) and frame it as data before it reaches a card, a model or storage.
    Only what follows the script's own (last) STATE_MARK line is read; with none, nothing is."""
    text = "\n" + stdout.decode("ascii", "replace")
    _, marked, body = text.rpartition(f"\n{STATE_MARK}\n")
    first, _, rest = body[: 2 * 8192].partition("\n") if marked else ("", "", "")
    state = first.strip() if first.strip() in _STATES else "unknown"
    lines: list[str] = []
    for raw in _ANSI.sub("", rest).split("\n"):
        line = "".join(c for c in raw if " " <= c <= "~").strip()[:MAX_LOG_LINE]
        if line:
            lines.append(line)
    lines = lines[-MAX_LOG_LINES:]
    while sum(map(len, lines)) > MAX_LOG_BYTES:
        lines.pop(0)
    return state, lines


# ---- parsers ----------------------------------------------------------------------------------

Row = dict[str, str]
_MARK: Final = re.compile(r"@@SOLUS ([a-z0-9_]+)@@\Z")
_NAME_CHARS: Final = r"[A-Za-z0-9_.:+@-]"
_NODE: Final = re.compile(r"/[A-Za-z0-9_/]{1,200}\Z")
_TYPE: Final = re.compile(r"[A-Za-z0-9_]{1,64}/[a-z]{1,8}/[A-Za-z0-9_]{1,64}\Z")
_UNIT_LISTED: Final = re.compile(r"(?=.{1,128}\Z)[A-Za-z0-9_@][A-Za-z0-9@._:-]*[.]service\Z")
_KINDS: Final = frozenset(
    {
        "subscribers",
        "publishers",
        "service_servers",
        "service_clients",
        "action_servers",
        "action_clients",
    }  # fmt: skip
)
_IFACE: Final = re.compile(r"[A-Za-z0-9_./-]{1,128}\Z")
#: ROS's own two topics. Every ROS 2 graph has them (with no node running, the survey's own
#: `ros2` command makes them: recorded live 2026-11-21) and they say nothing about the robot, so
#: a survey names neither as a topic nor on a node (user decision 2026-11-21).
_ROS_OWN_TOPICS: Final = frozenset({"/rosout", "/parameter_events"})


def _free(value: str) -> str | None:
    """One printable ASCII line, clipped; None when it holds anything else."""
    value = value.strip()
    return value[:MAX_TEXT].rstrip() if value.isascii() and value.isprintable() else None


def _sections(stdout: bytes, items: Sequence[str]) -> dict[str, list[str]]:
    wanted = set(items)
    parts: dict[str, list[str]] = {i: [] for i in items}
    sizes = dict.fromkeys(items, 0)
    seen: set[str] = set()
    current: str | None = None
    for line in stdout[:MAX_TOTAL_BYTES].decode("ascii", "replace").split("\n"):
        mark = _MARK.match(line)
        if mark and mark[1] in wanted and mark[1] not in seen:
            current = mark[1]
            seen.add(current)
        elif current and sizes[current] + len(line) < MAX_ITEM_BYTES:
            sizes[current] += len(line) + 1
            parts[current].append(line)
    return parts


def _quoted(value: str) -> str:
    return value.strip().strip("\"'")


def _os(lines: list[str]) -> list[Row]:
    keys = {"ID": "id", "VERSION_ID": "version_id", "PRETTY_NAME": "name", "ARCH": "arch"}
    row: Row = {}
    checks = {"id": r"[a-z0-9._-]{1,32}", "version_id": r"[0-9A-Za-z._-]{1,32}",
              "arch": r"[A-Za-z0-9_]{1,32}", "name": r"[ -~]{1,64}"}  # fmt: skip
    for line in lines:
        key, _, value = line.partition("=")
        field = keys.get(key)
        if field is None:
            continue
        value = _quoted(value)
        if re.fullmatch(checks[field], value):
            row[field] = value
    return [row] if row else []


def _cpu(lines: list[str]) -> list[Row]:
    row: Row = {}
    for line in lines:
        found = re.match(r"(?:model name|Model)\s*:\s*(.*)", line)
        if found:
            if model := _free(found[1]):
                row["model"] = model
        elif cores := re.fullmatch(r"CORES=(\d{1,4})", line):
            row["cores"] = cores[1]
        elif mem := re.match(r"MemTotal:\s+(\d{1,12}) kB", line):
            row["mem_kb"] = mem[1]
    return [row] if row else []


def _ros_distro(lines: list[str]) -> list[Row]:
    return [{"distro": d} for d in map(str.strip, lines) if d in DISTROS]


def _services(lines: list[str]) -> list[Row]:
    rows: list[Row] = []
    for line in lines:
        f = line.split()
        if len(f) < 3 or f[0] not in ("system", "user") or f[2] != "loaded":
            continue
        if not _UNIT_LISTED.match(f[1]) or sum(r["scope"] == f[0] for r in rows) >= MAX_UNITS:
            continue
        state = f[3] if len(f) > 3 and f[3] in _STATES else "unknown"
        rows.append({"scope": f[0], "unit": f[1], "state": state})
    return rows


def _serial(lines: list[str]) -> list[Row]:
    rows = []
    for line in lines:
        found = re.search(
            rf"(?:^|\s)([A-Za-z0-9]{_NAME_CHARS}{{0,127}}) -> "
            r"(?:\.\./)+([A-Za-z0-9][A-Za-z0-9_.-]{0,31})\Z",
            line,
        )
        if found:
            rows.append({"name": found[1], "target": found[2]})
    return rows


def _names(pattern: str) -> Callable[[list[str]], list[Row]]:
    return lambda lines: [{"name": s} for s in map(str.strip, lines) if re.fullmatch(pattern, s)]


def _cameras(lines: list[str]) -> list[Row]:
    rows = []
    for line in lines:
        node, _, label = line.partition(" ")
        text = _free(label)
        if re.fullmatch(r"video\d{1,3}", node) and text:
            rows.append({"node": node, "name": text})
    return rows


def _gpu(lines: list[str]) -> list[Row]:
    rows = []
    for line in lines:
        card = re.fullmatch(
            r"card (card\d{1,2}) driver=([A-Za-z0-9_.-]{0,32}) "
            r"vendor=(0x[0-9a-f]{1,8}) device=(0x[0-9a-f]{1,8})",
            line,
        )
        # card* and renderD* only: /dev/dri also holds the by-path directory (recorded live)
        node = re.fullmatch(r"node (/dev/dri/(?:card|renderD)\d{1,3})", line)
        if card:
            keys = ("name", "driver", "vendor", "device")
            rows.append({"kind": "card", **dict(zip(keys, card.groups(), strict=True))})
        elif node:
            rows.append({"kind": "node", "path": node[1]})
    return rows


def _topics(lines: list[str]) -> list[Row]:
    rows = []
    for line in lines:
        found = re.fullmatch(r"(/[A-Za-z0-9_/]{1,200}) \[([^\]]*)\]", line.strip())
        if found and _TYPE.fullmatch(found[2]) and found[1] not in _ROS_OWN_TOPICS:
            rows.append({"name": found[1], "type": found[2]})
    return rows


def _node_info(lines: list[str]) -> list[Row]:
    rows: list[Row] = []
    node: str | None = None
    kind = ""
    nodes = 0
    for line in lines:
        if line.startswith("@@NODE "):
            name = line[7:]
            node = name if _NODE.fullmatch(name) and nodes < MAX_NODES else None
            nodes += node is not None
            kind = ""
        elif node is None:
            continue
        elif head := re.fullmatch(r"  ([A-Za-z]+(?: [A-Za-z]+)?):", line):
            name = head[1].lower().replace(" ", "_")
            kind = name if name in _KINDS else ""
        elif kind and (item := re.fullmatch(r"    (/[A-Za-z0-9_/]{1,200}): ([^ ]{1,140})", line)):
            if _TYPE.fullmatch(item[2]) and item[1] not in _ROS_OWN_TOPICS:
                rows.append({"node": node, "kind": kind, "name": item[1], "type": item[2]})
    return rows


def _control(lines: list[str]) -> list[Row]:
    text = "\n".join(lines)
    command, _, state = text.partition("state_interfaces=")
    rows = []
    for kind, chunk in (("command", command), ("state", state)):
        for name, avail, claimed in re.findall(
            r"HardwareInterface\(name='([^']{1,128})', (?:data_type='[^']{0,64}', )?"
            r"is_available=(True|False), "
            r"is_claimed=(True|False)\)",
            chunk,
        ):
            if _IFACE.fullmatch(name):
                rows.append({"kind": kind, "name": name, "available": avail.lower(),
                             "claimed": claimed.lower()})  # fmt: skip
    return rows


_PARSERS: Final[dict[str, Callable[[list[str]], list[Row]]]] = {
    "os": _os, "cpu": _cpu, "ros_distro": _ros_distro, "services": _services,
    "serial_by_id": _serial, "can": _names(r"(?:can|vcan|slcan)\d{1,3}"),
    "i2c": _names(r"i2c-\d{1,3}"), "cameras": _cameras, "gpu": _gpu,
    "ros_nodes": _names(_NODE.pattern), "ros_topics": _topics, "ros_node_info": _node_info,
    "ros2_control": _control,
}  # fmt: skip


def _domain(lines: list[str]) -> int | None:
    """The ROS domain a ROS item used: only its FIRST line counts (the script prints it first)."""
    found = re.fullmatch(r"DOMAIN=([0-9]{1,3})", lines[0]) if lines else None
    return int(found[1]) if found and int(found[1]) <= 232 else None


def parse_survey(stdout: bytes, items: Sequence[str]) -> dict[str, Any]:
    """Bounded rows per requested item (512 rows and 64 KiB each, 512 KiB of rows in all), plus
    `ros_domain` (an int 0-232) when a ROS item reported the domain it looked at."""
    result: dict[str, Any] = {}
    total = 0
    for item, lines in _sections(stdout, items).items():
        if item in ROS_ITEMS and "ros_domain" not in result and (d := _domain(lines)) is not None:
            result["ros_domain"] = d
        kept: list[Row] = []
        size = 0
        for row in _PARSERS[item](lines)[:MAX_ROWS]:
            size += sum(len(k) + len(v) for k, v in row.items())
            if size > MAX_ITEM_BYTES or total + size > MAX_TOTAL_BYTES:
                break
            kept.append(row)
        total += sum(sum(len(k) + len(v) for k, v in r.items()) for r in kept)
        result[item] = kept
    return result
