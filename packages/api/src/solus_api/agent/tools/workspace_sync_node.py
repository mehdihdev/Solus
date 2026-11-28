"""SOLUSDEV-330 P8-31 — SOL's `workspace.sync_node` card (spec 1.23; docs/api/bench-tools.md §13).

One gated tool over the node sync link (`services/node_sync/node_sync_enqueue.py`): it syncs one
node of the Workspace from its source, so a value missing from the synced copy arrives. For a
source with smaller units only the node's unit syncs; other sources sync whole.

It is a static card (`requires_confirmation`, a complete preview), resumes SOL after any decision,
and is never an owned routine: Build never runs it on its own and a Guide turn refuses it in the
mode layer. A call parks and spends nothing. `stored_args` reads the node's Sync section as the
member, makes the route's checks (so a teammate is refused before a card exists, with the budget
event) and stamps what the card shows (`shown`). The preview reads the section again and refuses
once the node, its unit, its source or the estimate changed; the calls already used are read
there too and sit only in the card's body, outside the stale check. The approved call replays the
STORED arguments: it reads again, refuses a changed card, and enqueues through the link, which
makes the route's checks again (who may spend, the allowance) before the one enqueue. It never
raises: every refusal of the service is a typed `ToolException` with Solus's own sentence.

Every entry point reads through `_as_member`: the tool's own session with the member's read scope
bound, so a node hidden from them is not found. Names are data: each is made one printable line
before it is stored, sits in a chip on the card, and comes back to the model only as a chip.
Shared code: no provider is named here; the provider's word is the connector's `display_label`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime
from typing import Any, ClassVar, Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.agent.cards import chip, fitted, single_line
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.bench_baseline_card import NEEDS_CARD
from solus_api.agent.tools.hardware_cards import CHANGED
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.contracts.action_gate import Card
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope
from solus_api.models import GraphEntity, utcnow
from solus_api.services.node_sync import node_sync_service as nss
from solus_api.services.node_sync import sync_unit_types as nt
from solus_api.services.node_sync.node_sync_enqueue import NodeSyncLink, NodeSyncRefused
from solus_api.services.node_sync.node_sync_service import NodeSyncSectionOut
from solus_api.services.node_sync.sync_units import SPEND_REFUSAL_MESSAGES

logger = logging.getLogger("solus.agent.tools.workspace_sync_node")

SYNC_NODE: Final = "workspace.sync_node"
CONSENT: Final = "Sync this node from its source, spending the API calls shown"
NOT_AVAILABLE: Final = "This node is not available."
NO_SOURCE: Final = "This node has no source to sync from."
EXHAUSTED: Final = "The API call allowance is used up; this sync waits."
RUNNING: Final = "A sync of this source is already running."
_ROLE: Final = "Syncing a node needs the member role on this team."
_REVISION: Final = "This node is in a revision view; sync the source it was taken from."
_NOT_CONNECTED: Final = "This node's source is not connected; reconnect it to sync."
_CANNOT: Final = "This node cannot be synced right now. Nothing was fetched."
_SPENDERS: Final = frozenset((SPEND_REFUSAL_MESSAGES["not_owner"],
                              SPEND_REFUSAL_MESSAGES["older_connection"]))  # fmt: skip
#: A service refusal as SOL reads it, by the service's code; anything else is `_CANNOT`.
_REFUSALS: Final[dict[str, tuple[ToolErrorCode, str]]] = {
    "not_found": (ToolErrorCode.NOT_FOUND, NOT_AVAILABLE),
    "not_connection_owner": (ToolErrorCode.UNAUTHORIZED, SPEND_REFUSAL_MESSAGES["not_owner"]),
    "forbidden": (ToolErrorCode.UNAUTHORIZED, _ROLE),
    "revision_view": (ToolErrorCode.INVALID_ARGS, _REVISION),
    "quota_exhausted": (ToolErrorCode.UNAVAILABLE, EXHAUSTED),
    "sync_in_progress": (ToolErrorCode.UNAVAILABLE, RUNNING),
    "not_connected": (ToolErrorCode.UNAVAILABLE, _NOT_CONNECTED),
}
_NODE: Final = 120
_UNIT: Final = nt.NAME_MAX_CHARS
_SOURCE: Final = 120
_FREE: Final = "none counted"
_COMPARED: Final = ("node", "unit", "source", "estimate")  # what makes a card stale
_UUID: Final = {
    "type": "string",
    "format": "uuid",
    "pattern": "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
}
_ROW: Final = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "minLength": 1, "maxLength": 200},
        "before": {"type": ["string", "null"], "maxLength": 500},
        "after": {"type": ["string", "null"], "maxLength": 500},
    },
    "required": ["label", "before", "after"],
    "additionalProperties": False,
}
#: What `stored_args` stamps: never the model's to send (the model schema admits no `shown`).
_SHOWN: Final = {
    "type": "object",
    "properties": {
        "node": {"type": "string", "minLength": 1, "maxLength": _NODE},
        "unit": {"type": "string", "minLength": 1, "maxLength": _UNIT},
        "source": {"type": "string", "minLength": 1, "maxLength": _SOURCE},
        "estimate": {"type": "integer", "minimum": 0},
        "provider": {"type": "string", "maxLength": nt.PROVIDER_LABEL_MAX_CHARS},
        "policy": {"enum": ["tell_me", "automatic", "nothing"]},
        "rows": {
            "type": "array",
            "minItems": 3,
            "maxItems": 3 + nt.CARD_USED_BY_ROWS,
            "items": _ROW,
        },
    },  # fmt: skip
    "required": ["node", "unit", "source", "estimate", "provider", "policy", "rows"],
    "additionalProperties": False,
}


def _wsn_refusal(refused: NodeSyncRefused) -> ToolException:
    """The service's refusal in Solus's own words; a spend refusal keeps its fixed sentence."""
    code, message = _REFUSALS.get(refused.code, (ToolErrorCode.UNAVAILABLE, _CANNOT))
    if refused.code == "not_connection_owner" and refused.message in _SPENDERS:
        message = refused.message
    return ToolException(message, code=code)


def _wsn_ago(at: datetime | None) -> str:
    """When the unit last synced, in whole minutes, hours or days."""
    if at is None:
        return "not synced yet"
    seconds = max(int((utcnow() - at).total_seconds()), 0)
    for size, word in ((86_400, "day"), (3_600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"synced {count} {word}{'' if count == 1 else 's'} ago"
    return "synced just now"


def _wsn_row(label: str, after: str, before: str | None = None) -> dict[str, Any]:
    return {"label": single_line(label, 200) or "-", "before": before, "after": after}


def _wsn_shown(name: str, section: NodeSyncSectionOut) -> dict[str, Any]:
    """What the card shows of the node's section, each name one printable line."""
    cost = section.cost
    node = single_line(name, _NODE) or "-"
    unit = single_line(section.unit.label, _UNIT) or "-"
    estimate = 0 if cost is None else cost.estimate
    synced = _wsn_ago(section.synced_at)
    parts = [_wsn_row(part.name, "may change", synced) for part in section.used_by.parts]
    return {
        "node": node,
        "unit": unit,
        "source": single_line(section.source_name, _SOURCE) or "-",
        "estimate": estimate,
        "provider": "" if cost is None else (section.provider_label or ""),
        "policy": section.sync_policy,
        "rows": [
            _wsn_row("Node", node),
            _wsn_row("Syncs", unit),
            _wsn_row("Estimated calls", _FREE if cost is None else f"up to {estimate}"),
            *parts,
        ],
    }


def _wsn_changed(now: Mapping[str, Any], shown: object) -> bool:
    if not isinstance(shown, Mapping):
        return True
    return any(now[key] != shown.get(key) for key in _COMPARED)


def _wsn_metered(shown: Mapping[str, Any]) -> bool:
    return bool(shown["provider"]) or int(shown["estimate"]) > 0


class SyncNodeTool:
    """`workspace.sync_node`, as the member, behind an offer card (the module docstring)."""

    name: ClassVar[str] = SYNC_NODE
    description: ClassVar[str] = (
        "Sync one node of the workspace from its source (entity_id), so a value missing from the "
        "synced copy arrives. For a CAD document only that document syncs; other sources sync "
        "whole. It parks a card that shows what it costs in API calls; nothing is fetched until "
        "the person approves. Offer it only when a value you need is missing, and say what it "
        "costs."
    )
    params: ClassVar[dict[str, Any]] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["entity_id"],
        "properties": {"entity_id": _UUID},
    }
    #: A PARKED call's arguments: the model's, plus what the card showed.
    stored_params: ClassVar[dict[str, Any]] = {
        **params,
        "properties": {**params["properties"], "shown": _SHOWN},
        "required": ["entity_id", "shown"],
    }
    requires_complete_preview: ClassVar[bool] = True
    card_resumes: ClassVar[bool] = True

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        link: NodeSyncLink,
    ) -> None:
        self.sessions, self.project_id, self.user_id, self.link = (
            sessions, project_id, user_id, link,
        )  # fmt: skip
        self._counters: dict[str, tuple[int, int]] = {}  # used and allowance, read at preview
        self._descriptor = ToolDescriptor(
            name=self.name, description=self.description, params=self.params,
            returns={"type": "object"}, requires_confirmation=True, consent_summary=CONSENT,
        )  # fmt: skip

    @property
    def descriptor(self) -> ToolDescriptor:
        return self._descriptor

    def working(self, args: dict[str, Any]) -> str:
        return "Preparing the node sync to approve"

    def scope(self) -> GraphReadScope:
        """The turn's bound view (its source branches), always as this member."""
        bound = current_scope(self.project_id)
        return bound if bound.viewer_id == self.user_id else replace(bound, viewer_id=self.user_id)

    @asynccontextmanager
    async def _as_member(self) -> AsyncIterator[AsyncSession]:
        """The tool's own database session, with the member's read scope bound for the block."""
        async with self.sessions() as session:
            with bind_scope(self.scope()):
                yield session

    async def _read(
        self, session: AsyncSession, entity_id: uuid.UUID
    ) -> tuple[dict[str, Any], NodeSyncSectionOut]:
        """What the card shows of the node now, and its section, read as the member."""
        name = await session.scalar(
            select(GraphEntity.name).where(
                self.scope().entity_predicate(), GraphEntity.deleted_at.is_(None),
                GraphEntity.id == entity_id,
            )
        )  # fmt: skip
        if name is None:
            raise ToolException(NOT_AVAILABLE, code=ToolErrorCode.NOT_FOUND)
        section = await self._section(session, entity_id)
        return _wsn_shown(name, section), section

    async def _section(self, session: AsyncSession, entity_id: uuid.UUID) -> NodeSyncSectionOut:
        """The node's Sync section as `GET /entities/{id}/sync` reads it: zero connector calls,
        no spend check. Its one 404 here is a node the member sees with no source to sync from."""
        link = self.link
        try:
            subject = await nss.node_sync_subject(
                session, link.ctx, entity_id, registry=link.registry
            )
        except APIError:
            raise ToolException(NO_SOURCE, code=ToolErrorCode.INVALID_ARGS) from None
        return await nss.sync_section(
            session, link.ctx, subject,
            settings=link.settings, redis=link.redis, registry=link.registry,
        )  # fmt: skip

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """The model's arguments with `shown`, once the member may sync the node now. A refusal
        parks nothing; neither does a node used by more parts than one card lists."""
        entity_id = uuid.UUID(str(args["entity_id"]))
        async with self._as_member() as session:
            shown, section = await self._read(session, entity_id)
            refused = await self.link.check(session, entity_id)
        if refused is not None:
            raise _wsn_refusal(refused)
        used = len(section.used_by.parts) + section.used_by.more
        if used > nt.CARD_USED_BY_ROWS:
            raise ToolException(
                f"This node is used by {used} parts and one card lists {nt.CARD_USED_BY_ROWS}: "
                "sync it from its Sync section in the Workspace. Nothing was parked.",
                code=ToolErrorCode.UNAVAILABLE,
            )
        return {**args, "shown": shown}

    async def preview(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        """The card's rows from the stored arguments, once what they show still holds; the
        calls used so far are read here for the body only."""
        entity_id = uuid.UUID(str(args["entity_id"]))
        try:
            async with self._as_member() as session:
                shown, section = await self._read(session, entity_id)
        except ToolException as exc:
            raise PreviewRefusal(f"{exc.message} Nothing was applied.") from None
        if _wsn_changed(shown, args.get("shown")):
            raise PreviewRefusal(CHANGED)
        cost = section.cost
        if cost is not None and cost.used is not None and cost.allowance is not None:
            self._counters[str(entity_id)] = (cost.used, cost.allowance)
        return list(args["shown"]["rows"])

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        node, unit = chip(shown["node"], _NODE), chip(shown["unit"], _UNIT)
        return Card(
            **fitted(
                {
                    "kind": "offer",
                    "title": "Sync this node",
                    "body": f"{node} syncs {unit}{self._cost(stored)}",
                    "more": (
                        "Only this node's unit is fetched. What changes for the parts that use "
                        "it is listed below."
                    ),
                    "primary": "Sync",
                    "secondary": "Not now",
                    "receipt": f"{node} sync queued",
                }
            )
        )

    def _cost(self, stored: Mapping[str, Any]) -> str:
        """The body's cost clause: the most calls it may spend, and the calls used this year
        when the counter was read at preview."""
        shown = stored["shown"]
        if not _wsn_metered(shown):
            return "; no API calls are counted."
        calls = " ".join(
            w for w in ("up to", str(shown["estimate"]), shown["provider"], "calls") if w
        )
        counter = self._counters.get(str(stored["entity_id"]))
        used = "" if counter is None else f" ({counter[0]} of {counter[1]} used this year)"
        return f": {calls}{used}."

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        """Only ever the approved card's stored call: the confirmation flow runs it. It reads the
        node again as the member and enqueues only what the card showed."""
        if "shown" not in args:
            raise ToolException(NEEDS_CARD, code=ToolErrorCode.UNAUTHORIZED)
        entity_id, stored = uuid.UUID(str(args["entity_id"])), args["shown"]
        async with self._as_member() as session:
            shown, _ = await self._read(session, entity_id)
            if _wsn_changed(shown, stored):
                logger.info("sync card is stale: project=%s node=%s", self.project_id, entity_id)
                raise ToolException(CHANGED, code=ToolErrorCode.UNAVAILABLE)
            outcome = await self.link.enqueue(session, entity_id)
        if isinstance(outcome, NodeSyncRefused):
            raise _wsn_refusal(outcome)
        return {
            "status": "queued",
            "job_id": str(outcome),
            "node": chip(stored["node"], _NODE),
            "unit": chip(stored["unit"], _UNIT),
            "estimate": int(stored["estimate"]),
        }


def register_sync_node(
    registry: ToolRegistry,
    sessions: async_sessionmaker[AsyncSession],
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None,
    link: NodeSyncLink | None,
) -> None:
    """The sync card, as `user_id` in `project_id`. Nothing without a person and their link."""
    if user_id is None or link is None:
        return
    registry.register(SyncNodeTool(sessions, project_id, user_id, link))


__all__ = ["CONSENT", "SYNC_NODE", "SyncNodeTool", "register_sync_node"]
