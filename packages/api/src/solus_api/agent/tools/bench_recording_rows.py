"""SOLUSDEV-330 P6-18: `bench.open_run`'s `recording` block (P6 spec 1.17).

For a converted recording (a run whose `recording.source` is set) the summary's head gains
`recording`: the file, its format and length, its channels in the stored order (by device id,
which is what `bench.map_channel` takes), how many were left out to fit, whether it was judged,
the checks that need a limit and the hinted robot's name.

Who sees what (decision 17) is the topics read's own rule, never a second one: the table is
`recording_topics_route._rtr_table` over the member's visible manifest, under the member's bound
scope (the channels that manifest lists, a part only when it names it, the candidates and the
robot's name only when the member may see them), and the mapped parts' names are its
`_rtr_names`. Everything here came out of a file or the graph and is data: each text is one line
and cut (`bench_run_tools._run_line`) and reaches SOL as a JSON string value inside the block,
never as a key. The block shrinks first (channels dropped from the tail and counted in
`channels_more`) so the summary keeps its other rows inside `OPEN_RUN_CAP`. No filter of
findings here: SOL's live context leaves a recording's findings out by 1.14a's default.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.tools.bench_run_tools import (
    _EMPTY,
    _NEWLINE,
    OPEN_RUN_CAP,
    _row_size,
    _run_line,
)
from solus_api.core.errors import APIError
from solus_api.livebench.recordings.import_types import RecordingChannel, RecordingTopicsOut
from solus_api.livebench.recordings.recording_topics_route import (
    _rtr_names,
    _rtr_source,
    _rtr_table,
)
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store
from solus_api.livebench.runs.models import RunManifest
from solus_api.models import GraphEntity

#: the most characters each text keeps (a part's or robot's name as the run tools cut one)
_BRR_NAME: Final = 80
_BRR_FILE: Final = rt.IMPORT_NAME_MAX_CHARS
_BRR_TYPE: Final = rt.TYPE_MAX_CHARS
_BRR_DEVICE: Final = rt.DEVICE_MAX_CHARS
_BRR_LOOKS_LIKE: Final = 3
_BRR_RATE_DIGITS: Final = 2


def _brr_source(entity: GraphEntity) -> rt.RecordingSource | None:
    """The run's stored source; None for a recorded session (no source) and for one that no
    longer validates (the topics read's 404 is no block here)."""
    held = entity.attrs.get(store.RECORDING)
    if not isinstance(held, Mapping) or held.get("source") is None:
        return None
    try:
        return _rtr_source(entity)
    except APIError:
        return None


def _brr_channel(
    channel: RecordingChannel, names: Mapping[uuid.UUID, str], looks_like: list[str]
) -> dict[str, Any]:
    part = None if channel.part_id is None else names.get(channel.part_id)
    return {
        "device_id": _run_line(channel.device_id, _BRR_DEVICE),
        "type": _run_line(channel.type, _BRR_TYPE),
        "kind": channel.kind,
        "rate_hz": None if channel.rate_hz is None else round(channel.rate_hz, _BRR_RATE_DIGITS),
        "part": None if part is None else _run_line(part, _BRR_NAME),
        "looks_like": [_run_line(name, _BRR_NAME) for name in looks_like[:_BRR_LOOKS_LIKE]],
    }


async def recording_block(
    session: AsyncSession, project_id: uuid.UUID, entity: GraphEntity, manifest: RunManifest
) -> dict[str, Any] | None:
    """The `recording` block of a converted run as the member reads it, all its channels;
    None for a run that is not a converted recording. `manifest` is the member's visible one
    (`run_visibility.load_visible`), read under the member's bound scope."""
    source = _brr_source(entity)
    if source is None:
        return None
    table = RecordingTopicsOut.model_validate(
        await _rtr_table(session, project_id, source, manifest)
    )
    mapped = [channel.part_id for channel in table.channels if channel.part_id is not None]
    named = {part.entity_id: part.name for part in manifest.parts}
    names = {**named, **await _rtr_names(session, project_id, mapped)}
    hint = table.robot_hint_name
    return {
        "file": _run_line(table.file_name, _BRR_FILE),
        "format": table.format,
        "duration_ms": table.duration_ms,
        "channels": [
            _brr_channel(channel, names, table.candidates.get(channel.device_id, []))
            for channel in table.channels
        ],
        "channels_more": 0,
        "judged": table.judged,
        "unchecked": table.unchecked,
        "robot_hint": None if hint is None else _run_line(hint, _BRR_NAME),
    }


def _brr_view(block: Mapping[str, Any], shown: int) -> dict[str, Any]:
    channels = block["channels"]
    more = block["channels_more"] + len(channels) - shown
    return {**block, "channels": channels[:shown], "channels_more": more}


def fitted_recording(
    block: Mapping[str, Any], head: Callable[[int], Mapping[str, Any]], rows: Sequence[Any]
) -> dict[str, Any]:
    """`block` with the most of its first channels (at least none) that leave room, inside
    `OPEN_RUN_CAP`, for the summary's `head(len(rows))` and every one of its `rows`; the
    channels left out counted in `channels_more`. A channel row is far longer than the change
    of one in the count, so the fit fails once as channels are added: a bisection finds it."""
    rest = _EMPTY + sum(_row_size(row) + _NEWLINE for row in rows)
    whole = len(rows)

    def fits(view: dict[str, Any]) -> bool:
        return rest + _row_size({**head(whole), "recording": view}) <= OPEN_RUN_CAP

    low, high = 0, len(block["channels"])
    while low < high:
        middle = (low + high + 1) // 2
        if fits(_brr_view(block, middle)):
            low = middle
        else:
            high = middle - 1
    return _brr_view(block, low)
