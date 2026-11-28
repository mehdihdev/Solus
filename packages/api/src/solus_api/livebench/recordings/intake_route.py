"""SOLUSDEV-330 P6-15: the upload of one recording file and its job read (P6 spec 1.5, 1.18).

The checks run in 1.5's order, each before the next, and a refusal reads nothing more of the body.
The body is streamed (`request.stream()`, never `form()` or `body()`, never held in memory) into a
private spool file, counted while it is read against the length checked once at the start, its
magic checked before the second chunk. The 202 hands the file to the job runner (`import_jobs`):
no conversion runs here. Logs and events carry ids, fixed words and counts, never the input."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Final
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from solus_api.agent.cards import single_line
from solus_api.core.config import REPO_ROOT, Settings
from solus_api.core.errors import APIError, error_response
from solus_api.core.responses import envelope
from solus_api.deps import (
    ProjectContext,
    ProjectCtx,
    SessionDep,
    SettingsDep,
    require_role,
    require_verified,
)
from solus_api.hardware.store import robot_root
from solus_api.livebench.recordings import import_types as it
from solus_api.livebench.recordings.import_jobs import (
    ImportSlot,
    RecordingImports,
    import_spool_dir,
)
from solus_api.livebench.runs.recording_types import PROJECT_RECORDING_CAP
from solus_api.livebench.runs.recording_writer import SpoolRefusedError, claim_spool
from solus_api.livebench.runs.run_recorder import recording_bytes_used
from solus_api.models import Role, utcnow
from solus_api.services.events import emit_event
from solus_api.services.upload_budget import UploadBudget

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/bench/recordings",
    dependencies=[Depends(require_verified)],
)

_IR_OCTET: Final = "application/octet-stream"
_IR_PART_FLAGS: Final = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
_IR_FILE_MODE: Final = 0o600
_IR_HEAD_BYTES: Final = len(it.SQLITE_MAGIC)  # the first 16 bytes decide the format
_IR_LENGTH_DIGITS: Final = 19  # a declared length is ASCII digits, at most this many
_IR_NOT_IN_A_NAME: Final = frozenset("/\\\x00")
_IR_SLOT_RETRY_SECONDS: Final = 60
_IR_BYTES_RETRY_SECONDS: Final = 3600
_IR_LOCAL_ONLY: Final = "Recordings open on your own computer's Solus."
_IR_BAD_NAME: Final = "A recording's file name is one line with no folder in it."
_IR_NOT_FOUND: Final = "Import not found"


@dataclass(frozen=True)
class _IrRefusal:
    """One refusal of 1.5: its answer, the `rate_limit.exceeded` budget word it emits (with its
    retry), and the `bench.recording_import_refused` reason it emits (steps 6, 7 and 9)."""

    status: int
    code: str
    message: str
    budget: str | None = None
    retry: int = _IR_SLOT_RETRY_SECONDS
    reason: str | None = None


_IR_IN_FLIGHT: Final = _IrRefusal(
    409, "import_in_flight", "One recording is already being opened.",
    budget="recording_import_in_flight",
)  # fmt: skip
_IR_QUEUE_FULL: Final = _IrRefusal(
    429, "rate_limited", "Solus is opening as many recordings as it can. Try again in a minute.",
    budget="recording_import_queue",
)  # fmt: skip
_IR_TEAM_BYTES: Final = _IrRefusal(
    429, "rate_limited",
    "This team has opened its hour's share of recordings. Try again in an hour.",
    budget="recording_import_bytes", retry=_IR_BYTES_RETRY_SECONDS,
)  # fmt: skip
_IR_USER_BYTES: Final = _IrRefusal(
    429, "rate_limited",
    "You have opened your hour's share of recordings. Try again in an hour.",
    budget="recording_import_bytes_user", retry=_IR_BYTES_RETRY_SECONDS,
)  # fmt: skip
_IR_CAP: Final = _IrRefusal(
    409, "project_cap", "This project holds 20 GiB of recordings, its limit.",
    reason="project_cap",
)  # fmt: skip
_IR_SPOOL: Final = _IrRefusal(
    503, "source_unavailable", "Solus cannot keep a recording here.", reason="source_unavailable"
)
_IR_DISK: Final = _IrRefusal(
    507, "insufficient_storage", "There is not enough free disk space to open this recording.",
    reason="insufficient_storage",
)  # fmt: skip
_IR_TOO_LARGE: Final = _IrRefusal(
    413, "payload_too_large", "The upload is longer than it said.", reason="too_large"
)
_IR_SHORT: Final = _IrRefusal(400, "short_body", "The upload ended early.", reason="short_body")
_IR_NOT_A_BAG: Final = _IrRefusal(
    415, "not_a_recording", "Solus opens an MCAP file or a ROS 2 .db3 file.",
    reason="not_a_recording",
)  # fmt: skip


class _IrRefusedError(Exception):
    def __init__(self, refusal: _IrRefusal) -> None:
        super().__init__(refusal.code)
        self.refusal = refusal


@dataclass(frozen=True)
class _IrAsk:
    """What one upload asks: its file name, its robot, its declared length, its new id."""

    name: str
    robot_id: UUID | None
    length: int
    import_id: UUID


@dataclass
class _IrTally:
    """One upload's counters, for its refund: the bytes of its body read so far, and the windows
    of the two budgets its length was charged in (None until both have taken it)."""

    read: int = 0
    windows: tuple[int, int] | None = None


def _ir_name(name: str) -> None:
    """1.5 step 2: one printable line of 1 to 255 characters, no path, not hidden."""
    cap = it.IMPORT_NAME_MAX_CHARS
    fits = 0 < len(name) <= cap and single_line(name, cap) == name
    if not fits or name.startswith(".") or not _IR_NOT_IN_A_NAME.isdisjoint(name):
        raise APIError(422, "validation_error", _IR_BAD_NAME)


def _ir_length(request: Request) -> int:
    """1.5 steps 3 and 4: an octet stream, its length present, an integer, within the bounds.
    The ONE read of the header: the body is counted against this number, never the header."""
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != _IR_OCTET:
        raise APIError(415, "unsupported_media_type", "Send the file as application/octet-stream.")
    declared = request.headers.get("content-length")
    if declared is None or not (declared.isascii() and declared.isdigit()):
        raise APIError(411, "length_required", "Content-Length is required.")
    # More digits than any real size is too large, and such a number never reaches `int()`.
    length = it.IMPORT_MAX_BYTES + 1 if len(declared) > _IR_LENGTH_DIGITS else int(declared)
    if length < it.IMPORT_MIN_BYTES:
        raise APIError(422, "validation_error", "A recording file holds at least 64 bytes.")
    if length > it.IMPORT_MAX_BYTES:
        raise APIError(413, "payload_too_large", "Solus opens a recording of at most 512 MiB.")
    return length


def _ir_spool(settings: Settings, length: int) -> Path:
    """1.5 step 7: the import spool, private and outside the repository, with room enough."""
    spool = import_spool_dir(settings)
    try:
        if spool.resolve().is_relative_to(REPO_ROOT.resolve()):
            raise SpoolRefusedError("the import spool is inside the repository")
        claim_spool(spool)
        free = shutil.disk_usage(spool).free
    except OSError as exc:
        logger.error("recording import spool refused: error=%s", type(exc).__name__)
        raise _IrRefusedError(_IR_SPOOL) from exc
    if free < length + it.CHILD_OUTPUT_MAX_BYTES + it.IMPORT_SPOOL_FREE_SLACK:
        logger.warning("recording import spool full: free=%s length=%s", free, length)
        raise _IrRefusedError(_IR_DISK)
    return spool


def _ir_budgets(request: Request) -> tuple[UploadBudget, UploadBudget]:
    state = request.app.state
    return state.recording_import_byte_limiter, state.recording_import_user_byte_limiter


async def _ir_spend(
    request: Request, ctx: ProjectContext, settings: Settings, length: int, tally: _IrTally
) -> None:
    """1.5 step 8: both budgets bumped by the declared length; a refused bump is refunded. Once
    both have taken it, `tally.windows` names the hour it was charged in (C10)."""
    team, user = _ir_budgets(request)
    team_key, user_key = str(ctx.team.id), str(ctx.user.id)
    team_hour, spent = await _ir_bump(team, team_key, length)
    if spent > settings.bench_recording_import_bytes_per_hour_per_team:
        await _ir_give_back(team, team_key, length, team_hour)
        raise _IrRefusedError(_IR_TEAM_BYTES)
    user_hour, spent = await _ir_bump(user, user_key, length)
    if spent > settings.bench_recording_import_bytes_per_hour_per_user:
        await _ir_give_back(user, user_key, length, user_hour)
        await _ir_give_back(team, team_key, length, team_hour)
        raise _IrRefusedError(_IR_USER_BYTES)
    tally.windows = (team_hour, user_hour)


async def _ir_bump(budget: UploadBudget, key: str, amount: int) -> tuple[int, int]:
    """The window this bump lands in and its total: read once and handed to the bump, so each
    budget keeps the hour IT was charged in (another budget's bump may wait on the shared
    counter while the hour turns)."""
    window = budget.window()
    return window, await budget.bump(key, amount, window=window)


async def _ir_give_back(budget: UploadBudget, key: str, amount: int, window: int) -> None:
    """`amount` refunded to `budget` into `window` (its charge's) itself, and only while it is
    the current one: never into a later hour, where it would be allowance nobody paid for
    (C10); the per-process fallback counts only the current hour, hence the check."""
    if budget.window() == window:
        await budget.bump(key, -amount, window=window)


async def _ir_refund(
    request: Request, ctx: ProjectContext, charge: asyncio.Future[None], tally: _IrTally,
    length: int,
) -> None:  # fmt: skip
    """The bytes that never arrived of a refused or cancelled body, given back to both budgets
    (C10): after the charge has ended, so a request cancelled while it was being charged gets it
    back too, and only into the hour it was charged in (never allowance for a later one)."""
    await asyncio.wait([charge])
    if not charge.cancelled():
        charge.exception()  # a refused charge gave back its own: its error is read here, not lost
    team, user = _ir_budgets(request)
    unread = length - min(tally.read, length)
    if unread > 0 and tally.windows is not None:
        team_hour, user_hour = tally.windows
        await _ir_give_back(team, str(ctx.team.id), unread, team_hour)
        await _ir_give_back(user, str(ctx.user.id), unread, user_hour)  # its own hour, read now


def _ir_format(head: bytes) -> it.BagFormat | None:
    """None until 16 bytes have arrived; then the format, or the refusal."""
    if len(head) < _IR_HEAD_BYTES:
        return None
    if head.startswith(it.MCAP_MAGIC):
        return "mcap"
    if head == it.SQLITE_MAGIC:
        return "ros2_db3"
    raise _IrRefusedError(_IR_NOT_A_BAG)


def _ir_write(stream: BinaryIO, chunk: bytes) -> None:
    stream.write(chunk)


async def _ir_stream(
    request: Request, stream: BinaryIO, length: int, tally: _IrTally
) -> it.BagFormat:
    """1.5 step 9: every byte counted as it arrives; past the declared length it stops at once.
    C10: each chunk within the idle bound of the one before and the whole body within its wall
    bound; past either the body ended early (a stalled sender holds no reservation for ever)."""
    head, found = b"", None
    clock = asyncio.get_running_loop().time
    wall = clock() + it.IMPORT_BODY_WALL_SECONDS
    try:
        async with asyncio.timeout_at(min(clock() + it.IMPORT_BODY_IDLE_SECONDS, wall)) as gap:
            async for chunk in request.stream():
                gap.reschedule(min(clock() + it.IMPORT_BODY_IDLE_SECONDS, wall))
                tally.read += len(chunk)
                if tally.read > length:
                    raise _IrRefusedError(_IR_TOO_LARGE)
                if found is None:
                    head += chunk[: _IR_HEAD_BYTES - len(head)]
                    found = _ir_format(head)
                _ir_write(stream, chunk)
    except TimeoutError:
        raise _IrRefusedError(_IR_SHORT) from None
    if tally.read < length or found is None:
        raise _IrRefusedError(_IR_SHORT)
    return found


async def _ir_spooled(request: Request, part: Path, length: int, tally: _IrTally) -> it.BagFormat:
    """The body into `part` (a new private file, no link followed), renamed `.bag` when whole."""
    try:
        with os.fdopen(os.open(part, _IR_PART_FLAGS, _IR_FILE_MODE), "wb") as stream:
            found = await _ir_stream(request, stream, length, tally)
        os.rename(part, part.with_suffix(".bag"))
    except ClientDisconnect:
        raise _IrRefusedError(_IR_SHORT) from None
    except OSError as exc:
        logger.error("recording upload not spooled: error=%s", type(exc).__name__)
        raise _IrRefusedError(_IR_DISK) from exc
    return found


async def _ir_take(
    request: Request, ctx: ProjectContext, session: AsyncSession, settings: Settings,
    slot: ImportSlot, ask: _IrAsk,
) -> dict[str, Any]:  # fmt: skip
    """1.5 steps 6 to 10, the reservation held."""
    if await recording_bytes_used(session, ctx.project.id) >= PROJECT_RECORDING_CAP:
        raise _IrRefusedError(_IR_CAP)
    part = _ir_spool(settings, ask.length) / f"{ask.import_id}.part"
    await session.commit()  # no connection is held while the body is read
    tally = _IrTally()
    charge = asyncio.ensure_future(_ir_spend(request, ctx, settings, ask.length, tally))
    try:
        await asyncio.shield(charge)  # a cancellation never leaves the charge half made (C10)
        found = await _ir_spooled(request, part, ask.length, tally)
    except BaseException:
        await asyncio.shield(_ir_refund(request, ctx, charge, tally, ask.length))
        raise
    finally:
        part.unlink(missing_ok=True)
    now = utcnow()
    job = it.ImportJobOut(
        import_id=ask.import_id, state="queued", name=ask.name, format=found, bytes=ask.length,
        created_at=now, updated_at=now,
    )  # fmt: skip
    imports: RecordingImports = request.app.state.bench_recordings
    imports.queue(
        slot, job, spool_file=part.with_suffix(".bag"), project_id=ctx.project.id,
        team_id=ctx.team.id, user_id=ctx.user.id, robot_id=ask.robot_id,
    )  # fmt: skip
    payload = {"import_id": str(ask.import_id), "format": found, "bytes": ask.length}
    emit_event(
        session, user=ctx.user, event_type="bench.recording_import_started", team_id=ctx.team.id,
        project_id=ctx.project.id, payload=payload,
    )  # fmt: skip
    user_id = ctx.user.id  # read before a rollback expires it
    try:  # the job is queued and runs whatever happens here: its 202 is the answer
        await session.commit()
    except SQLAlchemyError as exc:
        await session.rollback()
        logger.error(
            "recording import started event not stored: import=%s error=%s",
            ask.import_id, type(exc).__name__,
        )  # fmt: skip
    logger.info(
        "recording upload accepted: import=%s format=%s bytes=%s user=%s",
        ask.import_id, found, ask.length, user_id,
    )  # fmt: skip
    return envelope(job.model_dump(mode="json"))


async def _ir_refused(session: AsyncSession, ctx: ProjectContext, refusal: _IrRefusal) -> Response:
    """The refusal's answer, after the events it emits (each feeds abuse detection)."""
    ids = {"team_id": ctx.team.id, "project_id": ctx.project.id}
    if refusal.budget is not None:
        payload = {"budget": refusal.budget, "retry_after_seconds": refusal.retry}
        emit_event(session, user=ctx.user, event_type="rate_limit.exceeded", payload=payload, **ids)
    if refusal.reason is not None:
        payload = {"reason": refusal.reason}
        event = "bench.recording_import_refused"
        emit_event(session, user=ctx.user, event_type=event, payload=payload, **ids)
    await session.commit()
    logger.info(
        "recording upload refused: project=%s user=%s code=%s",
        ctx.project.id, ctx.user.id, refusal.code,
    )  # fmt: skip
    response = error_response(refusal.status, refusal.code, refusal.message)
    if refusal.status == 429:
        response.headers["Retry-After"] = str(refusal.retry)
    return response


@router.post("", status_code=202, response_model=None)
async def upload_recording(
    request: Request, ctx: ProjectCtx, session: SessionDep, settings: SettingsDep,
    name: str = Query(), robot_id: UUID | None = None,
) -> dict[str, Any] | Response:  # fmt: skip
    """1.5: one recording file, the raw body, checked in order; 202 with the queued job."""
    require_role(ctx, Role.MEMBER)
    if settings.app_env != "dev":
        raise APIError(503, "source_unavailable", _IR_LOCAL_ONLY)
    _ir_name(name)
    if robot_id is not None:
        await robot_root(session, ctx.project.id, robot_id)  # 404 alike: hidden, unknown, other
    ask = _IrAsk(name=name, robot_id=robot_id, length=_ir_length(request), import_id=uuid4())
    imports: RecordingImports = request.app.state.bench_recordings
    slot = imports.reserve(ctx.user.id)
    try:
        if slot == "in_flight" or slot == "queue_full":
            raise _IrRefusedError(_IR_IN_FLIGHT if slot == "in_flight" else _IR_QUEUE_FULL)
        return await _ir_take(request, ctx, session, settings, slot, ask)
    except _IrRefusedError as exc:
        return await _ir_refused(session, ctx, exc.refusal)
    finally:
        if isinstance(slot, ImportSlot):
            imports.release(slot)


@router.get("/{import_id}")
async def read_import_job(request: Request, import_id: UUID, ctx: ProjectCtx) -> dict[str, Any]:
    """1.5: the job, for its uploader in its project only; 404 alike for anyone else."""
    require_role(ctx, Role.MEMBER)
    imports: RecordingImports = request.app.state.bench_recordings
    job = imports.read(ctx.project.id, ctx.user.id, import_id)
    if job is None:
        raise APIError(404, "not_found", _IR_NOT_FOUND)
    return envelope(job.model_dump(mode="json"))
