"""The five live ROS 2 reads as the model sees them (SOLUSDEV-321 P6, R131; SOLUSDEV-326 P5;
docs/api/code-command-execution.md §12).

`live_graph_tool` wraps the five bridge reads, keyed on the composed name AND the unconfirmed
gate, both every time (the `link_environment` rule).

- **The model never chooses the ROS settings** (user decision 2026-11-18). The schema the model
  sees (`READS`) holds names and a profile only; a call carrying anything else is refused before
  any fork call. The wrapper adds `domain_id` and `rmw_implementation` from the settings of the
  turn's own project, read under its team, and leaves an unset one out.
- **The two listings** (`LIVE_TOOLS`) reach the model unchanged. Then, never failing the call,
  the wrapper re-applies the ROS name grammar (`ros_edges.live_names`) and raises this project's
  standing inferred edges through `ros_edges.confirm_live` under the project lock; a listed name
  no edge carries writes nothing. The event `ros.live_confirmed {tool, seen, bumped}` carries
  counts only.
- **The three single reads** (`code.ros2_node_info`, `code.ros2_param_get`,
  `code.ros2_topic_echo`) are rebuilt from the companion's answer, which is untrusted: known
  keys only, names from the call, text and node rows through `redact_text`, URL userinfo
  masked, a secret-named parameter's value masked (T26), an echo's secret-named fields masked
  and the whole message of a secret-named topic (T28), and the whole answer cut to fit
  `RESULT_BUDGET` so `prompt.contain_result` never cuts its JSON. That chokepoint then
  frames it as data like every other tool result.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable
from typing import Annotated, Any, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.prompt import TOOL_RESULT_CAP
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import Tool, ToolException
from solus_api.agent.tools.untrusted import _SECRET_KEY, REDACTED, redact_text
from solus_api.graph.inference import ros_edges
from solus_api.models import Project, User
from solus_api.services.events import emit_event
from solus_api.services.solus_graph import lock_project

logger = logging.getLogger("solus.agent.tools.ros_live")

#: The composed bridge name → (the answer's list key, the evidence `ref`).
LIVE_TOOLS: Final = {
    "code.ros2_nodes": ("nodes", "ros2 node list"),
    "code.ros2_topics": ("topics", "ros2 topic list"),
}
EVENT: Final = "ros.live_confirmed"

#: The fork's own grammar (`ros2_reads.ROS_NAME` / `PARAMETER_NAME`), fully qualified.
_ROS_NAME: Final = r"^/[A-Za-z_][A-Za-z0-9_/]*$"
_RosName = Annotated[str, Field(max_length=256, pattern=_ROS_NAME)]
_Parameter = Annotated[
    str, Field(max_length=256, pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
]


class ReadArgs(BaseModel):
    """What the model may send to any of the five reads: no domain, no middleware."""

    model_config = ConfigDict(extra="forbid", strict=True)
    profile: str | None = Field(default=None, max_length=32)


class NodeInfoArgs(ReadArgs):
    node: _RosName


class ParamGetArgs(ReadArgs):
    node: _RosName
    parameter: _Parameter


class TopicEchoArgs(ReadArgs):
    topic: _RosName


#: The composed bridge name → the model-facing arguments.
READS: Final[dict[str, type[ReadArgs]]] = {
    "code.ros2_nodes": ReadArgs,
    "code.ros2_topics": ReadArgs,
    "code.ros2_node_info": NodeInfoArgs,
    "code.ros2_param_get": ParamGetArgs,
    "code.ros2_topic_echo": TopicEchoArgs,
}
#: The project setting → the fork argument it becomes.
_FORK_SETTINGS: Final = {"ros_domain_id": "domain_id", "ros_middleware": "rmw_implementation"}
REFUSED_ARGS: Final = (
    "arguments refused: send only this tool's listed fields. The ROS domain and middleware "
    "come from the project's settings"
)

#: One answer's ceiling as `prompt.contain_result` encodes it, with room for its envelope.
RESULT_BUDGET: Final = TOOL_RESULT_CAP - 400
_VALUE_CHARS: Final = 2000
_REASON_CHARS: Final = 200
_ROWS: Final = 512
_NODE_LISTS: Final = (
    "publishers",
    "subscribers",
    "service_servers",
    "service_clients",
    "action_servers",
    "action_clients",
)
_NAME = re.compile(_ROS_NAME)
_TYPE = re.compile(r"[A-Za-z0-9_/]{1,256}")
#: Whole words of a parameter name that mark a secret, beside the label list every tool result
#: is held to (`untrusted._SECRET_KEY`). Words, so `keyframe` and `bypass` are not secrets.
_SECRET_WORDS: Final = frozenset(
    {"key", "psk", "pass", "passphrase", "pwd", "jwt", "bearer", "auth", "session", "apikey"}
)
#: Where a parameter name breaks into words: `.`, `_` and a case change (`authKey`, `SSHKey`).
_WORD_BREAK: Final = re.compile(r"[._]|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
#: One line of `ros2 topic echo` YAML that opens with a field name, after any `- ` of a sequence
#: item: the indentation, the name, and the value when one is on the line (T28).
# ponytail: rosidl field names are identifiers, so a quoted key and a key inside a flow mapping
# or a string value (`data: '{"psk": "x"}'`) are not seen. Parse the YAML if that ever leaks.
_FIELD: Final = re.compile(r"([ \t]*(?:-[ \t]+)*)([A-Za-z_][A-Za-z0-9_]*):(?:[ \t\r]+(.*))?")
#: The userinfo of a URL (`scheme://user:pass@host`), masked in every text of a single read. It
#: runs to the authority's LAST `@`, as urllib splits it, so a raw `@` in a password is masked.
#: It also ends at `...`, the marker rosidl leaves when `--truncate-length` cuts a string field
#: before the `@`; a host that ends at an ellipsis is masked too, which errs on the safe side.
# ponytail: a password holding a raw `/`, `?` or `#` (RFC-invalid; urllib rejects it too) ends
# the match and is not masked. Nor is an authority the fork cut with NO marker (a parameter
# value at 2000 characters, an echo message at 8000 bytes): the text then ends inside the
# userinfo with nothing to tell it from a host. Upgrade: have the fork mark its own cuts.
_USERINFO: Final = re.compile(r"(?<=://)[^\s/?#]+(?=@|\.\.\.)")


def live_graph_tool(
    tool: Tool,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    team_id: uuid.UUID,
) -> Tool:
    """`tool` itself unless it is one of the five live reads AND unconfirmed."""
    if tool.descriptor.name not in READS or tool.descriptor.requires_confirmation:
        return tool
    return LiveGraphTool(tool, sessions, project_id, user_id=user_id, team_id=team_id)


class LiveGraphTool:
    """A live ROS read: the project's settings in, a listing's standing edges raised, a single
    read's answer rebuilt."""

    def __init__(
        self,
        tool: Tool,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        *,
        user_id: uuid.UUID,
        team_id: uuid.UUID,
    ) -> None:
        self._tool = tool
        self._sessions = sessions
        self._project_id = project_id
        self._user_id = user_id
        self._team_id = team_id
        self._descriptor = tool.descriptor.model_copy(
            update={"params": READS[tool.descriptor.name].model_json_schema()}
        )

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        name = self.descriptor.name
        try:
            call = READS[name].model_validate(args)
        except ValidationError:
            # Fixed text: a refused value is never echoed.
            raise ToolException(REFUSED_ARGS, code=ToolErrorCode.INVALID_ARGS) from None
        answer = await self._tool.invoke(
            {**call.model_dump(exclude_none=True), **await self._ros_settings()}
        )
        if name not in LIVE_TOOLS:
            return _SHAPERS[name](answer if isinstance(answer, dict) else {}, call)
        try:
            await self._raise_standing(answer)
        except Exception as exc:  # noqa: BLE001 — the answer stands whatever the raise does
            logger.warning(
                "ros live confirmation failed tool=%s project=%s (%s)",
                name,
                self._project_id,
                type(exc).__name__,
            )
        return answer

    async def _ros_settings(self) -> dict[str, Any]:
        """The fork arguments this turn's project sets, read under its team; unset ones left out."""
        from solus_api.schemas import ProjectSettings

        async with self._sessions() as session:
            stored = await session.scalar(
                select(Project.settings).where(
                    Project.id == self._project_id,
                    Project.team_id == self._team_id,
                    Project.deleted_at.is_(None),
                )
            )
        if stored is None:
            raise ToolException("project not found", code=ToolErrorCode.NOT_FOUND)
        try:
            settings = ProjectSettings.model_validate(stored).model_dump(exclude_none=True)
        except ValidationError:
            raise ToolException("the project's ROS settings are not valid") from None
        return {_FORK_SETTINGS[key]: value for key, value in settings.items()}

    async def _raise_standing(self, answer: dict[str, Any]) -> None:
        key, ref = LIVE_TOOLS[self.descriptor.name]
        listed = answer.get(key) if answer.get("ok") is True else None
        if not isinstance(listed, list) or not listed:
            return
        nodes, topics = _listed_names(key, listed)
        async with self._sessions() as session:
            await lock_project(session, self._project_id)
            bumped = await ros_edges.confirm_live(
                session, self._project_id, ref=ref, nodes=nodes, topics=topics
            )
            user = await session.get(User, self._user_id)
            if user is not None:
                emit_event(
                    session,
                    user=user,
                    event_type=EVENT,
                    team_id=self._team_id,
                    project_id=self._project_id,
                    payload={
                        "tool": self.descriptor.name,
                        "seen": len(nodes) + len(topics),
                        "bumped": bumped,
                    },
                )
            await session.commit()


def _listed_names(key: str, listed: list[Any]) -> tuple[list[str], dict[str, str | None]]:
    """One listing's grammar-checked names: the nodes, or each topic with its live type."""
    if key == "nodes":
        return ros_edges.live_names(listed), {}
    typed = {
        item["name"]: item.get("type")
        for item in listed
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    kept = set(ros_edges.live_names(typed))
    return [], {
        name: kind if isinstance(kind, str) else None
        for name, kind in typed.items()
        if name in kept
    }


def _size(value: Any) -> int:
    """`value` as `prompt._encode` writes it: compact ASCII JSON with `<` escaped."""
    return len(json.dumps(value, separators=(",", ":")).replace("<", "\\u003c"))


def _text(value: Any, cap: int) -> str | None:
    return redact_text(_USERINFO.sub(REDACTED, value))[:cap] if isinstance(value, str) else None


def _tail(answer: dict[str, Any]) -> dict[str, Any]:
    """The two fields every answer ends with; anything but a plain `false` reads as truncated."""
    return {
        "truncated": answer.get("truncated") is not False,
        "reason": _text(answer.get("reason"), _REASON_CHARS),
    }


def _fit(out: dict[str, Any], key: str) -> dict[str, Any]:
    """`out` with its one long text cut until the encoded answer fits the budget. One character
    encodes to at most 12 (an astral one is two `\\uXXXX`), so no step cuts more than it must."""
    while (over := _size(out) - RESULT_BUDGET) > 0 and out[key]:
        out = {**out, key: out[key][: -max(1, over // 12)], "truncated": True}
    return out


def _secret_name(parameter: str) -> bool:
    # Both splits: at case changes (`authKey`), and lowercased first so a case change inside a
    # secret word (`kEy`, `robot.AuTh`) does not break the word apart.
    words = {word.lower() for word in _WORD_BREAK.split(parameter)}
    words |= set(re.split(r"[._]", parameter.lower()))
    return bool(words & _SECRET_WORDS) or _SECRET_KEY.search(parameter) is not None


def _mask_fields(text: str) -> str:
    """An echoed message with the value of every secret-named field masked, and every line
    beneath such a field (a nested message, a sequence, a folded or block scalar) until the
    indentation returns to the field's own. Sequence items sit at their key's indentation.
    Only the secret-named field's own line keeps a name: a line beneath it that reads as a
    field can be a continuation line of a quoted scalar, so it is masked whole."""
    lines: list[str] = []
    # The column of the secret-named field whose lines are masked. It starts at 0: rosidl's YAML
    # opens at column 0, so lines before the first top-level one sit beneath a field the fork's
    # 16 KiB tail cut away, and nothing says that field was not secret-named.
    under: int | None = 0
    for line in text.split("\n"):
        # Any whitespace is indentation: rosidl writes U+2028/U+2029 raw inside a quoted scalar,
        # so a continuation line can open with one before its spaces.
        indent = len(line) - len(line.lstrip())
        beneath = indent > (under or 0) or (indent == under and line[indent:].startswith("-"))
        if line.strip() and not beneath:
            under = None
        field = _FIELD.fullmatch(line)
        if under is None and field is not None and _secret_name(field[2]):
            under = len(field[1])
            if (field[3] or "").strip():
                line = f"{field[1]}{field[2]}: {REDACTED}"
        elif under is not None and line.strip():
            line = line[: len(line) - len(line.lstrip())] + REDACTED
        lines.append(line)
    return "\n".join(lines)


def _rows(listed: Any) -> list[dict[str, str]]:
    """The well-formed `{name, type}` rows of one list of a node's answer, redacted: a name can
    spell a known secret format inside the grammar."""
    return [
        {"name": redact_text(row["name"]), "type": redact_text(row["type"])}
        for row in (listed if isinstance(listed, list) else [])
        if isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and isinstance(row.get("type"), str)
        and len(row["name"]) <= 256
        and _NAME.fullmatch(row["name"])
        and _TYPE.fullmatch(row["type"])
    ][:_ROWS]


def _node_info(answer: dict[str, Any], call: Any) -> dict[str, Any]:
    lists = {key: _rows(answer.get(key)) for key in _NODE_LISTS}
    out = {"ok": answer.get("ok") is True, "node": call.node, **lists, **_tail(answer)}
    size = _size(out)
    while size > RESULT_BUDGET and any(lists.values()):
        longest = max(lists.values(), key=len)  # rows leave the longest list first
        size -= _size(longest.pop()) + 1
        out["truncated"] = True
    return out


def _param_get(answer: dict[str, Any], call: Any) -> dict[str, Any]:
    value = _text(answer.get("value"), _VALUE_CHARS)
    if value is not None and _secret_name(call.parameter):
        value = REDACTED
    out = {
        "ok": answer.get("ok") is True,
        "node": call.node,
        "parameter": call.parameter,
        "type": _text(answer.get("type"), 64),
        "value": value,
        **_tail(answer),
    }
    return _fit(out, "value")


def _topic_echo(answer: dict[str, Any], call: Any) -> dict[str, Any]:
    message = answer.get("message")
    if isinstance(message, str):
        secret_topic = any(_secret_name(part) for part in call.topic.split("/"))
        message = REDACTED if secret_topic else _text(_mask_fields(message), TOOL_RESULT_CAP)
    else:
        message = None
    out = {
        "ok": answer.get("ok") is True and message is not None,
        "topic": call.topic,
        "message": message,
        **_tail(answer),
    }
    return _fit(out, "message")


#: A single read's answer rebuilt from the companion's (untrusted) one and the validated call.
_SHAPERS: Final[dict[str, Callable[[dict[str, Any], Any], dict[str, Any]]]] = {
    "code.ros2_node_info": _node_info,
    "code.ros2_param_get": _param_get,
    "code.ros2_topic_echo": _topic_echo,
}
