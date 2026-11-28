"""SOLUSDEV-330 P9-08 — what `GET /bench/simulation` answers (spec 1.11, docs/api/simulation.md
section 8a): the Simulation panel's read, for the caller only.

Every model is frozen and refuses unknown keys, so the wire shape is exactly this one. A provider
is a word from `sim.available`'s rows or the sessions ledger; this module names none. A scene
file's `ref` is a root-relative path the route has already checked (the path rule lives with the
read route, which alone names the companion's tools).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import Annotated, Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from solus_api.livebench.sim_scenes import MAX_SCENE_ROWS, SCENE_NAME_MAX_CHARS, SceneNode
from solus_api.livebench.sim_tests.sim_test_types import PROVIDER_PATTERN

#: Files listed in one read; the rest are counted in `files_more`.
MAX_FILE_ROWS: Final = 500
#: One row per simulator `sim.available` answers, with room for a few more.
MAX_SIMULATOR_ROWS: Final = 8
VERSION_MAX_CHARS: Final = 64
REASON_MAX_CHARS: Final = 300
#: The same bound as the read route's path rule.
FILE_REF_MAX_CHARS: Final = 512

Provider = Annotated[str, StringConstraints(pattern=PROVIDER_PATTERN)]
Count = Annotated[int, Field(ge=0)]
CompanionState = Literal["connected", "not_connected", "timed_out"]


class _SimPanelModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SimulatorRow(_SimPanelModel):
    """One `sim.available` row that can run a scene, its `capabilities` dropped. `on_server` is
    True for a provider this deployment runs itself, False for one read off the person's machine;
    the panel words a row from it, never from the provider's name."""

    provider: Provider
    on_server: bool
    installed: bool | None
    version: Annotated[str, StringConstraints(max_length=VERSION_MAX_CHARS)] | None
    connected: bool
    runnable: bool
    owned_running: Count
    attached_running: Count
    reason: Annotated[str, StringConstraints(max_length=REASON_MAX_CHARS)] | None

    @classmethod
    def of(cls, row: Mapping[str, Any], *, on_server: bool) -> SimulatorRow:
        """A `sim.available` row, mapped, `capabilities` dropped. A version that is not short,
        non-empty text is None (it can come from the companion); a reason is Solus's, bounded."""
        version, reason, sessions = row["version"], row["reason"], row["running_sessions"]
        short = isinstance(version, str) and 0 < len(version) <= VERSION_MAX_CHARS
        return cls(
            provider=row["provider"],
            on_server=on_server,
            installed=row["installed"],
            version=version if short else None,
            connected=row["connected"],
            runnable=row["runnable_here"],
            owned_running=sessions["owned"],
            attached_running=sessions["attached"],
            reason=reason[:REASON_MAX_CHARS] if isinstance(reason, str) else None,
        )


class SceneRow(_SimPanelModel):
    """A stored scene node (a `simulation_model`) the caller may see; names are data."""

    id: UUID
    name: Annotated[str, StringConstraints(max_length=SCENE_NAME_MAX_CHARS)]
    robot_id: UUID | None
    robot_name: Annotated[str, StringConstraints(max_length=SCENE_NAME_MAX_CHARS)] | None
    parts: Count
    joints: Count
    compiled: bool

    @classmethod
    def of(cls, node: SceneNode) -> SceneRow:
        robot = node.robot_name[:SCENE_NAME_MAX_CHARS] if node.robot_name is not None else None
        values = {**asdict(node), "name": node.name[:SCENE_NAME_MAX_CHARS], "robot_name": robot}
        return cls.model_validate(values)


class SceneFileRow(_SimPanelModel):
    """A world file in the caller's sim folders, by its root-relative path; it has no `Run`."""

    provider: Provider
    ref: Annotated[str, StringConstraints(min_length=1, max_length=FILE_REF_MAX_CHARS)]


class OwnedWorld(_SimPanelModel):
    """A live world SOL owns in this project; `yours` when the caller started it."""

    provider: Provider
    yours: bool


class BenchSimulationOut(_SimPanelModel):
    runner: bool
    companion: CompanionState
    simulators: Annotated[list[SimulatorRow], Field(max_length=MAX_SIMULATOR_ROWS)]
    scenes: Annotated[list[SceneRow], Field(max_length=MAX_SCENE_ROWS)]
    scenes_more: Count
    files: Annotated[list[SceneFileRow], Field(max_length=MAX_FILE_ROWS)]
    files_more: Count
    files_dropped: Count
    roots: Count | None
    owned_world: OwnedWorld | None


class BenchSimulationEnvelope(BaseModel):
    data: BenchSimulationOut
