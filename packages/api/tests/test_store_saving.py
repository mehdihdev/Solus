"""SOLUSDEV-330 P6 review round 4 (findings 1, 2, 4, 6, 8, 10): a run's save when its commit
is in doubt, and the bounded drop of the bytes a failed save stored.

The save's row helpers live in `runs/store_saving.py` (moved out of `store.py`, which imports
them back). A save flushes explicitly, THEN sends its COMMIT: a failure or a cancel before the
COMMIT drops the new manifest's bytes; one while the COMMIT is in flight (whatever its type)
keeps them, logged with ids only, since the record may name them. The drop is bounded: a store
whose delete hangs never holds the save's failure. Every wait in this file is bounded."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs import store_saving
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_save_steps import _tss_manifest, _tss_objects
from test_run_subject import _attrs, _project_of, _rs_summary, _saved

_TX3_WAIT_S = 30.0
_TX3_DROP_S = 0.05  # the drop's bound in this file (the real one is 10 s)
_TX3_SAVING_LOG = "solus_api.livebench.runs.store_saving"


class _Tx3HungDelete:
    """A store whose delete never returns (it is cancelled by the drop's bound)."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()

    async def delete(self, key: str) -> None:
        self.reached.set()
        await asyncio.Event().wait()


def test_the_save_s_row_helpers_moved_and_store_imports_them_back() -> None:
    for name in ("_retain_sensors", "_retire_checkpoint", "_drop_unsaved"):
        assert getattr(run_store, name) is getattr(store_saving, name)
        assert getattr(store_saving, name).__module__ == store_saving.__name__


async def test_a_drop_whose_delete_hangs_ends_at_its_bound_and_says_the_bytes_stay(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(store_saving, "_SAVE_DROP_SECONDS", _TX3_DROP_S)
    hung, run_id, artifact_id = _Tx3HungDelete(), uuid.uuid4(), uuid.uuid4()
    with caplog.at_level(logging.WARNING, logger=_TX3_SAVING_LOG):
        await asyncio.wait_for(
            store_saving._drop_unsaved(hung, run_id, artifact_id),  # type: ignore[arg-type]
            _TX3_WAIT_S,
        )
    assert hung.reached.is_set()
    assert f"bytes kept: run={run_id} artifact={artifact_id}" in caplog.text


async def _tx3_record(
    client: AsyncClient, app: FastAPI, db: AsyncSession, headers: dict[str, str]
) -> tuple[GraphEntity, Any, uuid.UUID]:
    project, alice = await _project_of(client, headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    info.status = "completed"
    return record, info, alice


async def _tx3_save(
    db: AsyncSession, app: FastAPI, record: GraphEntity, info: Any, user: Any
) -> None:
    await asyncio.wait_for(
        run_store.save(
            db, app.state.artifact_store, record, info, _tss_manifest(info), user, final=True
        ),
        _TX3_WAIT_S,
    )


async def test_a_commit_that_applied_then_raised_keeps_the_manifest_the_record_names(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The connection dropped after the server applied the COMMIT: an Exception, not a cancel."""
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    commit = db.commit

    async def applied_then_lost() -> None:
        await commit()
        raise ConnectionResetError("reply lost")

    monkeypatch.setattr(db, "commit", applied_then_lost)
    with pytest.raises(ConnectionResetError):
        await _tx3_save(db, app, record, info, alice)
    monkeypatch.setattr(db, "commit", commit)

    entity = await db.get(GraphEntity, info.id, populate_existing=True)
    assert entity is not None and entity.attrs["checkpoint_id"] in _tss_objects(app)
    loaded = await run_store.load(db, app.state.artifact_store, entity, alice, 3600)
    assert loaded.started_at == _tss_manifest(info).started_at


async def test_a_commit_that_raised_without_applying_keeps_the_bytes_and_logs_them(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    old, before, commit = record.attrs["checkpoint_id"], _tss_objects(app), db.commit

    async def lost_unapplied() -> None:
        await db.rollback()
        raise ConnectionResetError("lost")

    monkeypatch.setattr(db, "commit", lost_unapplied)
    with caplog.at_level(logging.WARNING, logger=_TX3_SAVING_LOG):
        with pytest.raises(ConnectionResetError):
            await _tx3_save(db, app, record, info, alice)
    monkeypatch.setattr(db, "commit", commit)

    kept = _tss_objects(app) - before
    assert len(kept) == 1 and (await _attrs(db, info.id))["checkpoint_id"] == old
    assert old in _tss_objects(app)  # the old checkpoint's bytes too: the commit may have applied
    words = f"run manifest kept in doubt: run={info.id} artifact={kept.pop()} old={old} error="
    assert words + "ConnectionResetError" in caplog.text


async def test_an_in_doubt_save_of_a_record_with_no_old_checkpoint_says_old_dash(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Round 5, findings 1 and 5: the in-doubt line names the old checkpoint, `-` for none."""
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    record.attrs = {k: v for k, v in record.attrs.items() if k != "checkpoint_id"}
    before, commit = _tss_objects(app), db.commit

    async def lost_unapplied() -> None:
        await db.rollback()
        raise ConnectionResetError("lost")

    monkeypatch.setattr(db, "commit", lost_unapplied)
    with caplog.at_level(logging.WARNING, logger=_TX3_SAVING_LOG):
        with pytest.raises(ConnectionResetError):
            await _tx3_save(db, app, record, info, alice)
    monkeypatch.setattr(db, "commit", commit)

    (kept,) = _tss_objects(app) - before
    words = f"run manifest kept in doubt: run={info.id} artifact={kept} old=- error="
    assert words + "ConnectionResetError" in caplog.text


async def _tx4_failed_save(
    db: AsyncSession, app: FastAPI, record: GraphEntity, info: Any, user: Any, how: str
) -> BaseException:
    """The save's own exception, as a caller reaching it through `how` receives it."""
    save = run_store.save(
        db, app.state.artifact_store, record, info, _tss_manifest(info), user, final=True
    )
    try:
        if how == "shield":
            async with asyncio.timeout(_TX3_WAIT_S):
                await asyncio.shield(asyncio.ensure_future(save))
        else:
            await asyncio.wait_for(save, _TX3_WAIT_S)
    except Exception as exc:
        return exc
    raise AssertionError("the save did not fail")


@pytest.mark.parametrize("how", ["shield", "wait_for"])
async def test_a_plain_failure_of_the_commit_keeps_its_mark_through_shield_and_wait_for(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:  # fmt: skip
    """Round 5, finding 4: the save marks the exception it re-raises when its COMMIT was in
    flight. A plain exception passes through a shield and `wait_for` as the same object, so the
    caller sees the mark (round 6, finding 3: a cancel or a timeout does not; below)."""
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    commit = db.commit

    async def applied_then_lost() -> None:
        await commit()
        raise ConnectionResetError("reply lost")

    monkeypatch.setattr(db, "commit", applied_then_lost)
    exc = await _tx4_failed_save(db, app, record, info, alice, how)
    monkeypatch.setattr(db, "commit", commit)
    assert isinstance(exc, ConnectionResetError) and store_saving.kept_in_doubt(exc)


async def _tx6_through(how: str, own: Any, reached: asyncio.Event) -> BaseException:
    """What a caller reaching the save (run by `own`, on its own task) through `how` gets:
    `wait_for` timing out while the COMMIT is in flight, a shield whose inner task is cancelled
    there, or a TaskGroup. The save's own task is ended and awaited before this returns."""
    inner = asyncio.ensure_future(own())
    try:
        async with asyncio.timeout(_TX3_WAIT_S):
            await reached.wait()
            if how == "wait_for_timeout":
                await asyncio.wait_for(inner, 0)  # times out at once: the COMMIT is held
            elif how == "shield_inner_cancelled":
                outer = asyncio.shield(inner)
                inner.cancel()
                await outer
            else:
                async with asyncio.TaskGroup() as group:
                    group.create_task(asyncio.wait_for(inner, _TX3_WAIT_S))
    except BaseException as exc:  # noqa: BLE001 — the wrapper's exception is the result
        return exc
    finally:
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(inner, _TX3_WAIT_S)
    raise AssertionError("the caller saw no failure")


@pytest.mark.parametrize("how", ["wait_for_timeout", "shield_inner_cancelled", "task_group"])
async def test_the_mark_is_on_the_save_s_own_exception_never_on_a_wrapper_s(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:  # fmt: skip
    """Round 6, finding 3: through a `wait_for` that times out, a shield whose inner task is
    cancelled, or a TaskGroup, the caller gets a DIFFERENT exception, which is not marked; the
    mark is read where the save's own exception is in hand (as `_if_commit` does)."""
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    commit, reached, seen = db.commit, asyncio.Event(), []

    async def applied_then(*_: Any) -> None:
        await commit()
        reached.set()
        if how == "task_group":
            raise ConnectionResetError("reply lost")
        await asyncio.Event().wait()  # held inside the COMMIT until the wrapper cancels it

    async def own() -> None:
        try:
            await run_store.save(
                db, app.state.artifact_store, record, info, _tss_manifest(info), alice, final=True
            )
        except BaseException as exc:
            seen.append(store_saving.kept_in_doubt(exc))
            raise

    monkeypatch.setattr(db, "commit", applied_then)
    outer = await _tx6_through(how, own, reached)
    monkeypatch.setattr(db, "commit", commit)
    assert seen == [True]  # read on the save's own task: marked
    assert not store_saving.kept_in_doubt(outer)  # the wrapper's own exception: never marked
    expected = {"wait_for_timeout": TimeoutError, "shield_inner_cancelled": asyncio.CancelledError}
    assert isinstance(outer, expected.get(how, BaseExceptionGroup))


async def test_kept_in_doubt_is_false_for_a_failure_before_the_commit_and_for_any_other(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    flush, retired = db.flush, _tx3_after_retire(monkeypatch)

    async def failing(*args: Any, **kwargs: Any) -> None:
        if retired.is_set():
            raise ConnectionResetError("flush")
        await flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", failing)
    exc = await _tx4_failed_save(db, app, record, info, alice, "wait_for")
    await db.rollback()
    assert isinstance(exc, ConnectionResetError) and not store_saving.kept_in_doubt(exc)
    assert not store_saving.kept_in_doubt(ConnectionResetError("never saved"))
    assert not store_saving.kept_in_doubt(asyncio.CancelledError())


def _tx3_after_retire(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Set once the save retired the old checkpoint (its last step before the flush)."""
    retired, retire = asyncio.Event(), run_store._retire_checkpoint

    async def seen(*args: Any) -> None:
        await retire(*args)
        retired.set()

    monkeypatch.setattr(run_store, "_retire_checkpoint", seen)
    return retired


async def test_a_failure_of_the_explicit_flush_drops_the_bytes(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    old, before, flush = record.attrs["checkpoint_id"], _tss_objects(app), db.flush
    retired = _tx3_after_retire(monkeypatch)

    async def failing(*args: Any, **kwargs: Any) -> None:
        if retired.is_set():
            raise ConnectionResetError("flush")
        await flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", failing)
    with pytest.raises(ConnectionResetError):
        await _tx3_save(db, app, record, info, alice)
    await db.rollback()

    assert _tss_objects(app) == before
    assert (await _attrs(db, info.id))["checkpoint_id"] == old


async def test_a_failed_save_whose_drop_hangs_raises_its_own_error_within_the_bound(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    record, info, alice = await _tx3_record(client, app, db, alice_headers)
    monkeypatch.setattr(store_saving, "_SAVE_DROP_SECONDS", _TX3_DROP_S)
    hung, flush = _Tx3HungDelete(), db.flush
    monkeypatch.setattr(app.state.artifact_store, "delete", hung.delete)
    retired = _tx3_after_retire(monkeypatch)

    async def failing(*args: Any, **kwargs: Any) -> None:
        if retired.is_set():
            raise ConnectionResetError("flush")
        await flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", failing)
    with pytest.raises(ConnectionResetError):
        await _tx3_save(db, app, record, info, alice)
    await db.rollback()
    assert hung.reached.is_set()
