"""SOLUSDEV-326 P6-T8 — SOL's reads of a robot computer reached over SSH.

Four tools, none gated (they change nothing on the robot; they record what they read):

- `hardware.find_hosts` — computers Solus could connect to: this project's pinned ones first, then
  what the machine's own SSH config and local network show. Connects to nothing.
- `hardware.survey_host` — one fixed survey script on a pinned computer, recorded on its robot.
- `hardware.find_host_code` — repositories, workspaces and services on its approved folders.
- `hardware.read_host_file` — one text file under an approved folder, redacted, paged.

Every one runs only for the owner of this API's machine, on a brain the caller connected, under the
key the BRAIN RECORD names: a brain id, a fingerprint, an address, a user or a port never comes from
a model argument, and a pin that is missing or changed refuses before the robot is touched. Every
refusal is one fixed Solus sentence per outcome, never ssh's words. Everything a robot says (OS and
camera names, node names, paths, branches, file text) is untrusted DATA: masked, cut to one line (or
a page), returned as a value, and never in a working line. Host calls block: they run off-loop.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import posixpath
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, TypeVar

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from solus_api.agent.tools.hardware_host_summary import _host_parsed, _host_summary, _host_text
from solus_api.agent.tools.hardware_onboarding import (  # noqa: PLC2701
    _UUID,
    RESULT_BUDGET,
    _encoded_length,
    _fitted,
    _HardwareRead,
    _tool_refusal,
)
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import redact_text, redact_value
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY
from solus_api.hardware.ssh_host_facts import ApprovedFolders, SshFacts, host_label
from solus_api.hardware.ssh_host_survey import record_code, record_survey
from solus_api.hardware.ssh_hosts import (  # noqa: PLC2701
    HOSTS,
    _brain,
    require_owner,
    target,
)
from solus_api.hardware.ssh_hosts import (
    _approvable as _approvable_folder,
)
from solus_api.hardware.topology import MARKER, MEMBERSHIP
from solus_api.models import GraphEdge, GraphEntity, Project, User
from solus_api.services.events import emit_event

FIND_HOSTS: Final = "hardware.find_hosts"
SURVEY_HOST: Final = "hardware.survey_host"
FIND_HOST_CODE: Final = "hardware.find_host_code"
READ_HOST_FILE: Final = "hardware.read_host_file"
HOST_READS: Final = (FIND_HOSTS, SURVEY_HOST, FIND_HOST_CODE, READ_HOST_FILE)
#: The survey's items (`livebench.deploy.ssh_survey.ITEMS`; a test holds the two equal): this
#: API does not import livebench at module level.
SURVEY_ITEMS: Final = (
    "os", "cpu", "ros_distro", "services", "serial_by_id", "can", "i2c", "cameras", "gpu",
    "ros_nodes", "ros_topics", "ros_node_info", "ros2_control",
)  # fmt: skip
#: The survey's RMW choices (`livebench.deploy.ssh_survey.RMWS`; a test holds the two equal).
SURVEY_RMWS: Final = ("rmw_fastrtps_cpp", "rmw_cyclonedds_cpp", "rmw_connextdds", "rmw_zenoh_cpp")
MAX_ROS_DOMAIN: Final = 232
READ_MAX_BYTES: Final = 256 * 1024
PAGE_CHARS: Final = 3000
MAX_ROOTS: Final = 4
_LABEL: Final = 80
_PINNED_LISTED: Final = 20
_TARGET_KEYS: Final = ("brain_id", "host", "user", "port")
#: A file or folder named so is never read, whatever folder it is in (secrets, build output, logs
#: and recordings), matched against every part of the path below the approved folder.
_SKIPPED: Final = (
    ".ssh", ".gnupg", ".git", "build", "install", "log", ".env*", "*.pem", "*.key", "id_*",
    "credentials*", "*.log", "*.bag", "*.mcap", "*.db3", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "*.ppk", ".*history",
)  # fmt: skip
#: Judged against the file's own name only: every shell, REPL and editor history file, while a
#: source folder such as `trajectory_history/` stays readable (automated review 2026-11-20).
_SKIPPED_FILES: Final = ("*history", ".histfile", ".viminfo", ".lesshst")

#: One Solus sentence per `RemoteHostError.outcome`: never the robot's or ssh's words.
SENTENCES: Final = {
    "host_keys_unreadable": "Solus cannot read its saved robot host keys, so it connects to no "
    "robot computer.",
    "host_key_changed": "The host key changed: nothing runs on this computer under its pinned key. "
    "If it was reinstalled, connect to it again (hardware.connect_host): its new key is a new "
    "computer to trust",
    "auth_refused": "The robot computer refused the login; check that your SSH key is loaded in "
    "your SSH agent.",
    "too_many_keys": "The robot computer refused the login after too many SSH keys were offered.",
    "unreachable": "Solus could not reach the robot computer over SSH.",
    "agent_missing": "Install the agent first (hardware.install_agent)",
    "agent_mismatch": "The Solus helper on the robot computer is not the expected version.",
    "busy": "That device is in use by another program on the robot computer.",
    "not_found": "That file, folder or device is not on the robot computer.",
    "refused": "The robot computer refused the request.",
    "protocol": "The Solus helper on the robot computer answered unexpectedly, so Solus closed the "
    "connection.",
    "timeout": "The robot computer took too long to answer.",
}
#: Text that is a credential however it is masked: a private key (JSON-escaped or not) or URL
#: userinfo (`://user:secret@host`, any length, user may be empty). A file holding one is refused
#: whole, never masked. Linear: possessive runs stop at the next `/`, so scans never overlap.
_CREDENTIAL: Final = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY|(?:://|:\\/\\/)[^\s/@:]*+:[^\s/@]++@"
)
#: A home folder itself (any account), case-folded: the same folder on a case-insensitive disk.
_HOME_FOLDER: Final = re.compile(r"/(?:home|users|var/home)(?:/[^/]+)?|/(?:private/)?(?:var/)?root")
_NOT_PINNED: Final = (
    "This computer's host key is not pinned: connect to it first (hardware.connect_host)"
)
_CODES: Final = {
    "host_key_changed": ToolErrorCode.UNAUTHORIZED,
    "auth_refused": ToolErrorCode.UNAUTHORIZED,
    "too_many_keys": ToolErrorCode.UNAUTHORIZED,
    "not_found": ToolErrorCode.NOT_FOUND,
    "timeout": ToolErrorCode.TIMEOUT,
    "refused": ToolErrorCode.TOOL_ERROR,
    "protocol": ToolErrorCode.TOOL_ERROR,
}
_RETRYABLE: Final = frozenset({"busy", "timeout", "unreachable"})
_FOLDERS: Final = TypeAdapter(ApprovedFolders)
T = TypeVar("T")
logger = logging.getLogger(__name__)


def _host_outcome_error(outcome: str) -> ToolException:
    return ToolException(
        SENTENCES[outcome],
        code=_CODES.get(outcome, ToolErrorCode.UNAVAILABLE),
        retryable=outcome in _RETRYABLE,
    )


def _approvable(path: str) -> str:
    """The shared folder check, and a home folder itself is too broad as well."""
    clean = _approvable_folder(path)
    if _HOME_FOLDER.fullmatch(clean.rstrip("/").lower()):
        raise APIError(422, "validation_error", "That folder is too broad to approve")
    return clean


def _screened(text: str) -> str | None:
    """`text` masked, or None when it holds a credential (refused whole). Runs off the loop."""
    return None if _CREDENTIAL.search(text) else redact_text(text)


def _bad_arg(message: str) -> ToolException:
    return ToolException(message, code=ToolErrorCode.INVALID_ARGS)


class _HostRead(_HardwareRead):
    """A read of one robot computer: gated as the caller, the robot reached off-loop."""

    def _hosts(self) -> Any:
        return self.local.hosts()

    async def _gate(
        self, session: AsyncSession, host_id: object
    ) -> tuple[dict[str, Any], str, uuid.UUID]:
        """The runner's target and the pinned fingerprint of the caller's own brain, from the
        record: the owner gate, visibility and `ssh.by` are `target`'s."""
        try:
            brain_id = uuid.UUID(str(host_id))
        except ValueError:
            raise _bad_arg("host_id is not a robot computer id") from None
        try:
            spec, fingerprint = await target(
                session, self.project_id, self.user_id, self.local, brain_id
            )
        except APIError as exc:
            raise _tool_refusal(exc) from None
        return {key: spec[key] for key in _TARGET_KEYS}, fingerprint, brain_id

    async def _off_loop(self, call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        try:
            return await asyncio.to_thread(call, *args, **kwargs)
        except Exception as exc:
            from livebench.remote.host import RemoteHostError  # imported on use, as the API does

            if isinstance(exc, RemoteHostError):
                raise _host_outcome_error(exc.outcome) from None
            raise

    async def _pinned(self, brain_id: uuid.UUID, fingerprint: str) -> None:
        """Refuse, before any connection, a computer with no pin or another key than its record."""
        held = await self._off_loop(self._hosts().pinned, str(brain_id))
        if held is None:
            logger.info("host read refused: not pinned brain=%s", brain_id)
            raise ToolException(_NOT_PINNED, code=ToolErrorCode.UNAUTHORIZED)
        if held.get("fingerprint") != fingerprint:
            logger.warning("host read refused: host_key_changed brain=%s", brain_id)
            raise _host_outcome_error("host_key_changed")

    async def _regate(self, session: AsyncSession, brain_id: uuid.UUID, fingerprint: str) -> User:
        """The owner gate again in the request that records (a record must never outlive the
        gate), and the key still the one just used."""
        _, now, _ = await self._gate(session, brain_id)
        user = await session.get(User, self.user_id)
        if user is None or now != fingerprint:
            raise _host_outcome_error("host_key_changed")
        return user

    async def _emit(self, session: AsyncSession, event: str, payload: dict[str, Any]) -> None:
        user = await session.get(User, self.user_id)
        project = await session.get(Project, self.project_id)
        if user is not None and project is not None:
            emit_event(
                session,
                user=user,
                event_type=event,
                team_id=project.team_id,
                project_id=self.project_id,
                payload=payload,
            )


# --------------------------------------------------------------------------- find_hosts


class FindHosts(_HostRead):
    name = FIND_HOSTS
    description = (
        "Robot computers Solus could connect to over SSH: this project's pinned ones first "
        "(brain_id, label, last address), then candidates from this computer's SSH config and "
        "the local network (candidate_id, to connect with hardware.connect_host). Connects to "
        "nothing. Give name to look for one host."
    )
    params = {
        "type": "object",
        "properties": {"name": {"type": "string", "maxLength": 64}},
        "additionalProperties": False,
    }
    timeout = 20.0

    def working(self, args: dict[str, Any]) -> str:
        return "Looking for robot computers Solus can connect to"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        named: str | None = None
        if "name" in args:
            try:
                named = host_label(args["name"])
            except ValueError:
                raise _bad_arg("name is not a host name or address") from None
        async with self.sessions() as session:
            try:
                await require_owner(session, self.project_id, self.user_id, self.local)
            except APIError as exc:
                raise _tool_refusal(exc) from None
            pinned = await self._pinned_rows(session)
        found = await self._off_loop(self._hosts().find_hosts, named=named)
        candidates = {f"c{uuid.uuid4().hex[:12]}": row for row in found}
        shown = _fitted(
            {"candidates": [*pinned, *(self._row(i, row) for i, row in candidates.items())]},
            "candidates",
        )
        for row in shown["candidates"]:
            if row["source"] != "pinned":
                kept = candidates[row["candidate_id"]]
                HOSTS.put_candidate(self.project_id, self.user_id, row["candidate_id"], kept)
        sources = sorted({row["source"] for row in shown["candidates"]})
        async with self.sessions() as session:
            payload = {"count": len(shown["candidates"]), "sources": sources}
            await self._emit(session, "hardware.hosts_found", payload)
            await session.commit()
        return shown

    async def _pinned_rows(self, session: AsyncSession) -> list[dict[str, Any]]:
        """The caller's connected computers that a live robot they see holds: one bounded query
        (the brain with each such robot's attrs), so an orphaned or released computer is gone."""
        Robot = aliased(GraphEntity)  # noqa: N806
        holder = (
            select(GraphEdge.id)
            .join(Robot, Robot.id == GraphEdge.src_id)
            .where(
                GraphEdge.dst_id == GraphEntity.id,
                GraphEdge.project_id == self.project_id,
                GraphEdge.relation_type == MEMBERSHIP,
                GraphEdge.attrs["managed_by"].astext == MARKER,
                GraphEdge.origin == "manual",
                GraphEdge.source_id.is_(None),
                GraphEdge.deleted_at.is_(None),
                Robot.project_id == self.project_id,
                Robot.deleted_at.is_(None),
                or_(  # a robot kept out of the graph is the onboarder's own
                    not_(Robot.attrs.contains({IN_GRAPH: False})),
                    Robot.attrs[ONBOARDED_BY].astext == str(self.user_id),
                ),
            )
            .exists()
        )
        held = await session.scalars(
            select(GraphEntity)
            .where(
                *self.visible(),
                GraphEntity.project_id == self.project_id,
                GraphEntity.attrs["channel"].astext == "ssh",
                GraphEntity.attrs["brain_kind"].astext == "onboard",
                GraphEntity.attrs["ssh"]["by"].astext == str(self.user_id),
                holder,
            )
            .order_by(GraphEntity.attrs["host_key"]["pinned_at"].astext.desc(), GraphEntity.id)
            .limit(_PINNED_LISTED)
        )
        rows = list(held)
        listed = []
        for brain in rows:
            try:
                ssh = SshFacts.model_validate(brain.attrs.get("ssh"))
            except ValidationError:
                continue  # DB text that no longer validates is not offered
            listed.append(
                {
                    "brain_id": str(brain.id),
                    "source": "pinned",
                    "host": ssh.address,
                    "label": ssh.host,
                    "port": ssh.port,
                    "user": ssh.user,
                }
            )
        return listed

    def _row(self, candidate_id: str, found: Mapping[str, Any]) -> dict[str, Any]:
        """A discovered computer as the model reads it (the whole row is kept for the connect)."""
        port = found.get("port")
        row: dict[str, Any] = {
            "candidate_id": candidate_id,
            "source": _host_text(found.get("source"), 20),
            "host": _host_text(found.get("host"), _LABEL),
            "port": port if isinstance(port, int) else 22,
        }
        for key in ("user", "label", "note"):
            if found.get(key) is not None:
                row[key] = _host_text(found[key], _LABEL)
        return row


# --------------------------------------------------------------------------- survey_host


def _restartable_units(rows: Sequence[Mapping[str, str]]) -> list[dict[str, str]]:
    """The units the restart card may name after this survey: every user unit whatever its state
    (a unit that failed, even one a restart just broke, restarts again), and a system unit only
    while it is active, as when the survey listed running units alone."""
    return [
        {"scope": r["scope"], "unit": r["unit"]}
        for r in rows
        if r["scope"] == "user" or r.get("state") == "active"
    ]


class SurveyHost(_HostRead):
    name = SURVEY_HOST
    description = (
        "Survey a pinned robot computer (host_id from hardware.find_hosts), read-only: OS, CPU, "
        "ROS distro, services with state (user units first), serial_by_id, CAN, I2C, cameras, "
        "GPU, ROS nodes and topics with counts, ros2_control interfaces. Recorded on its robot. "
        "items picks a subset, default all. No nodes can mean another ROS domain: pass "
        "domain_id (and rmw)."
    )
    params = {
        "type": "object",
        "properties": {
            "host_id": _UUID,
            "items": {
                "type": "array",
                "items": {"enum": list(SURVEY_ITEMS)},
                "minItems": 1,
                "maxItems": len(SURVEY_ITEMS),
                "uniqueItems": True,
            },
            "domain_id": {"type": "integer", "minimum": 0, "maximum": MAX_ROS_DOMAIN},
            "rmw": {"enum": list(SURVEY_RMWS)},
        },
        "required": ["host_id"],
        "additionalProperties": False,
    }
    timeout = 60.0

    def working(self, args: dict[str, Any]) -> str:
        return "Surveying the robot computer"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        if isinstance(args.get("domain_id"), float):  # 30.0 passes the schema as an integer
            raise _bad_arg("domain_id must be a whole number from 0 to 232")
        chosen = set(args.get("items", SURVEY_ITEMS))
        if "ros_node_info" in chosen:
            # node info names only the nodes that have a row (ROS's own two topics are left out
            # of a survey); the node list names every node
            chosen.add("ros_nodes")
        items = [item for item in SURVEY_ITEMS if item in chosen]
        spec, fingerprint, brain_id = await self._gate_and_pin(args["host_id"])
        ros = {key: args[key] for key in ("domain_id", "rmw") if key in args}
        rows = await self._off_loop(self._hosts().survey, spec, fingerprint, items, ros)
        async with self.sessions() as session:
            user = await self._regate(session, brain_id, fingerprint)
            try:
                dropped = await record_survey(
                    session, self.project_id, user, brain_id, _host_parsed(rows)
                )
            except APIError as exc:
                raise _tool_refusal(exc) from None
            await session.commit()
        if "services" in items:
            units = _restartable_units(rows.get("services", []))
            HOSTS.put_units(self.project_id, self.user_id, brain=brain_id, units=units)
        domain = rows.get("ros_domain", args.get("domain_id"))
        valid = isinstance(domain, int) and not isinstance(domain, bool)
        shown = domain if valid and 0 <= domain <= MAX_ROS_DOMAIN else None
        return _host_summary(rows, items, ros_domain=shown, dropped=dropped)

    async def _gate_and_pin(self, host_id: object) -> tuple[dict[str, Any], str, uuid.UUID]:
        async with self.sessions() as session:
            spec, fingerprint, brain_id = await self._gate(session, host_id)
        await self._pinned(brain_id, fingerprint)
        return spec, fingerprint, brain_id


# --------------------------------------------------------------------------- find_host_code


async def _approved_folders(
    session: AsyncSession, project_id: uuid.UUID, user_id: uuid.UUID, brain_id: uuid.UUID
) -> list[str]:
    brain = await _brain(session, project_id, user_id, brain_id)
    try:
        stored = _FOLDERS.validate_python(brain.attrs.get("approved_folders", []))
    except ValidationError:
        raise ToolException(
            "The approved folders are unusable.", code=ToolErrorCode.UNAVAILABLE
        ) from None
    folders = []
    for folder in stored:  # DB text is never trusted: one no longer approvable is dropped
        try:
            folders.append(_approvable(folder))
        except APIError:
            logger.warning("host %s: a stored approved folder is no longer approvable", brain_id)
    return folders


def _host_roots(args: dict[str, Any], folders: list[str]) -> list[str]:
    """The roots to scan: the model's, each normalised and none a system or secret folder, else
    the approved folders."""
    if "roots" not in args:
        if not folders:
            raise _bad_arg(
                "Approve a folder on this computer first with the person's approval card"
            )
        return folders[:MAX_ROOTS]
    roots = []
    for root in args["roots"]:
        if (
            not isinstance(root, str)
            or not root.startswith("/")
            or ".." in root.split("/")
            or not root.isprintable()
        ):
            raise _bad_arg("A root is an absolute path without '..'")
        try:
            roots.append(_approvable(root))
        except APIError as exc:
            raise _tool_refusal(exc) from None
    for root in roots:  # beyond the approved folders only the person's approval card widens
        if not any(root == f or root.startswith(f.rstrip("/") + "/") for f in folders):
            raise _bad_arg(
                "Each root must be inside a folder approved on this computer: approve it first "
                "with the person's approval card"
            )
    return [*dict.fromkeys(roots)]


def _shown_code(row: Mapping[str, Any]) -> dict[str, Any]:
    """A recorded code row as the model reads it: the commit short enough that masking keeps it
    (never a commit message: the record has no field for one)."""
    shown = dict(row)
    if isinstance(shown.get("commit"), str):
        shown["commit"] = shown["commit"][:12]
    masked: dict[str, Any] = redact_value(shown)
    return masked


class FindHostCode(_HostRead):
    name = FIND_HOST_CODE
    description = (
        "Find code on a pinned robot computer: git repositories, ROS workspaces and the services "
        "and processes running from code, under roots (up to 4 absolute folders "
        "inside its approved folders, default the first 4). A scan replaces what was recorded "
        "under its roots only. Records and returns path, kind, remote, branch, short commit, "
        "dirty. Needs the Solus agent on the computer."
    )
    params = {
        "type": "object",
        "properties": {
            "host_id": _UUID,
            "roots": {
                "type": "array",
                "items": {"type": "string", "maxLength": 512},
                "minItems": 1,
                "maxItems": MAX_ROOTS,
            },
        },
        "required": ["host_id"],
        "additionalProperties": False,
    }
    timeout = 60.0

    def working(self, args: dict[str, Any]) -> str:
        return "Looking for code on the robot computer"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        async with self.sessions() as session:
            spec, fingerprint, brain_id = await self._gate(session, args["host_id"])
            folders = await _approved_folders(session, self.project_id, self.user_id, brain_id)
        roots = _host_roots(args, folders)
        await self._pinned(brain_id, fingerprint)
        hosts = self._hosts()

        def scan() -> list[dict[str, Any]]:
            found: list[dict[str, Any]] = hosts.host(spec, fingerprint).find_code(roots)
            return found

        found = await self._off_loop(scan)
        async with self.sessions() as session:
            user = await self._regate(session, brain_id, fingerprint)
            try:
                await record_code(
                    session, self.project_id, user, brain_id, found, roots=roots, approved=folders
                )
            except APIError as exc:
                raise _tool_refusal(exc) from None
            brain = await _brain(session, self.project_id, self.user_id, brain_id)
            recorded = [_shown_code(row) for row in brain.attrs.get("code", [])]
            await self._emit(session, "hardware.host_code_found", {"count": len(recorded)})
            await session.commit()
        return _fitted({"code": recorded}, "code")


# --------------------------------------------------------------------------- read_host_file


def _host_locate(path: object, folders: list[str]) -> tuple[str, str]:
    """`(approved folder, path below it)` for `path`, or an INVALID_ARGS refusal: absolute, no
    `..`, under an approved folder, and no part of it on the skip list."""
    if not isinstance(path, str) or not path.startswith("/") or not path.isprintable():
        raise _bad_arg("path is an absolute path")
    if ".." in path.split("/"):
        raise _bad_arg("path may not contain '..'")
    clean = "/" + posixpath.normpath(path).lstrip("/")
    for folder in sorted(folders, key=len, reverse=True):
        root = folder.rstrip("/")
        if clean.startswith(root + "/"):
            rel = clean[len(root) + 1 :]
            break
    else:
        raise _bad_arg("path is not under an approved folder of this computer")
    parts = [part.lower() for part in rel.split("/")]
    if any(fnmatch.fnmatchcase(part, skip) for part in parts for skip in _SKIPPED) or any(
        fnmatch.fnmatchcase(parts[-1], skip) for skip in _SKIPPED_FILES
    ):
        raise _bad_arg("Solus does not read secrets, build output, logs or recordings")
    return root, rel


def _host_page(head: dict[str, Any], text: str, start: int) -> dict[str, Any]:
    """`head` with the page of `text` from 1-based `start`: whole lines, about `PAGE_CHARS`
    characters and never more than the answer budget once encoded (non-ASCII, `<` and quotes
    grow). `more` and `next_start_line` come before `content`, so a hard cut can never take
    them; one line too long for a page is cut and flagged `line_cut`."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    total = len(lines)

    def shaped(taken: list[str], cut: bool) -> dict[str, Any]:
        end = start - 1 + len(taken)
        value: dict[str, Any] = {
            **head, "start_line": start, "end_line": end, "total_lines": total, "more": end < total,
        }  # fmt: skip
        if end < total:
            value["next_start_line"] = end + 1
        if cut:
            value["line_cut"] = True
        return {**value, "content": "\n".join(taken)}

    taken: list[str] = []
    size = 0
    for line in lines[start - 1 :]:
        if taken and size + len(line) + 1 > PAGE_CHARS:
            break
        if _encoded_length(shaped([*taken, line], False)) > RESULT_BUDGET:
            if taken:
                break
            return _cut_line(line, shaped)
        taken.append(line)
        size += len(line) + 1
    return shaped(taken, False)


#: Each cut of an over-long line keeps this share of it (a length, not a token estimate).
_CUT_KEEPS: Final = 0.75


def _cut_line(line: str, shaped: Callable[[list[str], bool], dict[str, Any]]) -> dict[str, Any]:
    """A page of one line cut until it fits (the line is too long for a page: flagged)."""
    line = line[:PAGE_CHARS]
    while line and _encoded_length(shaped([line], True)) > RESULT_BUDGET:
        line = line[: int(len(line) * _CUT_KEEPS)]
    return shaped([line], True)


class ReadHostFile(_HostRead):
    name = READ_HOST_FILE
    description = (
        "Read one text file on a pinned robot computer, under a folder the person approved "
        "(absolute path; .git, build output, logs, recordings and key files are never read, nor "
        "any file holding a credential). UTF-8, up to 256 KiB, masked, about 3,000 characters a "
        "page: more says whether to call again with next_start_line. Needs the Solus agent on "
        "the computer."
    )
    params = {
        "type": "object",
        "properties": {
            "host_id": _UUID,
            "path": {"type": "string", "maxLength": 512},
            "start_line": {"type": "integer", "minimum": 1, "maximum": 100000},
        },
        "required": ["host_id", "path"],
        "additionalProperties": False,
    }
    timeout = 45.0

    def working(self, args: dict[str, Any]) -> str:
        return "Reading a file on the robot computer"

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        async with self.sessions() as session:
            spec, fingerprint, brain_id = await self._gate(session, args["host_id"])
            folders = await _approved_folders(session, self.project_id, self.user_id, brain_id)
        folder, rel = _host_locate(args["path"], folders)  # before the robot is asked anything
        await self._pinned(brain_id, fingerprint)
        hosts = self._hosts()

        def read() -> tuple[str, dict[str, Any]]:
            robot = hosts.host(spec, fingerprint)
            real = robot.stat_dir(folder)["realpath"]
            return real, robot.read_file(folder, rel, max_bytes=READ_MAX_BYTES)

        real, got = await self._off_loop(read)
        data: bytes = got["data"]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise _bad_arg("That file is not UTF-8 text") from None
        if "\x00" in text:
            raise _bad_arg("That file is not UTF-8 text")
        masked = await asyncio.to_thread(_screened, text)
        if masked is None:  # refused whole, before anything is kept or paged
            raise _bad_arg("That file holds a credential, so Solus does not read it")
        async with self.sessions() as session:
            await self._regate(session, brain_id, fingerprint)
            HOSTS.put_read(
                self.project_id,
                self.user_id,
                brain=brain_id,
                realpath=posixpath.join(real, rel),
                sha256=got["sha256"],
            )
            payload = {"brain_id": str(brain_id), "bytes": len(data)}
            await self._emit(session, "hardware.host_file_read", payload)
            await session.commit()
        head = {"path": f"{folder}/{rel}"}
        return _host_page(head, masked, args.get("start_line", 1))


def register_host_reads(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    local: Any,
) -> None:
    """The host reads, as `user_id` in `project_id`, over this API's local runner (registered
    only by `hardware_cards.register_hardware_cards`: a local runner and a live hub)."""
    for read in (FindHosts, SurveyHost, FindHostCode, ReadHostFile):
        registry.register(read(sessions, project_id, user_id, local))


__all__ = [
    "FIND_HOSTS",
    "FIND_HOST_CODE",
    "HOST_READS",
    "READ_HOST_FILE",
    "SENTENCES",
    "SURVEY_HOST",
    "SURVEY_ITEMS",
    "register_host_reads",
]
