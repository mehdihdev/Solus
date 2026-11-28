"""The row helpers of a run's save (`store.save`): the sensor files it keeps, the checkpoint it
retires and the drop of the bytes a failed save stored. Moved out of `store.py` unchanged
(SOLUSDEV-330 P6 review round 4); `store.py` imports them back."""

from __future__ import annotations

import asyncio
import logging
import typing
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.core.errors import APIError
from solus_api.livebench.runs.models import RunManifest
from solus_api.models import Artifact, GraphEntity, utcnow
from solus_api.services.artifacts import OWNED_TOOLS, RUN_SENSOR_TOOL
from solus_api.storage import ArtifactStore

logger = logging.getLogger(__name__)
#: The longest a failed save waits on the delete of the bytes it stored (inside its shield).
_SAVE_DROP_SECONDS: typing.Final = 10.0
#: The attribute a save's in-doubt failure carries (`kept_in_doubt`).
_IN_DOUBT: typing.Final = "_solus_save_kept_in_doubt"


async def _retain_sensors(
    session: AsyncSession, entity: GraphEntity, manifest: RunManifest
) -> None:
    """Keep the sensor files the manifest lists past the TTL, each marked a run's own
    (`RUN_SENSOR_TOOL`, what the generic routes refuse); 404 when one is not this project's live
    artifact, another owner's (a segment, a manifest, a plan's file) or kept (filed in `.solus`)."""
    if not manifest.sensors:
        return
    ids = {sensor.artifact_id for sensor in manifest.sensors}
    sensors = list(
        await session.scalars(
            select(Artifact)
            .where(
                Artifact.id.in_(ids),
                Artifact.project_id == entity.project_id,
                Artifact.deleted_at.is_(None),
            )
            .with_for_update()
        )
    )
    others = [s for s in sensors if s.source_tool != RUN_SENSOR_TOOL]  # a run's own: marked again
    if len(sensors) != len(ids) or any(s.retained or s.source_tool in OWNED_TOOLS for s in others):
        raise APIError(404, "not_found", "Sensor artifact not found")
    for sensor in sensors:
        sensor.retained, sensor.source_tool = True, RUN_SENSOR_TOOL


async def _retire_checkpoint(session: AsyncSession, project_id: UUID, old_id: object) -> None:
    """The manifest the record named before this save is kept no more (bytes go after commit)."""
    if not old_id:
        return
    old = await session.scalar(
        select(Artifact).where(Artifact.id == UUID(str(old_id)), Artifact.project_id == project_id)
    )
    if old is not None:
        old.retained = False
        old.deleted_at = utcnow()


async def _drop_unsaved(store: ArtifactStore, run_id: UUID, artifact_id: UUID) -> None:
    """The new manifest's bytes once its save failed: no blob is left without a row. Bounded
    (`_SAVE_DROP_SECONDS`): a store whose delete hangs never holds the save's failure; past the
    bound the bytes stay, logged."""
    try:
        async with asyncio.timeout(_SAVE_DROP_SECONDS):
            await store.delete(str(artifact_id))
    except TimeoutError:
        logger.warning(
            "new run manifest cleanup timed out, bytes kept: run=%s artifact=%s",
            run_id,
            artifact_id,
        )
    except Exception:
        logger.warning("new run manifest cleanup failed: run=%s artifact=%s", run_id, artifact_id)


def kept_in_doubt(exc: BaseException) -> bool:
    """True exactly for the exception (or cancel) that ended a save while its COMMIT was in
    flight: the commit may have applied, so whatever the record would name must be kept. The
    mark is on the exception object `store.save` raises, nowhere else: read it where that object
    is in hand, on the save's own task before any wrapper (as `import_filing._if_commit` does).
    A plain exception passes through a shield or a `wait_for` as the same object; but a caller
    that reaches the save through a cancelled task, a shield whose inner task is cancelled, a
    `wait_for` or `asyncio.timeout` that times out, or a TaskGroup gets a different exception
    (a fresh CancelledError or TimeoutError, an ExceptionGroup), which is never marked."""
    return getattr(exc, _IN_DOUBT, False) is True


async def _after_failed_save(
    store: ArtifactStore, run_id: UUID, artifact_id: UUID, exc: BaseException, *,
    committing: bool, old_id: object = None,
) -> None:  # fmt: skip
    """A failed or cancelled save's new manifest. Before its COMMIT was sent (the explicit flush
    included) nothing applied: the bytes are dropped, shielded. While the COMMIT was in flight,
    whatever ended it, it may have applied and the record would name them: they are kept, `exc`
    is marked (`kept_in_doubt`), and the line names both blobs, the new one and the old
    checkpoint (`old_id`, `-` for none) whose bytes stay if the commit did apply, so a person
    can reconcile by hand (no sweeper)."""
    if not committing:
        await asyncio.shield(_drop_unsaved(store, run_id, artifact_id))
        return
    setattr(exc, _IN_DOUBT, True)
    logger.warning(
        "run manifest kept in doubt: run=%s artifact=%s old=%s error=%s",
        run_id,
        artifact_id,
        old_id or "-",
        type(exc).__name__,
    )
