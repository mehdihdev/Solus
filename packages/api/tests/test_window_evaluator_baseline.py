"""SOLUSDEV-330 P6 review finding 17: the evaluator asks for a root's baseline run only when it can
use one (an artifact store and a session owner). A recorded view (the offline judge: no owner,
every part its own root) asks nothing; a live view with an owner asks once, as before."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.session_view_types import SessionView
from solus_api.storage import LocalArtifactStore
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_solus_layer import _project
from test_window_evaluator import _evaluator, _lone_part, _maker


@pytest.mark.parametrize(
    ("owned", "stored", "asked"),
    [(False, True, 0), (True, False, 0), (True, True, 1)],
    ids=["recorded-view-no-owner", "no-artifact-store", "live-view-with-owner"],
)
async def test_the_baseline_is_asked_only_when_it_can_be_used(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    owned: bool, stored: bool, asked: int,
) -> None:  # fmt: skip
    maker = _maker(engine)
    project = await _project(maker)
    part = await _lone_part(maker, project)
    calls: list[uuid.UUID] = []

    async def baseline_for(db: AsyncSession, project_id: uuid.UUID, root: uuid.UUID) -> Any:
        calls.append(root)
        return None

    monkeypatch.setattr(run_store, "baseline_for", baseline_for)
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts")) if stored else None
    evaluator = _evaluator(maker, InMemoryTelemetryBuffer(), artifacts=artifacts)
    owner = uuid.uuid4() if owned else None
    view = SessionView(project, uuid.uuid4(), part, owner, {}, roots={part: part})
    async with maker() as db:
        held = await evaluator._baseline_run(db, view, part)
    assert held == (None, None, None)
    assert calls == [part] * asked
