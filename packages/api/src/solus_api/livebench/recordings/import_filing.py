"""SOLUSDEV-330 P6-13: a converted recording filed as one recorded run (P6 spec 1.12, C1(d)).

As the importer: each output file is read ONCE through a descriptor of the out directory, never
through a link, and stored only when the SHA-256 of those bytes is the converter's (a process the
child left behind cannot change what is filed). A refusal files nothing and removes every byte
stored. No part, robot, survey row or edge is written. Logs: ids, counts, fixed words."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import logging
import os
import stat
from collections.abc import Coroutine, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Final, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, current_scope, resolve_scope
from solus_api.hardware.store import robot_root
from solus_api.livebench.recordings import recording_mapping as rm
from solus_api.livebench.recordings.converter import Converted, ImportFailure
from solus_api.livebench.recordings.import_types import ConvertResult
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store, store_saving
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject, RunSummary
from solus_api.livebench.runs.run_recorder import SEGMENT_MEDIA_TYPE, recording_bytes_used
from solus_api.livebench.runs.video_device_totals import seen_video_totals
from solus_api.livebench.sim_runs import robot_of_part
from solus_api.models import GraphEntity
from solus_api.services import artifacts as art
from solus_api.services.solus_graph import lock_project
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)

type Sessions = async_sessionmaker[AsyncSession]

#: The stored `recording.source` encodes within this (P6 1.4): a longer channel table is cut at
#: its tail, the cut counted in `channels_cut` (the slack: the digits the count may gain).
SOURCE_MAX_BYTES: Final = 256 * 1024
_IF_SOURCE_SLACK: Final = 16
_IF_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_IF_READ_FLAGS: Final = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # a FIFO never blocks
_IF_RUN_NAME_MAX: Final = 120
_IF_PART_NAME_MAX: Final = 512
_IF_TTL_SECONDS: Final = 3600  # a filed run's manifest is retained: the TTL never applies
_IF_WRITER_STOPS: Final = frozenset({"session_cap", "segment_limit"})
_IF_KEYS_A_LINE: Final = 64  # the most kept keys one in-doubt log line names


@dataclass(frozen=True)
class FiledRun:
    """The run a recording was filed as: its id, its mapped channels and all its channels."""

    run_id: UUID
    mapped: int
    channels: int


class FilingRefusedError(Exception):
    """Nothing filed; the job's reason: `project_cap`, `converter_failed`, `filing_failed`.
    `in_doubt`: the final save ended while its COMMIT was in flight and not known committed, so
    the run may exist after all (every byte was kept); the runner looks for it."""

    def __init__(self, failure: ImportFailure, *, in_doubt: bool = False) -> None:
        super().__init__(failure.reason)
        self.failure, self.in_doubt = failure, in_doubt


class _IfTap:
    """The store as the filing sees it: every key put; `saving`, the final save began (a
    cancellation then waits for it, never cuts it); `committed`, it returned; `in_doubt`, the
    save's own word (`kept_in_doubt`) that it ended while its COMMIT was in flight. Whether a
    byte may be dropped is decided only by `committed` and `in_doubt`, never by `saving`."""

    def __init__(self, inner: ArtifactStore) -> None:
        self._inner, self.backend = inner, inner.backend
        self.keys: tuple[str, ...] = ()
        self.saving = self.committed = self.in_doubt = False

    @property
    def kept(self) -> bool:
        """A row may name every stored byte: none may be dropped."""
        return self.committed or self.in_doubt

    async def put(self, key: str, data: bytes) -> None:
        self.keys = (*self.keys, key)
        await self._inner.put(key, data)

    async def get(self, key: str) -> bytes:
        return await self._inner.get(key)

    async def delete(self, key: str) -> None:
        await self._inner.delete(key)


@dataclass(frozen=True)
class _IfResolved:
    """The importer's resolution: device -> part, names, the record's roots, the survey hint."""

    scope: GraphReadScope
    parts: Mapping[str, UUID]
    names: Mapping[UUID, str]
    roots: tuple[UUID, ...]
    hint: tuple[UUID | None, int]


async def _if_names(session: AsyncSession, project_id: UUID, parts: list[UUID]) -> dict[UUID, str]:
    rows = await session.execute(
        select(GraphEntity.id, GraphEntity.name).where(
            GraphEntity.project_id == project_id, GraphEntity.id.in_(parts),
            current_scope(project_id).entity_predicate(),
        )
    )  # fmt: skip
    return {part: name for part, name in rows.tuples()}


async def _if_robot(session: AsyncSession, project_id: UUID, robot_id: UUID, run_id: UUID) -> None:
    """C6(a): the robot given at upload is still a live robot of the project the importer sees
    (the upload's own read, under the bound scope); else nothing is filed."""
    try:
        await robot_root(session, project_id, robot_id)
    except APIError:
        logger.warning(
            "recording filing refused: run=%s project=%s robot=%s reason=robot",
            run_id, project_id, robot_id,
        )  # fmt: skip
        raise FilingRefusedError(ImportFailure("filing_failed")) from None


async def _if_resolve(
    sessions: Sessions, project_id: UUID, user_id: UUID, result: ConvertResult,
    robot_id: UUID | None, run_id: UUID,
) -> _IfResolved:  # fmt: skip
    """1.12 step 1. Roots: the robot given at upload, else each part's robot, else the part."""
    async with sessions() as session:
        scope = await resolve_scope(session, project_id, user_id)
        with bind_scope(scope):
            if robot_id is not None:
                await _if_robot(session, project_id, robot_id, run_id)
            devices = sorted(channel.device_id for channel in result.channels)
            parts = await rm.resolve_channels(session, project_id, devices, robot_id=robot_id)
            topics = {channel.topic: channel.type for channel in result.channels}
            hint = await rm.survey_robot_hint(session, project_id, topics)
            names = await _if_names(session, project_id, list(parts.values()))
            roots = [robot_id] if robot_id is not None else [
                await robot_of_part(session, project_id, part) or part for part in parts.values()
            ]  # fmt: skip
    return _IfResolved(scope, parts, names, tuple(dict.fromkeys(roots)), hint)


def _if_fitting(fields: Mapping[str, Any], channels: Sequence[rt.RecordingChannel]) -> int:
    """How many of `channels`, from the head, the source holds within `SOURCE_MAX_BYTES`."""
    budget = SOURCE_MAX_BYTES - _IF_SOURCE_SLACK
    budget -= len(rt.RecordingSource(**fields).model_dump_json().encode())
    sizes = itertools.accumulate(len(c.model_dump_json().encode()) + 1 for c in channels)
    return sum(1 for total in sizes if total <= budget)  # a running total: a prefix


def _if_source(
    result: ConvertResult, resolved: _IfResolved, name: str, source_bytes: int
) -> rt.RecordingSource:
    """The stored source (1.4): each mapped channel with its part; cut at the tail, counted."""
    channels = [
        channel.model_copy(update={"part_id": resolved.parts.get(channel.device_id)})
        for channel in sorted(result.channels, key=lambda channel: channel.device_id)
    ]
    duration = result.ended_at - result.started_at
    fields: dict[str, Any] = {
        "file_name": name, "format": result.format, "bytes": source_bytes,
        "duration_ms": int(duration.total_seconds() * 1000), "rebased": result.rebased,
        "names_refused": result.names_refused, "messages_late": result.messages_late,
        "stop": result.stop, "robot_hint": resolved.hint[0], "robot_hint_overlap": resolved.hint[1],
    }  # fmt: skip
    kept = _if_fitting(fields, channels)
    if kept < len(channels):
        logger.warning("recording source cut: kept=%s of=%s", kept, len(channels))
    cut = result.channels_cut + len(channels) - kept
    return rt.RecordingSource(**fields, channels=channels[:kept], channels_cut=cut)


def _if_line(text: str | None) -> str:
    """A part's name as one line of at most 512 characters (its evidence's name)."""
    return " ".join((text or "").split())[:_IF_PART_NAME_MAX] or "Part"


def _if_manifest(
    converted: Converted, ids: Mapping[str, UUID], resolved: _IfResolved, robot_id: UUID | None
) -> RunManifest:
    """The validated manifest with the stored ids (in the order the converter checked)."""
    held, result = converted.manifest, converted.result
    segments = [
        row.model_copy(update={"artifact_id": ids[stated.file]})
        for row, stated in zip(held.segments, result.segments, strict=True)
    ]
    sensors = [
        row.model_copy(update={"artifact_id": ids[stated.segment.file]})
        for row, stated in zip(held.sensors, result.sensors, strict=True)
    ]
    evidence = [
        PartEvidence(entity_id=part, device_id=device, name=_if_line(resolved.names.get(part)))
        for device, part in resolved.parts.items()
    ]
    subject = RunSubject.model_validate(
        {"kind": "robot" if robot_id else "recording", "root_id": robot_id,
         "part_ids": sorted(set(resolved.parts.values())), "source": "recording"}
    )  # fmt: skip
    kept = held.model_dump(exclude={"segments", "sensors", "parts", "subject", "robot_id"})
    stated = {"segments": segments, "sensors": sensors, "parts": evidence, "subject": subject}
    return RunManifest.model_validate({**kept, **stated, "robot_id": robot_id})


def _if_run_name(name: str, started: datetime) -> str:
    """The file name without its extension when that is one line of at most 120 characters."""
    suffix = PurePosixPath(name).suffix
    stem = (name[: -len(suffix)] if suffix else name).strip()
    if stem and stem.isprintable() and len(stem) <= _IF_RUN_NAME_MAX:
        return stem
    return f"Recording {started.date().isoformat()}"


def _if_summary(run_id: UUID, name: str, result: ConvertResult, held: RunManifest) -> RunSummary:
    return RunSummary(
        id=run_id, robot_id=held.robot_id, subject=held.subject,
        name=_if_run_name(name, result.started_at), origin="recorded",
        status="truncated" if result.stop else "completed", started_at=result.started_at,
        ended_at=result.ended_at, packet_count=len(held.packets), session_ids=[],
    )  # fmt: skip


def _if_recording(
    result: ConvertResult, manifest: RunManifest, source: rt.RecordingSource
) -> rt.RunRecording:
    """The record's `recording`; sensor totals from the per-device ledger (bytes: every row's)."""
    devices = result.sensor_devices or []
    totals = seen_video_totals(devices, [entry.device_id for entry in devices])
    sensor_bytes = sum(sensor.segment.bytes for sensor in result.sensors)
    stop = cast("rt.StopReason", result.stop) if result.stop in _IF_WRITER_STOPS else None
    return rt.RunRecording(
        mode="full", segments=manifest.segments, gaps=result.gaps,
        bytes=sum(segment.bytes for segment in result.segments), written=result.written,
        dropped=result.dropped, stopped_at=result.stopped_at, stop_reason=stop,
        sensor_devices=result.sensor_devices, source=source,
        **{**totals, "sensor_bytes": sensor_bytes},
    )  # fmt: skip


def _if_files(result: ConvertResult) -> list[tuple[str, int, str]]:
    """Each output file to file: its name, its size and its tool (telemetry, then sensors)."""
    files = [(segment.file, segment.bytes, art.RECORDING_TOOL) for segment in result.segments]
    return files + [(s.segment.file, s.segment.bytes, art.RUN_SENSOR_TOOL) for s in result.sensors]


def _if_unverified(run_id: UUID, check: str) -> FilingRefusedError:
    """One line naming the run and the check (a closed word): never a file name, never a byte."""
    logger.warning("recording file refused at filing: run=%s check=%s", run_id, check)
    return FilingRefusedError(ImportFailure("converter_failed"))


def _if_read(dir_fd: int, name: str, size: int, digest: str | None, run_id: UUID) -> bytes:
    """`name` read once: a regular file of `size` bytes hashing to `digest` (None: never opened)."""
    if digest is None:
        raise _if_unverified(run_id, "unlisted")
    try:
        fd = os.open(name, _IF_READ_FLAGS, dir_fd=dir_fd)
    except OSError:
        raise _if_unverified(run_id, "open") from None
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise _if_unverified(run_id, "not_regular")
        data = stream.read(size + 1)
    if len(data) != size:
        raise _if_unverified(run_id, "size")
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), digest):
        raise _if_unverified(run_id, "digest")
    return data


async def _if_store(tap: _IfTap, converted: Converted, run_id: UUID) -> dict[str, UUID]:
    """1.12 step 2: each file's verified bytes stored, outside any lock, under ONE dir fd."""
    try:
        dir_fd = os.open(converted.out_dir, _IF_DIR_FLAGS)
    except OSError:
        raise _if_unverified(run_id, "directory") from None
    stored: dict[str, UUID] = {}
    try:
        for name, size, _tool in _if_files(converted.result):
            digest = converted.digests.get(name)
            data = await asyncio.to_thread(_if_read, dir_fd, name, size, digest, run_id)
            stored = {**stored, name: await art.store_artifact_bytes(tap, data)}
    finally:
        os.close(dir_fd)
    return stored


async def _if_drop(tap: _IfTap, run_id: UUID) -> None:
    """Every byte this filing stored, removed again: no blob is left without a row."""
    for key in tap.keys:
        try:
            await tap.delete(key)
        except Exception as exc:
            logger.warning(
                "recording filing cleanup failed: run=%s artifact=%s error=%s",
                run_id, key, type(exc).__name__,
            )  # fmt: skip
    logger.info("recording filing bytes removed: run=%s n=%s", run_id, len(tap.keys))


async def _if_drop_unless_kept(tap: _IfTap, run_id: UUID, project_id: UUID) -> None:
    """`_if_drop`, unless a row may name the bytes: committed, or the save's COMMIT in doubt.
    In doubt, every kept key is logged in the line's message (`_IF_KEYS_A_LINE` a line, ids
    and counts only): when that commit did not apply, the bytes have no row, and the keys are
    how they are found."""
    if tap.in_doubt and not tap.committed:
        chunks = list(itertools.batched(tap.keys, _IF_KEYS_A_LINE))
        for number, chunk in enumerate(chunks, start=1):
            logger.warning(
                "recording filing in doubt, bytes kept: run=%s project=%s chunk=%s of=%s n=%s"
                " keys=%s",
                run_id, project_id, number, len(chunks), len(tap.keys), ",".join(chunk),
            )  # fmt: skip
    if not tap.kept:
        await _if_drop(tap, run_id)


async def _if_commit(
    sessions: Sessions, tap: _IfTap, who: tuple[UUID, UUID], rows: Sequence[tuple[UUID, int, str]],
    info: RunSummary, manifest: RunManifest, recording: rt.RunRecording, roots: tuple[UUID, ...],
) -> None:  # fmt: skip
    """1.12 step 3 as `who`, under the project lock; a failure rolls back as the session closes."""
    project_id, user_id = who
    async with sessions() as session:
        await lock_project(session, project_id)
        if await recording_bytes_used(session, project_id) >= rt.PROJECT_RECORDING_CAP:
            logger.warning("recording filing at the project cap: run=%s", info.id)
            raise FilingRefusedError(ImportFailure("project_cap"))
        for artifact_id, size, tool in rows:
            artifact = await art.add_artifact_row(
                session, tap, artifact_id, project_id=project_id, created_by=user_id,
                size_bytes=size, media_type=SEGMENT_MEDIA_TYPE, source_tool=tool, tool_call_id=None,
            )  # fmt: skip
            artifact.retained = True
        entity = store.new_record(project_id, info, user_id, roots=roots, real=True)
        session.add(entity)
        await session.flush()
        tap.saving = True
        try:
            await store.save(
                session, tap, entity, info, manifest, user_id, final=True, recording=recording
            )
        except BaseException as exc:  # a cancel too: read on this task, before any wrapper
            tap.in_doubt = store_saving.kept_in_doubt(exc)
            raise
        tap.committed = True


async def _if_settled(commit: Coroutine[Any, Any, None], tap: _IfTap) -> None:
    """`commit` as its own task. A cancellation before the final save began ends it (nothing
    is committed); once it began, the cancellation waits for the save's own outcome, so
    `tap.kept` says whether rows may now hold the bytes. The cancellation is raised after."""
    task = asyncio.ensure_future(commit)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        if not tap.saving:
            task.cancel()
        while not task.done():  # a second cancellation waits too: the outcome decides the drop
            with suppress(asyncio.CancelledError):
                await asyncio.wait([task])
        if not task.cancelled():
            task.exception()  # the save logged its own failure; the cancellation goes on
        raise


async def _if_settled_drop(drop: Coroutine[Any, Any, None]) -> None:
    """A failed filing's drop, shielded (review round 7, finding 3): a cancellation landing
    while its bytes are dropped (a shutdown) waits for every key to be deleted or logged, then is
    raised. The drop never raises (each delete's failure is logged)."""
    task = asyncio.ensure_future(drop)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():  # a second cancellation waits too
            with suppress(asyncio.CancelledError):
                await asyncio.wait([task])
        raise


async def _if_file(
    sessions: Sessions, tap: _IfTap, converted: Converted, who: tuple[UUID, UUID], run_id: UUID,
    name: str, robot_id: UUID | None, source_bytes: int,
) -> FiledRun:  # fmt: skip
    result = converted.result
    resolved = await _if_resolve(sessions, *who, result, robot_id, run_id)
    source = _if_source(result, resolved, name, source_bytes)
    ids = await _if_store(tap, converted, run_id)
    manifest = _if_manifest(converted, ids, resolved, robot_id)
    rows = [(ids[file], size, tool) for file, size, tool in _if_files(result)]
    info = _if_summary(run_id, name, result, manifest)
    recording = _if_recording(result, manifest, source)
    with bind_scope(resolved.scope):
        committed = _if_commit(sessions, tap, who, rows, info, manifest, recording, resolved.roots)
        await _if_settled(committed, tap)
    return FiledRun(run_id=run_id, mapped=len(resolved.parts), channels=len(result.channels))


async def file_recording(
    sessionmaker: Sessions, artifacts: ArtifactStore, *, project_id: UUID, user_id: UUID,
    run_id: UUID, name: str, robot_id: UUID | None, source_bytes: int, converted: Converted,
) -> FiledRun:  # fmt: skip
    """File `converted` as one recorded run, as `user_id` (1.12). `FilingRefusedError`: nothing
    filed, every stored byte removed. A cancellation too, unless the final save committed: one
    that began is waited for, so no stored byte is left without its row. A save that ended while
    its COMMIT was in flight (`kept_in_doubt`) may have applied: nothing is removed, logged."""
    tap, who = _IfTap(artifacts), (project_id, user_id)
    try:
        filed = await _if_file(
            sessionmaker, tap, converted, who, run_id, name, robot_id, source_bytes
        )
    except asyncio.CancelledError:
        logger.warning("recording filing cancelled: run=%s project=%s", run_id, project_id)
        await asyncio.shield(_if_drop_unless_kept(tap, run_id, project_id))  # settled (f. 21)
        raise
    except FilingRefusedError:
        await _if_settled_drop(_if_drop(tap, run_id))
        raise
    except Exception as exc:
        logger.error(
            "recording filing failed: run=%s project=%s error=%s",
            run_id, project_id, type(exc).__name__,
        )  # fmt: skip
        await _if_settled_drop(_if_drop_unless_kept(tap, run_id, project_id))
        doubt = tap.in_doubt and not tap.committed
        raise FilingRefusedError(ImportFailure("filing_failed"), in_doubt=doubt) from exc
    logger.info(
        "recording filed: run=%s project=%s mapped=%s of=%s",
        run_id, project_id, filed.mapped, filed.channels,
    )  # fmt: skip
    return filed


def _if_mapped(
    manifest: RunManifest, recording: rt.RunRecording, part: GraphEntity, device_id: str
) -> tuple[RunManifest, rt.RunRecording]:
    """One more `PartEvidence` and subject part; that channel's part in the source."""
    subject, source = store.run_subject(manifest), recording.source
    assert source is not None  # the caller's check
    subject = subject.model_copy(update={"part_ids": sorted([*subject.part_ids, part.id])})
    evidence = PartEvidence(entity_id=part.id, device_id=device_id, name=_if_line(part.name))
    stated = {"parts": [*manifest.parts, evidence], "subject": subject}
    channels = [
        c.model_copy(update={"part_id": part.id}) if c.device_id == device_id else c
        for c in source.channels
    ]
    mapped = source.model_copy(update={"channels": channels})
    return manifest.model_copy(update=stated), recording.model_copy(update={"source": mapped})


def _if_refusal(
    manifest: RunManifest, source: rt.RecordingSource, part_id: UUID, device: str
) -> str | None:
    """`done` when already so; else why it no longer holds; None when it holds."""
    if any(p.entity_id == part_id and p.device_id == device for p in manifest.parts):
        return "done"
    channel = next((c for c in source.channels if c.device_id == device), None)
    if channel is None or channel.part_id is not None:
        return "channel"
    if any(p.entity_id == part_id or p.device_id == device for p in manifest.parts):
        return "evidence"
    return None


async def _if_refile(
    session: AsyncSession, artifacts: ArtifactStore, who: tuple[UUID, UUID], run_id: UUID,
    part_id: UUID, device_id: str,
) -> str:  # fmt: skip
    """`filed`, `done`, or the word of why nothing was written."""
    project_id, user_id = who
    await lock_project(session, project_id)
    entity = await store.record(session, project_id, run_id, lock=True)
    recording = rt.RunRecording.model_validate(entity.attrs.get(store.RECORDING))
    if recording.source is None:
        return "not_a_recording"
    manifest = await store.load(session, artifacts, entity, user_id, _IF_TTL_SECONDS)
    refusal = _if_refusal(manifest, recording.source, part_id, device_id)
    if refusal is not None:
        return refusal
    info = store.summary(entity)
    part = await rm.map_target(session, project_id, run_robot=info.robot_id, part_id=part_id)
    root = await robot_of_part(session, project_id, part_id) or part_id
    manifest, recording = _if_mapped(manifest, recording, part, device_id)
    await store.save(
        session, artifacts, entity, info, manifest, user_id, final=True, roots=[root],
        recording=recording,
    )  # fmt: skip
    return "filed"


async def refile_mapping(
    sessionmaker: Sessions, artifacts: ArtifactStore, *, project_id: UUID, user_id: UUID,
    run_id: UUID, part_id: UUID, device_id: str,
) -> bool:  # fmt: skip
    """One approved mapping onto a filed run, as the member (1.12), under the project lock and
    the record's row lock: True when it is filed or already was (the re-judge then runs); False
    with nothing written when it no longer holds (logged with the ids, never the device). A run
    that is no recording, is hidden or gone, or whose checkpoint is gone answers False."""
    try:
        async with sessionmaker() as session:
            with bind_scope(await resolve_scope(session, project_id, user_id)):
                word = await _if_refile(
                    session, artifacts, (project_id, user_id), run_id, part_id, device_id
                )
    except (APIError, ValueError) as exc:  # a refusal of a read, or a record that is no run
        word = getattr(exc, "code", type(exc).__name__)
    ids = (project_id, run_id, part_id)
    if word in ("filed", "done"):
        logger.info("recording mapping refiled: project=%s run=%s part=%s outcome=%s", *ids, word)
        return True
    logger.warning("recording mapping not refiled: project=%s run=%s part=%s reason=%s", *ids, word)
    return False
