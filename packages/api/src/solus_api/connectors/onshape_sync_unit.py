"""The CAD connector's unit and cost hooks (SOLUSDEV-330 P8, connector contract Edit 9).

Duck-typed capabilities that shared code reads with `getattr`, so it never names a provider:
the unit a node syncs as (one document), the config and cursor narrowed to or merged from that
unit, whether and how much a sync spends against the call allowance, the meter's position, and
the change-notice webhook's state. Every hook here makes ZERO upstream calls.

`connectors/onshape.py` binds each function as a method (one line each). This module imports
that module, the registry and the webhook service only inside the functions: they import the
connector at module level, so a top-level import here would be a cycle.

A unit key comes from a node's attrs, which a document's content can influence: it is
validated as an Onshape id before any use, and no message here echoes it.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from solus_api.connectors.contracts import ConnectorError

if TYPE_CHECKING:
    from solus_api.connectors.onshape import OnshapeConnector
    from solus_api.connectors.quota import QuotaState
    from solus_api.core.config import Settings
    from solus_api.models import Source

logger = logging.getLogger(__name__)

#: The cursor's per-document maps (`OnshapeConnector.sync`): change tokens and the resolved
#: default workspace. `detect_changes` compares the first's key set with the selection.
_OSU_MICROVERSIONS: Final = "microversions"
_OSU_PROJECTION: Final = "projection_version"
#: The attr every node of a document carries (the document root and each element's provenance).
_OSU_DOCUMENT_ATTR: Final = "document_id"
#: `sync_unit_types.NAME_MAX_CHARS`: a unit label is shown as a name.
_OSU_LABEL_MAX: Final = 160

#: The upper bound's terms (the call sequence of `OnshapeConnector.sync` for one document).
#: Per document: the change probe, the default-workspace read on first sight (no workspace in
#: the cursor yet) and the element listing.
_OSU_DOCUMENT_CALLS: Final = 3
#: Per exportable element: the revision read before and after the export, the translation
#: request and the download; the status polls are the connector's own poll allowance.
_OSU_ELEMENT_CALLS: Final = 4
#: A Part Studio also reads its parts metadata.
_OSU_STUDIO_CALLS: Final = 1
_OSU_STUDIO: Final = "PARTSTUDIO"


def _osu_unit(unit_key: object) -> str:
    """The unit key as a validated document id, or `ValueError` (never echoing the value)."""
    from solus_api.connectors.onshape import ONSHAPE_ID_RE

    if not isinstance(unit_key, str) or not ONSHAPE_ID_RE.fullmatch(unit_key):
        raise ValueError("the unit key is not a document id")
    return unit_key


def _osu_label(name: str | None, document_id: str) -> str:
    text = name.strip() if isinstance(name, str) else ""
    return text[:_OSU_LABEL_MAX] if text else document_id


def sync_unit_of(
    connector: OnshapeConnector,
    attrs: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
    name: str | None = None,
) -> tuple[str, str] | None:
    """`(document id, label)` for a node of a document, or None: the whole source.

    With the source's `config`, a legacy single-element config (no selection) answers None:
    it syncs whole. `name` is the document node's name when the caller holds it (attrs do
    not carry it); the label is the id otherwise."""
    from solus_api.connectors.onshape import SELECTION_KEY

    if config is not None and config.get(SELECTION_KEY) is None:
        return None
    try:
        document_id = _osu_unit(attrs.get(_OSU_DOCUMENT_ATTR))
    except ValueError:
        return None
    return document_id, _osu_label(name, document_id)


def narrow_config(
    connector: OnshapeConnector, config: Mapping[str, Any], unit_key: str
) -> dict[str, Any]:
    """A deep COPY of `config` tracking the one document; the stored config is never changed.

    Refuses (`ValueError`) a malformed key, a legacy single-element config, an unreadable
    selection and a document the selection does not track: `tracked_document_ids` is the
    security boundary, so a node cannot widen what its source syncs."""
    from solus_api.connectors.onshape import SELECTION_KEY, tracked_document_ids

    document_id = _osu_unit(unit_key)
    if config.get(SELECTION_KEY) is None:
        raise ValueError("a source without a document selection syncs whole")
    try:
        tracked = tracked_document_ids(config)
    except ConnectorError as exc:
        raise ValueError("the source's document selection is unreadable") from exc
    if document_id not in tracked:
        raise ValueError("the source does not track this unit")
    return {**copy.deepcopy(dict(config)), SELECTION_KEY: [document_id]}


def unit_key_prefix(connector: OnshapeConnector, unit_key: str) -> str:
    """Every entity of a document has an `external_ref` under `{document}:`: the root is
    `{document}:document`, an element's nodes `{document}:{element}:...`. Ids hold letters
    and digits only, so `dA:` is never a prefix of `dA2:`."""
    return f"{_osu_unit(unit_key)}:"


def _osu_merge_map(old: object, new: object, document_id: str) -> dict[str, Any]:
    """`old`'s entries for every other document, plus `new`'s entry for this one (if any)."""
    merged = {k: v for k, v in old.items() if k != document_id} if isinstance(old, dict) else {}
    if isinstance(new, dict) and document_id in new:
        merged[document_id] = new[document_id]
    return merged


def merge_cursor(
    connector: OnshapeConnector,
    old: Mapping[str, Any],
    new: Mapping[str, Any],
    unit_key: str,
) -> dict[str, Any]:
    """The source cursor after a unit sync: a NEW dict holding every other document's
    change token and workspace from `old`, and the unit's from `new` (the token the sync
    observed). The key set therefore still equals the selection, so `detect_changes` does
    not read the other documents as changed. The projection version stays `old`'s while
    another document is cursored (a stale one still needs its reparse)."""
    from solus_api.connectors.onshape import WORKSPACES_KEY

    document_id = _osu_unit(unit_key)
    merged = copy.deepcopy(dict(old))
    for key in (_OSU_MICROVERSIONS, WORKSPACES_KEY):
        merged[key] = _osu_merge_map(old.get(key), new.get(key), document_id)
    others = set(merged[_OSU_MICROVERSIONS]) - {document_id}
    projection = old.get(_OSU_PROJECTION) if others else new.get(_OSU_PROJECTION)
    merged.pop(_OSU_PROJECTION, None)
    if projection is not None:
        merged[_OSU_PROJECTION] = projection
    return merged


def sync_call_budget(connector: OnshapeConnector) -> bool:
    """The provider counts calls against an annual allowance."""
    return True


def estimate_sync_calls(
    connector: OnshapeConnector, unit_key: str, element_kinds: Sequence[str]
) -> int:
    """An upper bound on one document's sync, computed with zero calls: the document's
    probe, workspace and listing, then per exportable element (an assembly or a Part Studio,
    by Onshape `elementType`) its revision reads, translation, download and every status
    poll the connector allows, and one parts read more per Part Studio. An unknown kind (an
    empty word, or not a string) counts as a Part Studio, the dearest, so the answer stays an
    upper bound; other known kinds (drawings, Variable Studios) are not exported: cost 0."""
    from solus_api.connectors.onshape import EXPORTABLE_COLLECTIONS

    _osu_unit(unit_key)
    polls = max(connector._poll_attempts, 1)
    total = _OSU_DOCUMENT_CALLS
    for kind in element_kinds:
        word = kind.upper() if isinstance(kind, str) and kind else _OSU_STUDIO
        if word in EXPORTABLE_COLLECTIONS:
            total += _OSU_ELEMENT_CALLS + polls + (_OSU_STUDIO_CALLS if word == _OSU_STUDIO else 0)
    return total


async def quota_state(
    connector: OnshapeConnector, settings: Settings, redis: object | None, source: Source
) -> QuotaState | None:
    """The call meter's position for this source's account ledger (used, allowance, band),
    built exactly as every metered construction builds it; None with no Redis (a position
    that read "ok" because the ledger was unreachable would be a fiction). Zero calls; reads
    the ledger only, never a credential."""
    if redis is None:
        return None
    from solus_api.connectors.registry import ConnectorContext, _onshape_meter
    from solus_api.services.connections import account_ref_for, onshape_application_for

    meter = _onshape_meter(
        settings,
        redis,
        ConnectorContext(
            project_id=source.project_id,
            team_id=source.team_id,
            account_ref=account_ref_for(source),
            onshape_application=onshape_application_for(source),
        ),
    )
    return await meter.state()


def notices_are_free(connector: OnshapeConnector, source: Source) -> bool:
    """True while every tracked document has a verified-delivering webhook subscription, so
    change notices arrive without probe calls. False on any unreadable config or state."""
    from solus_api.connectors.onshape import tracked_document_ids
    from solus_api.services.onshape_webhooks import healthy_subscription, state_for

    try:
        return healthy_subscription(state_for(source), tracked_document_ids(source.config))
    except (ConnectorError, AttributeError, TypeError, ValueError):
        return False


def acknowledge_notice(connector: OnshapeConnector, source: Source) -> None:
    """Mark the source's pending change generation seen, in place on the ORM row (the caller
    commits). Only `acknowledged` moves (never backwards): the recovery backoff and the hint
    times belong to the sync that `worker._run` acknowledges, and are left as they are. A
    seen or unreadable state is left untouched, and so is a generation an approved CAD write
    holds or owes (A23 a, b): its whole-source reconcile's own run acknowledges it."""
    from solus_api.services.onshape_webhooks import (
        active_write_holds,
        reconcile_owed,
        save_state,
        state_for,
    )

    try:
        state = state_for(source)
        generation = int(state.get("generation", 0))
        acknowledged = int(state.get("acknowledged", 0))
    except (AttributeError, TypeError, ValueError):
        logger.warning("change notice not acknowledged: unreadable webhook state %s", source.id)
        return
    if active_write_holds(state) or reconcile_owed(state):
        logger.info("change notice not acknowledged: a CAD write's reconcile source=%s", source.id)
        return
    if generation > acknowledged:
        save_state(source, {**state, "acknowledged": generation})
