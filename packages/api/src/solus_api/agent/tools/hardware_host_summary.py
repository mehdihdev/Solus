"""The survey answer SOL reads (SOLUSDEV-326 P6-T8): a parsed survey for the graph writer and a
compact, capped, masked summary for the model. Robot text is data: masked, then cut to one line."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from solus_api.agent.cards import single_line
from solus_api.agent.tools.hardware_onboarding import (  # noqa: PLC2701
    RESULT_BUDGET,
    _encoded_length,
)
from solus_api.agent.tools.untrusted import redact_text
from solus_api.hardware.ssh_host_survey import ParsedSurvey, SurveyNode, SurveyTopic

MAX_SERVICES: Final = 20  # shown per scope: user units first, then system units
_LINE: Final = 60
# a service line is `scope unit state`: a unit name is up to 128 characters and the model must
# name it whole
_UNIT_LINE: Final = 150
_NODE_LINE: Final = 200
_FIRST: Final = 8
_MAX_NAMES: Final = 512
_NODE_ITEMS: Final = frozenset({"ros_nodes", "ros_topics", "ros_node_info"})


def _host_text(value: object, cap: int = _LINE) -> str:
    """Robot text as one printable line: masked first, then cut (a cut cannot hide a secret)."""
    return single_line(redact_text(str(value)), cap)


Rows = Mapping[str, Sequence[Mapping[str, str]]]


def _host_parsed(rows: Rows) -> ParsedSurvey:
    """The parsed survey as `record_survey` takes it: OS, distro, nodes with what each publishes
    and subscribes, and the topics with their types (all re-checked there)."""
    os_row = (rows.get("os") or [{}])[0]
    name = os_row.get("name") or " ".join(
        part for part in (os_row.get("id"), os_row.get("version_id")) if part
    )
    distros = rows.get("ros_distro") or [{}]
    nodes: dict[str, dict[str, list[str]]] = {
        row["name"]: {"publishes": [], "subscribes": []} for row in rows.get("ros_nodes", [])
    }
    for info in rows.get("ros_node_info", []):
        lists = nodes.setdefault(info["node"], {"publishes": [], "subscribes": []})
        side = {"publishers": "publishes", "subscribers": "subscribes"}.get(info["kind"])
        if side:
            lists[side].append(info["name"])
    return ParsedSurvey(
        os=name or None,
        ros_distro=distros[0].get("distro"),
        nodes=[
            SurveyNode(
                name=n,
                publishes=lists["publishes"][:_MAX_NAMES],
                subscribes=lists["subscribes"][:_MAX_NAMES],
            )
            for n, lists in list(nodes.items())[:_MAX_NAMES]
        ],
        topics=[
            SurveyTopic(name=r["name"], type=r.get("type")) for r in rows.get("ros_topics", [])
        ],
    )


def _os_line(row: Mapping[str, str]) -> str:
    named = row.get("name") or f"{row.get('id', '')} {row.get('version_id', '')}"
    return _host_text(f"{named} {row.get('arch', '')}".strip())


def _cpu_line(row: Mapping[str, str]) -> str:
    mem = row.get("mem_kb", "")
    parts = [row.get("model"), f"{row['cores']} cores" if "cores" in row else None]
    parts.append(f"{int(mem) // 1024} MiB" if mem.isdigit() else None)
    return _host_text(", ".join(p for p in parts if p))


#: item → (how many of its rows to show, one row as a line)
_LISTED: Final[dict[str, tuple[int, Callable[[Mapping[str, str]], str]]]] = {
    "ros_distro": (4, lambda r: r["distro"]),
    "services": (MAX_SERVICES, lambda r: f"{r['scope']} {r['unit']} {r.get('state', 'unknown')}"),
    "serial_by_id": (_FIRST, lambda r: f"{r['name']} -> {r['target']}"),
    "can": (_FIRST, lambda r: r["name"]),
    "i2c": (_FIRST, lambda r: r["name"]),
    "cameras": (_FIRST, lambda r: f"{r['node']} {r['name']}"),
    "gpu": (4, lambda r: f"{r.get('name', r.get('path', ''))} {r.get('driver', '')}".strip()),
    "ros2_control": (12, lambda r: f"{r['kind']} {r['name']}"),
}


def _shown_services(rows: Sequence[Mapping[str, str]]) -> list[Mapping[str, str]]:
    """User units first, then system units, each scope under its own cap: a user unit (the only
    kind SOL restarts) is never crowded out by the many system ones."""
    user = [r for r in rows if r.get("scope") == "user"]
    system = [r for r in rows if r.get("scope") != "user"]
    return [*user[:MAX_SERVICES], *system[:MAX_SERVICES]]


def _host_summary(
    rows: Rows, items: Sequence[str], *, ros_domain: int | None = None, dropped: int = 0
) -> dict[str, Any]:
    """A compact summary of a survey: one capped line per fact, the first names of the long
    lists, the counts of the rest; the ROS domain the survey looked at, and how many names and
    edges the graph left out at a cap (`dropped`)."""
    value: dict[str, Any] = {"dropped": dropped}
    if "os" in items and rows.get("os"):
        value["os"] = _os_line(rows["os"][0])
    if "cpu" in items and rows.get("cpu"):
        value["cpu"] = _cpu_line(rows["cpu"][0])
    for item, (limit, make) in _LISTED.items():
        if item in items:
            cap = _UNIT_LINE if item == "services" else _LINE
            listed = rows.get(item, [])
            shown = _shown_services(listed) if item == "services" else listed[:limit]
            value[item] = [_host_text(make(r), cap) for r in shown]
    if "services" in items:
        value["services_total"] = len(rows.get("services", []))
    if _NODE_ITEMS & set(items):
        names = [r["name"] for r in rows.get("ros_nodes", [])] or sorted(
            {r["node"] for r in rows.get("ros_node_info", [])}
        )
        topics = [r["name"] for r in rows.get("ros_topics", [])]
        value["ros"] = {
            "nodes": len(names),
            "topics": len(topics),
            "first_nodes": [_host_text(n, _NODE_LINE) for n in names[:_FIRST]],
            "first_topics": [_host_text(t, _NODE_LINE) for t in topics[:_FIRST]],
        }
        if ros_domain is not None:
            value["ros"]["domain"] = ros_domain
    return _within_budget(value)


def _longest(value: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    held = [(value, k) for k, v in value.items() if isinstance(v, list) and v]
    ros = value.get("ros")
    if isinstance(ros, dict):
        held += [(ros, k) for k, v in ros.items() if isinstance(v, list) and v]
    return max(held, key=lambda found: len(found[0][found[1]]), default=None)


def _within_budget(value: dict[str, Any]) -> dict[str, Any]:
    """`value` with its longest lists halved until it encodes within the answer budget; how many
    entries were left out is `more`."""
    cut = 0
    while _encoded_length(value) > RESULT_BUDGET and (longest := _longest(value)) is not None:
        holder, key = longest
        keep = len(holder[key]) // 2
        cut += len(holder[key]) - keep
        holder[key] = holder[key][:keep]
    return {**value, "more": cut}
