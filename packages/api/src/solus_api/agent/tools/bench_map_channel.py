"""SOLUSDEV-330 P6-17 — SOL's `bench.map_channel` card (P6 spec 1.16, docs/api/bench-tools.md §9).

It maps one raw channel of a recording opened from a file to a part that already exists, by
writing ONE alias row (`{"provider": "ros2", "device_id": ...}`) in the part's `attrs.sim_aliases`:
no other key, no entity, edge or finding. The job runner's re-judge (`refile_mapping`, then the
offline judging of that part) files the channel on the run and raises the findings.

A static card (`requires_confirmation`, a complete preview) that resumes SOL; a Guide turn refuses
it in the mode layer. A call parks and writes nothing: `stored_args` plans as the member and stamps
what the card shows (`shown`); the preview and the approved run (the STORED arguments only) plan
again and refuse once that no longer holds.

Every read is the member's (`_as_member`): a channel they may not see, a part hidden from them and
another team's run each answer one fixed sentence, as an unknown one does, never echoing the
device id. A channel name came out of a file: on the card it sits only inside a chip.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, ClassVar, Final

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.bench_baseline_card import NEEDS_CARD, PROJECT_GONE
from solus_api.agent.tools.bench_run_tools import _UUID
from solus_api.agent.tools.bench_tool_types import MAP_CHANNEL
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.hardware_onboarding import _HardwareRead
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.live import graph_changed_frame
from solus_api.graph.read_scope import bind_scope
from solus_api.graph.resolver import ALIASES
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.recordings.recording_mapping import (
    ROS2_ALIAS_TAG,
    _rm_matches,
    map_target,
)
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest, manifest_devices
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import GraphEntity, Project, User, utcnow
from solus_api.services.events import emit_event
from solus_api.services.physical_robots import GraphChangeCounts
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

if TYPE_CHECKING:
    from solus_api.graph.live import LiveHub

logger = logging.getLogger("solus.agent.tools.bench_map_channel")

CONSENT: Final = (
    "Add one name the part answers to, so this recording's channel is read as that part"
)
MAPPED_EVENT: Final = "bench.channel_mapped"
NOT_AVAILABLE: Final = "This recording is not available."
NOT_RAW: Final = "That channel is not a raw channel of this recording."
NO_PART: Final = "Part not found."
TAKEN: Final = "That channel already answers to another part."
HAS_ONE: Final = (
    "That part already has a channel in this recording. A part takes one channel a recording."
)
NO_PART_YET: Final = "no part"
_RUN: Final = 120
_PART: Final = 80
_DEVICE: Final = 512
_AFTER: Final = _DEVICE + 8
_DEVICE_CHIP: Final = 120
_PART_CHIP: Final = 60
_LINE: Final = {"type": "string", "minLength": 1}
_ROW: Final = {
    "type": "object", "additionalProperties": False, "required": ["label", "before", "after"],
    "properties": {
        "label": {**_LINE, "maxLength": _PART}, "before": {"const": NO_PART_YET},
        "after": {**_LINE, "maxLength": _AFTER},
    },
}  # fmt: skip
#: What `stored_args` stamps: never the model's to send (the model schema admits no `shown`).
_SHOWN: Final = {
    "type": "object", "additionalProperties": False,
    "required": ["fingerprint", "run", "part", "device_id", "before", "rows"],
    "properties": {
        "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "run": {**_LINE, "maxLength": _RUN}, "part": {**_LINE, "maxLength": _PART},
        "device_id": {**_LINE, "maxLength": _DEVICE}, "before": {"const": NO_PART_YET},
        "rows": {"type": "array", "minItems": 1, "maxItems": 1, "items": _ROW},
    },
}  # fmt: skip


def _mc_source(entity: GraphEntity) -> rt.RecordingSource | None:
    """The record's stored recording source; None for a recorded session or a stored one that
    no longer validates."""
    held = entity.attrs.get(store.RECORDING)
    try:
        recording = None if held is None else rt.RunRecording.model_validate(held)
    except ValidationError:
        return None
    return None if recording is None else recording.source


def _mc_aliases(part: GraphEntity) -> list[Any]:
    held = (part.attrs or {}).get(ALIASES)
    return list(held) if isinstance(held, list) else []


def _mc_alias(device_id: str) -> dict[str, str]:
    return {"provider": ROS2_ALIAS_TAG, "device_id": device_id}


def _mc_raw(source: rt.RecordingSource, visible: RunManifest, device_id: str) -> bool:
    """Whether `device_id` is a channel of the run the member may see, with no part yet."""
    devices = set(manifest_devices(visible)) | {sensor.device_id for sensor in visible.sensors}
    channel = next((c for c in source.channels if c.device_id == device_id), None)
    return channel is not None and channel.part_id is None and device_id in devices


def _mc_has_one(
    source: rt.RecordingSource, visible: RunManifest, part: GraphEntity, device_id: str,
    *, already: bool,
) -> bool:  # fmt: skip
    """Whether the part already holds a channel of the run: filed, or (while the card's device
    has no alias on it yet, `already` False) its alias for ANOTHER still-raw channel committed
    while that re-judge has not filed it. When the device already answers to the part the card
    is the repair: a part may answer to two channels raw in an older recording."""
    held = _mc_aliases(part)
    pending = not already and any(
        c.part_id is None and c.device_id != device_id and _mc_alias(c.device_id) in held
        for c in source.channels
    )
    filed = any(p.entity_id == part.id for p in visible.parts)
    return pending or filed or any(c.part_id == part.id for c in source.channels)


def _mc_shown(
    run_id: uuid.UUID, run_name: str, part: GraphEntity, device_id: str
) -> dict[str, Any]:
    """What the card shows, each text one printable line; the fingerprint pins the part's
    version and whether it already answers the channel."""
    aliased = _mc_alias(device_id) in _mc_aliases(part)
    held = [str(run_id), device_id, str(part.id), part.version, aliased]
    name = single_line(part.name, _PART) or "this part"
    after = single_line(f"{ROS2_ALIAS_TAG} · {device_id}", _AFTER)
    return {
        "fingerprint": hashlib.sha256(json.dumps(held).encode()).hexdigest(),
        "run": single_line(run_name, _RUN) or "this recording",
        "part": name,
        "device_id": single_line(device_id, _DEVICE) or "-",
        "before": NO_PART_YET,
        "rows": [{"label": name, "before": NO_PART_YET, "after": after}],
    }


class MapChannel(_HardwareRead):
    """`bench.map_channel`, as the member, behind an offer card (the module docstring)."""

    name = MAP_CHANNEL
    description = (
        "Map one raw channel of a recording (run_id and device_id, exactly as bench.open_run "
        "lists it under recording.channels) to a part that already exists (part_id). It adds "
        "one name the part answers to; it never creates a part. Then the recording is judged "
        "again for that part. Parks a card; nothing is written until the person approves it."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["run_id", "device_id", "part_id"],
        "properties": {
            "run_id": _UUID,
            "part_id": _UUID,
            "device_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": _DEVICE,
                "pattern": "^[^-\\s][^\\x00-\\x1f\\x7f]*$",
            },
        },
    }
    #: A PARKED call's arguments: the model's, plus what the card showed.
    stored_params: ClassVar[dict[str, Any]] = {
        **params,
        "properties": {**params["properties"], "shown": _SHOWN},
        "required": ["run_id", "device_id", "part_id", "shown"],
    }
    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        deps: BenchDeps,
        artifacts: ArtifactStore,
        hub: LiveHub,
    ) -> None:
        super().__init__(sessions, project_id, user_id, None)  # it needs no local runner
        self.deps, self.artifacts, self.hub = deps, artifacts, hub
        self._descriptor = self._descriptor.model_copy(
            update={"requires_confirmation": True, "consent_summary": CONSENT}
        )

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing the mapping to approve"

    @asynccontextmanager
    async def _as_member(self) -> AsyncIterator[AsyncSession]:
        """The tool's own database session, with the member's read scope bound for the block."""
        async with self.sessions() as session:
            with bind_scope(self.scope()):
                yield session

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The model's arguments with `shown`, planned now as the member. A refusal parks
        nothing."""
        async with self._as_member() as session:
            _, shown = await self._showing(session, args)
        return {**args, "shown": shown}

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """The card's one row from the stored arguments, once what they show still holds."""
        try:
            async with self._as_member() as session:
                _, shown = await self._showing(session, args)
        except ToolException as exc:
            raise PreviewRefusal(f"{exc.message.rstrip('.')}. Nothing was applied.") from None
        if shown != args.get("shown"):
            raise PreviewRefusal(CHANGED)
        return list(shown["rows"])

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        device = chip(shown["device_id"], _DEVICE_CHIP)
        part = chip(shown["part"], _PART_CHIP)
        return Card(
            **fitted(
                {
                    "kind": "offer",
                    "title": "Map this channel to a part",
                    "body": (
                        f"{device} is read as {part} in this recording and in recordings you "
                        "open later."
                    ),
                    "more": (
                        "A recording never creates a part. This adds one name the part answers "
                        "to. Nothing else on the part changes. This recording is judged again "
                        "for it."
                    ),
                    "primary": "Map",
                    "secondary": "Leave raw",
                    "receipt": f"{device} is read as {part}",
                }
            )
        )

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only ever the approved card's stored call: the confirmation flow runs it. It plans
        again as the member under the project lock and writes only the one alias the card
        showed; then it asks the job runner to judge the recording again for the part."""
        if "shown" not in args:
            raise ToolException(NEEDS_CARD, code=ToolErrorCode.UNAUTHORIZED)
        async with self._as_member() as session:
            await self._locked(session)
            part = await self._still_shown(session, args)
            written = self._write(part, str(args["device_id"]))
            await self._emit(session, args)
            await session.commit()
        if written:
            await self._publish()
        return {
            "run_id": str(args["run_id"]),
            "part_id": str(args["part_id"]),
            "mapped": True,
            "judging": self._rejudge(args),
        }

    async def _locked(self, session: AsyncSession) -> None:
        try:
            await lock_project(session, self.project_id)
        except APIError:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND) from None

    async def _still_shown(self, session: AsyncSession, args: Mapping[str, Any]) -> GraphEntity:
        """The part, read again and row-locked, when the plan still shows what the card did."""
        try:
            part, shown = await self._showing(session, args)
        except ToolException:
            shown, part = None, None
        if part is None or shown != args["shown"]:
            logger.info(
                "map_channel card is stale project=%s run=%s part=%s",
                self.project_id, args["run_id"], args["part_id"],
            )  # fmt: skip
            raise ToolException(CHANGED, code=ToolErrorCode.UNAVAILABLE)
        planned = part.version  # the same row object: read before it is refreshed below
        locked = await session.get(
            GraphEntity, part.id, populate_existing=True, with_for_update=True
        )
        if locked is None or locked.version != planned:
            raise ToolException(CHANGED, code=ToolErrorCode.UNAVAILABLE)
        return locked

    def _write(self, part: GraphEntity, device_id: str) -> bool:
        """The one alias row, appended (the list REASSIGNED), `version` bumped; nothing when the
        part already holds it (the repair: a new call for a re-judge that has not filed it)."""
        alias, held = _mc_alias(device_id), _mc_aliases(part)
        if alias in held:
            return False
        part.attrs = {**part.attrs, ALIASES: [*held, alias]}
        part.version += 1
        return True

    async def _showing(
        self, session: AsyncSession, args: Mapping[str, Any]
    ) -> tuple[GraphEntity, dict[str, Any]]:
        """The mapping planned now as the member, and what its card shows; a refusal of 1.16's
        table otherwise (the caller binds the scope)."""
        run_id, device_id = uuid.UUID(str(args["run_id"])), str(args["device_id"])
        entity, source, visible = await self._run(session, run_id)
        if not _mc_raw(source, visible, device_id):
            raise ToolException(NOT_RAW, code=ToolErrorCode.INVALID_ARGS)
        info = store.summary(entity)
        part = await self._part(session, info.robot_id, uuid.UUID(str(args["part_id"])))
        found = await _rm_matches(session, self.project_id, device_id)
        if any(other != part.id for other in found):
            raise ToolException(TAKEN, code=ToolErrorCode.INVALID_ARGS)
        already = part.id in found
        if _mc_has_one(source, visible, part, device_id, already=already) or (
            already and self._pending(run_id, part.id)
        ):
            raise ToolException(HAS_ONE, code=ToolErrorCode.INVALID_ARGS)
        return part, _mc_shown(run_id, info.name, part, device_id)

    async def _run(
        self, session: AsyncSession, run_id: uuid.UUID
    ) -> tuple[GraphEntity, rt.RecordingSource, RunManifest]:
        """The converted recording as the member may read it: its record, stored source and
        visible manifest. Hidden, another team's, unknown and not a recording are one answer."""
        try:
            entity = await store.record(session, self.project_id, run_id)
            source = _mc_source(entity)
            if source is None:
                raise APIError(404, "not_found", "Run not found")
            ttl = int(self.deps.settings.artifact_ttl_seconds)
            visible = await load_visible(session, self.artifacts, entity, self.user_id, ttl)
        except (APIError, ValueError):
            logger.info("map_channel run refused project=%s run=%s", self.project_id, run_id)
            raise ToolException(NOT_AVAILABLE, code=ToolErrorCode.NOT_FOUND) from None
        return entity, source, visible

    async def _part(
        self, session: AsyncSession, run_robot: uuid.UUID | None, part_id: uuid.UUID
    ) -> GraphEntity:
        try:
            return await map_target(session, self.project_id, run_robot=run_robot, part_id=part_id)
        except APIError:
            raise ToolException(NO_PART, code=ToolErrorCode.NOT_FOUND) from None

    async def _emit(self, session: AsyncSession, args: Mapping[str, Any]) -> None:
        """`bench.channel_mapped`, ids only, in the write's own transaction."""
        user = await session.get(User, self.user_id)
        project = await session.get(Project, self.project_id)
        if user is None or project is None:
            raise ToolException(PROJECT_GONE, code=ToolErrorCode.NOT_FOUND)
        emit_event(
            session,
            user=user,
            event_type=MAPPED_EVENT,
            team_id=project.team_id,
            project_id=self.project_id,
            payload={"run_id": str(args["run_id"]), "part_id": str(args["part_id"])},
        )

    def _pending(self, run_id: uuid.UUID, part_id: uuid.UUID) -> bool:
        """A repair card (the device already answers to the part) whose part has a re-judge of
        this run queued, deferred or running: that order files a channel onto the part, so this
        card's refile would be refused. Read in the plan and again under the lock."""
        recordings = self.deps.recordings
        return recordings is not None and recordings.pending_part(run_id, part_id)

    def _rejudge(self, args: Mapping[str, Any]) -> bool:
        """The re-judge of the STORED call's run and part, queued; False when it could not be
        (a NEW call with the same arguments, once approved, repairs it). Never raises."""
        recordings = self.deps.recordings
        if recordings is None:
            return False
        return recordings.rejudge(
            project_id=self.project_id,
            user_id=self.user_id,
            run_id=uuid.UUID(str(args["run_id"])),
            part_id=uuid.UUID(str(args["part_id"])),
            device_id=str(args["device_id"]),
        )

    async def _publish(self) -> None:
        """One `graph.changed` for the part, after the commit, in its own guard: a failed
        fan-out never undoes the alias."""
        frame = graph_changed_frame(
            project_id=self.project_id,
            source_id=None,
            sync_id=None,
            counts=GraphChangeCounts(entities_updated=1),
            at=utcnow().isoformat(),
        )
        try:
            await self.hub.publish(self.project_id, frame)
        except Exception:  # noqa: BLE001 — the alias is committed; fan-out never undoes it
            logger.exception("graph fan-out failed project=%s (the alias stands)", self.project_id)


def register_bench_map_channel(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    deps: BenchDeps,
) -> None:
    """The mapping card, as `user_id` in `project_id`, beside the baseline card: nothing without
    the live hub, the artifact store and the recording job runner that judges again."""
    if deps.hub is None or deps.artifacts is None or deps.recordings is None:
        return
    registry.register(MapChannel(sessions, project_id, user_id, deps, deps.artifacts, deps.hub))


__all__ = ["CONSENT", "MAPPED_EVENT", "MapChannel", "register_bench_map_channel"]
