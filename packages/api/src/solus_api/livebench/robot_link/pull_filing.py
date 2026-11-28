"""SOLUSDEV-330 P10-19 — a pulled robot segment filed into its finished run (P10 spec 1.12 "The
merge", K14, K34; decision 17). P6's `run_converter`, one conversion a process (`OneConversion`,
the import runner's too). Output files are stored only from bytes hashing to what it validated
(C1(d)), read under one directory descriptor, no link followed, each under an id named by the robot
segment's SHA-256: a segment the run holds is not filed again (K34 a). Then, the recorder's scope
bound: `lock_project` to the COMMIT, `store.record(lock=True)`, `store.load`, a copy naming a run
part its robot does not hold refused (K34 b), `store.save(final=True)`; the bytes dropped when that
fails (kept when in doubt). Robot times move by the brain's last offset; bytes stay as recorded;
nothing is judged. `write_state` writes `recording.robot` alone; `robot_seen` names the brain only
to its readers.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import shutil
import stat
import tempfile
from collections.abc import Awaitable, Callable, Container, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid5

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.graph.read_scope import bind_scope, current_scope, resolve_scope, system_view
from solus_api.graph.resolver import ALIASES
from solus_api.livebench.recordings.converter import Converted, ImportFailure, run_converter
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.robot_link.link_types import MAX_CAMERAS
from solus_api.livebench.robot_link.pull_client import PulledSegment
from solus_api.livebench.runs import store, store_saving
from solus_api.livebench.runs.models import RunManifest, RunSummary, SensorReference
from solus_api.livebench.runs.recording_types import (
    MAX_OVERVIEW_ROWS,
    MAX_RECORDING_DEVICES,
    MAX_SEGMENTS,
    OVERVIEW_BUCKET_COST,
    OVERVIEW_BUCKETS_MAX,
    OVERVIEW_BYTES,
    OVERVIEW_FIRST_BUCKET_MS,
    ROBOT_FILLED_GAPS,
    BagFormat,
    OverviewRow,
    RecordingSegment,
    RobotPullOut,
    RunRecording,
)
from solus_api.livebench.runs.run_recorder import SEGMENT_MEDIA_TYPE, emit_run_event
from solus_api.models import Artifact, GraphEdge, GraphEntity
from solus_api.services import artifacts as art
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

ROBOT_PULL_EVENT: Final = "bench.robot_recording_pull"  # 1.15 row 5: each pull state change
_PF_READ: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # a FIFO never blocks
_PF_DIR: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_PF_US: Final = timedelta(microseconds=1)
_PF_ROW_HEAD: Final = 160 + 6 * 128  # a new row's keys at most (the overview's own estimate)
_PF_WORK: Final = "robot-convert"
_PF_NOT_FILED: Final = "robot segment not filed: run=%s check=%s"
_PF_STATE_LOST: Final = "robot pull state not written: run=%s state=%s error=%s"

Convert = Callable[..., Awaitable[Converted | ImportFailure]]
Sessions = async_sessionmaker[AsyncSession]
_Key = tuple[str, str]


class PullFilingError(Exception):
    """Nothing of the segment was filed; `word` is how the pull stops, `check` a closed word."""

    def __init__(self, check: str, word: str = "converter_failed") -> None:
        super().__init__(word)
        self.word, self.check = word, check


class OneConversion:
    """P6's rule, one conversion a process: `run_converter`'s shape, one call at a time."""

    def __init__(self, convert: Convert = run_converter) -> None:
        self._convert, self._lock = convert, asyncio.Lock()

    async def __call__(
        self, bag: Path, *, run_id: UUID, format: BagFormat, work: Path, out: Path
    ) -> Converted | ImportFailure:
        async with self._lock:
            return await self._convert(bag, run_id=run_id, format=format, work=work, out=out)


@dataclass(frozen=True, slots=True)
class PullTarget:
    """The run a robot copy is filed into, as whom, from which brain, at which offset (µs)."""

    project_id: UUID
    run_id: UUID
    recorder_id: UUID
    brain_id: UUID
    offset_us: int = 0
    foreign: frozenset[str] = frozenset()  # library ids its link refused: another computer's


def filled_spans(buckets: Iterable[int], bucket_ms: int) -> tuple[int, int]:
    """K14: the filled buckets merged into spans (touching ones are one span), the count bound
    at `ROBOT_FILLED_GAPS`, and their total length in ms."""
    held = sorted(set(buckets))
    spans = sum(1 for n, at in enumerate(held) if n == 0 or held[n - 1] != at - 1)
    return min(spans, ROBOT_FILLED_GAPS), len(held) * bucket_ms


# --- the merge (pure) -----------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _PfGrid:
    """The live run's overview grid, and where the copy's first bucket starts on it (µs)."""

    bucket_us: int
    span: int
    base_us: int
    width_us: int


def _pf_grid(live: RunManifest, got: RunManifest, offset: timedelta) -> _PfGrid:
    bucket = live.overview_bucket_ms or got.overview_bucket_ms or OVERVIEW_FIRST_BUCKET_MS
    span = max((len(row.lo) for row in live.overview), default=0) or OVERVIEW_BUCKETS_MAX
    base = (got.started_at + offset - live.started_at) // _PF_US
    return _PfGrid(bucket * 1000, span, base, got.overview_bucket_ms * 1000)


def _pf_placed(row: OverviewRow, grid: _PfGrid) -> dict[int, tuple[float, float]]:
    """The copy's buckets on the live grid, each by its centre; outside the grid, left out."""
    placed: dict[int, tuple[float, float]] = {}
    for n, (lo, hi) in enumerate(zip(row.lo, row.hi, strict=True)):
        at = (grid.base_us + n * grid.width_us + grid.width_us // 2) // grid.bucket_us
        if lo is None or hi is None or not 0 <= at < grid.span:
            continue
        held = placed.get(at)
        placed[at] = (lo, hi) if held is None else (min(held[0], lo), max(held[1], hi))
    return placed


def _pf_drawn(
    lo: list[float | None], hi: list[float | None], placed: Mapping[int, tuple[float, float]]
) -> set[int]:
    """Draw `placed` into the row's bucket lists (copies); answers the buckets it filled."""
    filled = {at for at in placed if lo[at] is None}
    for at, (low, high) in placed.items():
        was_lo, was_hi = lo[at], hi[at]
        lo[at] = low if was_lo is None else min(was_lo, low)
        hi[at] = high if was_hi is None else max(was_hi, high)
    return filled


def _pf_row(
    live: OverviewRow | None, row: OverviewRow, grid: _PfGrid, offset: timedelta, first: bool
) -> tuple[OverviewRow, set[int]]:
    """The live row with the copy drawn in: the copy's count replaces the live one the first
    time, later segments add theirs; times move by the offset."""
    lo: list[float | None] = list(live.lo) if live else [None] * grid.span
    hi: list[float | None] = list(live.hi) if live else [None] * grid.span
    filled = _pf_drawn(lo, hi, _pf_placed(row, grid))
    first_at, last_at = row.first_at + offset, row.last_at + offset
    if live is None:
        update: dict[str, Any] = {"first_at": first_at, "last_at": last_at}
        return row.model_copy(update={**update, "lo": lo, "hi": hi}), filled
    update = {
        "count": row.count + (0 if first else live.count), "lo": lo, "hi": hi,
        "first_at": min(live.first_at, first_at), "last_at": max(live.last_at, last_at),
        "min": min(live.min, row.min), "max": max(live.max, row.max),
    }  # fmt: skip
    return live.model_copy(update=update), filled


def _pf_room(rows: Iterable[OverviewRow]) -> int:
    return OVERVIEW_BYTES - sum(_PF_ROW_HEAD + len(r.lo) * OVERVIEW_BUCKET_COST for r in rows)


def _pf_mark(key: _Key) -> str:
    """The row's mark in `recording.robot_rows`: 16 hex of its (device, signal)'s SHA-256."""
    return hashlib.sha256("\0".join(key).encode()).hexdigest()[:16]


def _pf_overview(
    live: RunManifest, got: RunManifest, offset: timedelta, seen: frozenset[str],
    foreign: frozenset[str] = frozenset(),
) -> tuple[list[OverviewRow], set[int], set[str], int]:  # fmt: skip
    """The live overview with the copy's rows drawn in; a new row only where it fits. A row
    `seen` (marked by any earlier filing of a copy, any pull) adds the copy's count. A `foreign`
    id's rows (its link refused it: another computer owns it) are left out, the live row kept."""
    grid = _pf_grid(live, got, offset)
    rows = {(row.device_id, row.signal): row for row in live.overview}
    room, filled, marks = _pf_room(live.overview), set[int](), set[str]()
    for row in (r for r in got.overview if r.device_id not in foreign):
        key, cost = (row.device_id, row.signal), _PF_ROW_HEAD + grid.span * OVERVIEW_BUCKET_COST
        held, mark = rows.get(key), _pf_mark(key)
        if held is None and (len(rows) >= MAX_OVERVIEW_ROWS or cost > room):
            continue
        room -= cost if held is None else 0
        rows[key], drawn = _pf_row(held, row, grid, offset, mark not in seen)
        filled, marks = filled | drawn, marks | {mark}
    return [rows[key] for key in sorted(rows)], filled, marks, grid.bucket_us // 1000


def _pf_segments(
    live: RunManifest, got: Converted, ids: Mapping[str, UUID], offset: timedelta
) -> list[RecordingSegment]:
    """The run's segments, then the copy's (indexes after the run's last, times moved)."""
    base = max((segment.index for segment in live.segments), default=-1) + 1
    if base + len(got.result.segments) > MAX_SEGMENTS:
        raise PullFilingError("segments")
    added = [
        RecordingSegment(artifact_id=ids[s.file], index=base + n, from_at=s.from_at + offset,
                         to_at=s.to_at + offset, message_count=s.message_count, bytes=s.bytes)
        for n, s in enumerate(got.result.segments)
    ]  # fmt: skip
    return [*live.segments, *added]


def _pf_sensors(
    live: RunManifest, got: Converted, ids: Mapping[str, UUID], offset: timedelta
) -> list[SensorReference]:
    """The run's sensor rows, then the copy's camera and lidar rows (producer `recording`)."""
    added = []
    for row, stated in zip(got.manifest.sensors, got.result.sensors, strict=True):
        moved = row.segment and row.segment.model_copy(
            update={"from_at": row.segment.from_at + offset, "to_at": row.segment.to_at + offset}
        )
        update = {"timestamp": row.timestamp + offset, "segment": moved}
        added.append(row.model_copy(update={**update, "artifact_id": ids[stated.segment.file]}))
    return [*live.sensors, *added]


def _pf_manifest(
    live: RunManifest, got: Converted, ids: Mapping[str, UUID], offset: timedelta,
    seen: frozenset[str], foreign: frozenset[str] = frozenset(),
) -> tuple[RunManifest, set[int], set[str], int]:  # fmt: skip
    rows, filled, marks, bucket_ms = _pf_overview(live, got.manifest, offset, seen, foreign)
    devices = list(dict.fromkeys([*live.devices, *got.manifest.devices]))[:MAX_RECORDING_DEVICES]
    stated: dict[str, Any] = {
        "segments": _pf_segments(live, got, ids, offset),
        "sensors": _pf_sensors(live, got, ids, offset), "devices": devices, "overview": rows,
        "overview_bucket_ms": bucket_ms if rows else live.overview_bucket_ms,
    }  # fmt: skip
    kept = live.model_dump(exclude=set(stated))
    return RunManifest.model_validate({**kept, **stated}), filled, marks, bucket_ms


def _pf_recording(
    held: RunRecording, manifest: RunManifest, got: Converted, robot: RobotPullOut,
    marks: Iterable[str],
) -> RunRecording:  # fmt: skip
    """The recording with the copy's segment added; the rows it counted marked (bounded: each a
    row of the overview, rows never removed)."""
    result, marked = got.result, sorted({*(held.robot_rows or ()), *marks})
    return RunRecording.model_validate({
        **held.model_dump(), "segments": manifest.segments, "robot": robot,
        "robot_rows": marked[:MAX_OVERVIEW_ROWS],
        "bytes": held.bytes + sum(segment.bytes for segment in result.segments),
        "written": held.written + sum(segment.message_count for segment in result.segments),
        "sensor_bytes": held.sensor_bytes + sum(s.segment.bytes for s in result.sensors),
    })  # fmt: skip


def _pf_admitted(
    live: RunManifest, got: RunManifest, ids: Mapping[str, UUID], own: Container[UUID]
) -> bool:
    """K34: False: the run holds it (a); refused: it names a part not in `own` (b, K28's list)."""
    held = {s.artifact_id for s in live.segments} | {s.artifact_id for s in live.sensors}
    if not held.isdisjoint(ids.values()):
        return False
    theirs = {part.device_id for part in live.parts if part.entity_id not in own}
    named = {*got.devices, *(row.device_id for row in got.overview)}
    if not theirs.isdisjoint(named | {s.device_id for s in got.sensors}):
        raise PullFilingError("foreign_device")
    return True


def _pf_ros2(aliases: object) -> set[str]:
    """The `ros2` alias device ids of one part's `sim_aliases` (stored JSON: checked)."""
    rows = aliases if isinstance(aliases, list) else []
    return {
        row["device_id"]
        for row in rows
        if isinstance(row, dict)
        and row.get("provider") == ROS2_ALIAS_TAG
        and isinstance(row.get("device_id"), str)
    }


async def _pf_topics(
    session: AsyncSession, project_id: UUID, live: RunManifest, own: Container[UUID]
) -> dict[str, UUID]:
    """M1: topic → the run part answering it by its `ros2` alias, from ONE query of the run's own
    parts (its robot held them, live, visible to the bound recorder). A topic two parts answer
    maps neither."""
    parts = [part.entity_id for part in live.parts if part.entity_id in own]
    if not parts:
        return {}
    stmt = select(GraphEntity.id, GraphEntity.attrs[ALIASES]).where(
        GraphEntity.project_id == project_id, current_scope(project_id).entity_predicate(),
        GraphEntity.id.in_(parts), GraphEntity.deleted_at.is_(None),
    )  # fmt: skip
    answers: dict[str, set[UUID]] = {}
    for part_id, aliases in await session.execute(stmt):
        for topic in _pf_ros2(aliases):
            answers.setdefault(topic, set()).add(part_id)
    return {topic: next(iter(ids)) for topic, ids in answers.items() if len(ids) == 1}


def _pf_named(
    got: RunManifest, by_part: Mapping[UUID, str], topics: Mapping[str, UUID]
) -> dict[str, str]:
    """The copy's camera device ids (name order, at most `MAX_CAMERAS`) → the run part's device
    id; a part takes one row of the copy: one it already keys, else the first topic to it."""
    keyed = {s.device_id for s in got.sensors} & set(by_part.values())
    cameras = sorted({s.device_id for s in got.sensors if s.kind == "camera"} - keyed)
    named: dict[str, str] = {}
    for device in cameras[:MAX_CAMERAS]:
        part = topics.get(device)
        target = by_part.get(part) if part is not None else None
        if target is not None and target not in keyed and target not in named.values():
            named = {**named, device: target}
    return named


async def _pf_cameras(
    session: AsyncSession, project_id: UUID, live: RunManifest, got: Converted,
    own: Container[UUID],
) -> Converted:  # fmt: skip
    """The copy's camera rows named by a topic that one of the run's own parts answers (its
    `ros2` alias, `_pf_topics`) but that the run keys by another device id (the live link keys an
    image channel by the part's `external_ref`): renamed to the run's, so they land on that part.
    Bounded (M1): one query, `MAX_CAMERAS` rows considered. Any other row stays as recorded."""
    if live.robot_id is None or not any(s.kind == "camera" for s in got.manifest.sensors):
        return got
    topics = await _pf_topics(session, project_id, live, own)
    by_part = {part.entity_id: part.device_id for part in live.parts}
    named = _pf_named(got.manifest, by_part, topics)
    if not named:
        return got
    sensors = [
        s.model_copy(update={"device_id": named.get(s.device_id, s.device_id)})
        for s in got.manifest.sensors
    ]
    devices = list(dict.fromkeys(named.get(d, d) for d in got.manifest.devices))
    manifest = got.manifest.model_copy(update={"sensors": sensors, "devices": devices})
    return Converted(got.result, manifest, got.out_dir, got.digests)


async def _pf_held_then(
    session: AsyncSession, project_id: UUID, live: RunManifest, run: RunSummary
) -> frozenset[UUID]:
    """K34(b), ruled: the run's parts its robot held while the run ran (a `contains` edge from
    the robot that existed then, removed since or not, its part deleted since or not). No robot:
    none. Never the robot's live parts now: a part deleted or moved since stays its own."""
    if live.robot_id is None:
        return frozenset()
    edge, end = GraphEdge, run.ended_at or datetime.now(UTC)
    then = select(edge.dst_id).where(
        edge.project_id == project_id, edge.relation_type == "contains", edge.origin == "manual",
        edge.source_id.is_(None), edge.src_id == live.robot_id,
        edge.dst_id.in_([part.entity_id for part in live.parts]), edge.created_at <= end,
        or_(edge.deleted_at.is_(None), edge.deleted_at >= live.started_at),
    )  # fmt: skip
    return frozenset(await session.scalars(then))


# --- the files (worker-thread code) ---------------------------------------------------------
def _pf_files(got: Converted) -> dict[str, tuple[int, str]]:
    """Each output file to store: its size and its artifact tool (telemetry, then sensors)."""
    result = got.result
    files = {s.file: (s.bytes, art.RECORDING_TOOL) for s in result.segments}
    return files | {s.segment.file: (s.segment.bytes, art.RUN_SENSOR_TOOL) for s in result.sensors}


def _pf_one(dir_fd: int, name: str, size: int, digest: str | None) -> bytes:
    if digest is None:
        raise PullFilingError("unlisted")
    try:
        fd = os.open(name, _PF_READ, dir_fd=dir_fd)
    except OSError:
        raise PullFilingError("open") from None
    with os.fdopen(fd, "rb") as stream:
        regular = stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
        data = stream.read(size + 1) if regular else b""
    if len(data) != size or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), digest):
        raise PullFilingError("digest")
    return data


def _pf_read(got: Converted) -> dict[str, bytes]:
    """Every output file's bytes, once, only those hashing to what the converter validated."""
    dir_fd = os.open(got.out_dir, _PF_DIR)
    try:
        return {
            name: _pf_one(dir_fd, name, size, got.digests.get(name))
            for name, (size, _tool) in _pf_files(got).items()
        }
    finally:
        os.close(dir_fd)


def _pf_workroom(spool: Path) -> Path:
    """A fresh 0700 folder of ours for one conversion (its `work` and `out` inside)."""
    parent = spool / _PF_WORK
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if parent.is_symlink() or not parent.is_dir():
        raise PullFilingError("workroom")
    return Path(tempfile.mkdtemp(dir=parent))


@dataclass(slots=True)
class _PfHeld:
    """What a pull filed so far into one run: the buckets filled (the rows its copy counted are
    the stored `recording.robot_rows`)."""

    filled: frozenset[int] = frozenset()


@dataclass(slots=True)
class PullFiling:
    """Files a robot's pulled segments into their runs (1.12 "The merge")."""

    sessions: Sessions
    artifacts: ArtifactStore
    conversions: OneConversion
    spool: Path
    ttl_seconds: int
    _held: dict[UUID, _PfHeld] = field(default_factory=dict)

    def __init__(self, sessions: Sessions, artifacts: ArtifactStore, conversions: OneConversion,
                 *, spool: Path, ttl_seconds: int) -> None:  # fmt: skip
        self.sessions, self.artifacts, self.conversions = sessions, artifacts, conversions
        self.spool, self.ttl_seconds, self._held = spool, ttl_seconds, {}

    def forget(self, run_id: UUID) -> None:
        self._held.pop(run_id, None)

    async def file(
        self, target: PullTarget, pulled: PulledSegment, confirm: Callable[[], Awaitable[None]],
        robot_at: Callable[[int, int], RobotPullOut],
    ) -> RobotPullOut:  # fmt: skip
        """Convert, store, merge, save a segment, `confirm` it; `PullFilingError`: none filed."""
        room = await asyncio.to_thread(_pf_workroom, self.spool)
        try:
            got = await self.conversions(
                pulled.path, run_id=target.run_id, format="mcap", work=room / "w", out=room / "o"
            )
            if isinstance(got, ImportFailure):
                raise PullFilingError(got.reason)
            robot = await self._filed(target, pulled.sha256, got, robot_at)
        except PullFilingError as exc:
            logger.warning(_PF_NOT_FILED, target.run_id, exc.check)
            raise
        except Exception as exc:
            logger.warning(_PF_NOT_FILED, target.run_id, type(exc).__name__)
            raise PullFilingError("filing") from None
        finally:
            await asyncio.to_thread(shutil.rmtree, room, True)
        await confirm()
        return robot

    async def _filed(
        self, target: PullTarget, sha256: str, got: Converted,
        robot_at: Callable[[int, int], RobotPullOut],
    ) -> RobotPullOut:  # fmt: skip
        data = await asyncio.to_thread(_pf_read, got)
        ids = {name: uuid5(target.run_id, f"robot/{sha256}/{name}") for name in data}
        stored: list[UUID] = []
        try:
            fresh = not await self._holds(target.project_id, list(ids.values()))
            for name, blob in data.items() if fresh else ():
                await self.artifacts.put(str(ids[name]), blob)
                stored.append(ids[name])
            return await self._commit(target, got, ids, robot_at)
        except BaseException as exc:  # a cancel too: the bytes have no row unless in doubt
            if not store_saving.kept_in_doubt(exc):
                await asyncio.shield(self._drop(target.run_id, stored))
            raise

    async def _holds(self, project_id: UUID, ids: list[UUID]) -> bool:
        """K34(a): rows of these ids: filed before (a look; `_commit` decides under the lock)."""
        mine = Artifact.project_id == project_id
        async with self.sessions() as session:
            found = select(Artifact.id).where(mine, Artifact.id.in_(ids)).limit(1)
            return await session.scalar(found) is not None

    async def _drop(self, run_id: UUID, ids: list[UUID]) -> None:
        for artifact_id in ids:
            try:
                await self.artifacts.delete(str(artifact_id))
            except Exception as exc:
                said = "robot segment bytes not removed: run=%s artifact=%s error=%s"
                logger.warning(said, run_id, artifact_id, type(exc).__name__)

    async def _commit(
        self, target: PullTarget, got: Converted, ids: Mapping[str, UUID],
        robot_at: Callable[[int, int], RobotPullOut],
    ) -> RobotPullOut:  # fmt: skip
        project_id, run_id, held = target.project_id, target.run_id, self._held.get(target.run_id)
        held = held or _PfHeld()
        offset = timedelta(microseconds=target.offset_us)
        async with self.sessions() as session:
            with bind_scope(await resolve_scope(session, project_id, target.recorder_id)):
                await lock_project(session, project_id)  # held to the save's COMMIT
                entity = await store.record(session, project_id, run_id, lock=True)
                live = await store.load(
                    session, self.artifacts, entity, target.recorder_id, self.ttl_seconds
                )
                recorded = RunRecording.model_validate(entity.attrs.get(store.RECORDING))
                own = await _pf_held_then(session, project_id, live, store.summary(entity))
                got = await _pf_cameras(session, project_id, live, got, own)
                if not _pf_admitted(live, got.manifest, ids, own):  # held: nothing added again
                    return robot_at(*filled_spans(held.filled, live.overview_bucket_ms))
                seen = frozenset(recorded.robot_rows or ())  # any pull's, stored: a restart too
                manifest, filled, marks, bucket_ms = _pf_manifest(
                    live, got, ids, offset, seen, target.foreign
                )
                robot = robot_at(*filled_spans(held.filled | filled, bucket_ms))
                await self._rows(session, target, got, ids)
                recording = _pf_recording(recorded, manifest, got, robot, marks)
                await store.save(
                    session, self.artifacts, entity, store.summary(entity), manifest,
                    target.recorder_id, final=True, recording=recording,
                )  # fmt: skip
        self._held[run_id] = _PfHeld(held.filled | filled)
        return robot

    async def _rows(
        self, session: AsyncSession, target: PullTarget, got: Converted, ids: Mapping[str, UUID]
    ) -> None:
        for name, (size, tool) in _pf_files(got).items():
            row = await art.add_artifact_row(
                session, self.artifacts, ids[name], project_id=target.project_id,
                created_by=target.recorder_id, size_bytes=size, media_type=SEGMENT_MEDIA_TYPE,
                source_tool=tool, tool_call_id=None,
            )  # fmt: skip
            row.retained = True

    async def write_state(self, target: PullTarget, robot: RobotPullOut, *, changed: bool) -> None:
        """`recording.robot` alone, under the project's and the record's locks; a state change
        also emits its data event. Never raises: a run gone or unreadable is logged."""
        try:
            with system_view():
                async with self.sessions() as session:
                    await self._write(session, target, robot, changed)
        except Exception as exc:
            logger.warning(_PF_STATE_LOST, target.run_id, robot.state, type(exc).__name__)

    @staticmethod
    async def write_deleted(sessions: Sessions, target: PullTarget, robot: RobotPullOut) -> None:
        """R4's: the run's stored copy `robot` reads `deleted` (the robot answered its removed
        count; nothing else writes it). No data event (R4 emits its own). Never raises: logged."""
        gone = robot.model_copy(update={"state": "deleted", "updated_at": datetime.now(UTC)})
        try:
            with system_view():
                async with sessions() as session:
                    await PullFiling._write(session, target, gone, False)
        except Exception as exc:
            logger.warning(_PF_STATE_LOST, target.run_id, gone.state, type(exc).__name__)

    @staticmethod
    async def _write(
        session: AsyncSession, target: PullTarget, robot: RobotPullOut, changed: bool
    ) -> None:
        await lock_project(session, target.project_id)
        entity = await store.record(session, target.project_id, target.run_id, lock=True)
        held = RunRecording.model_validate(entity.attrs.get(store.RECORDING))
        stated = held.model_copy(update={"robot": robot}).model_dump(mode="json")
        entity.attrs = {**entity.attrs, store.RECORDING: stated}
        if changed:
            payload = robot.model_dump(
                mode="json", include={"state", "bytes_done", "bytes_total", "stopped_reason"}
            )
            payload = {"run_id": str(target.run_id), "brain_id": str(target.brain_id), **payload}
            await emit_run_event(
                session, user_id=target.recorder_id, project_id=target.project_id,
                event_type=ROBOT_PULL_EVENT, payload=payload,
            )  # fmt: skip
        await session.commit()


async def robot_seen(
    session: AsyncSession, project_id: UUID, recording: RunRecording | None
) -> RunRecording | None:
    """`recording` as the bound reader may read it: `robot.brain_id` null when that SSH brain
    is hidden from them (decision 17); `robot_rows`, the filing's own note, never; else
    unchanged."""
    if recording is not None and recording.robot_rows is not None:
        recording = recording.model_copy(update={"robot_rows": None})
    robot = recording.robot if recording is not None else None
    if recording is None or robot is None or robot.brain_id is None:
        return recording
    if robot.brain_id not in await current_scope(project_id).hidden_ids(session):
        return recording
    return recording.model_copy(update={"robot": robot.model_copy(update={"brain_id": None})})
