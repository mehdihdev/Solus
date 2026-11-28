"""SOLUSDEV-330 P10-12: `TelemetryPlumbing.resolve` takes `ingest`'s `source` (P10 spec 1.10).

A robot link's devices resolve with the alias source `ros2`, in the session's admission check
(`resolve`) as in its ingest. With no source, `resolve` answers exactly as before: by
`external_ref` (and a part's `ref_aliases`) alone.
"""

from __future__ import annotations

import uuid

from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.resolver import DbEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from test_resolver import _part, _project, _seed

_TRS_TOPIC = "/joint_states/elbow"


class _TrsResolver:
    """Every lookup it is asked, with the source it was given."""

    def __init__(self, answer: uuid.UUID | None) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str | None]] = []

    async def resolve(
        self, project_id: uuid.UUID, device_id: str, *, source: str | None = None
    ) -> uuid.UUID | None:
        self.calls.append((device_id, source))
        return self.answer


async def test_resolve_without_a_source_asks_with_none_as_before() -> None:
    part = uuid.uuid4()
    resolver = _TrsResolver(part)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)

    assert await plumbing.resolve(uuid.uuid4(), "usb:ARM-0001/2") == part
    assert resolver.calls == [("usb:ARM-0001/2", None)]


async def test_resolve_passes_its_source_to_the_resolver() -> None:
    resolver = _TrsResolver(None)
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), resolver)

    assert await plumbing.resolve(uuid.uuid4(), _TRS_TOPIC, source="ros2") is None
    assert resolver.calls == [(_TRS_TOPIC, "ros2")]


async def test_a_part_resolves_by_its_ros2_alias_only_under_that_source(
    engine: AsyncEngine,
) -> None:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker, "p10-12")
    alias = {"provider": "ros2", "device_id": _TRS_TOPIC}
    by_alias, by_ref = await _seed(
        maker,
        project,
        _part(project, "elbow", aliases=[alias]),
        _part(project, "wrist", external_ref="usb:ARM-0001/3"),
    )
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DbEntityResolver(maker))

    assert await plumbing.resolve(project, _TRS_TOPIC, source="ros2") == by_alias
    assert await plumbing.resolve(project, _TRS_TOPIC) is None
    assert await plumbing.resolve(project, _TRS_TOPIC, source="mujoco") is None
    assert await plumbing.resolve(project, "usb:ARM-0001/3") == by_ref
    assert await plumbing.resolve(project, "usb:ARM-0001/3", source="ros2") == by_ref


async def test_another_projects_alias_never_resolves(engine: AsyncEngine) -> None:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project, other = await _project(maker, "p10-12-a"), await _project(maker, "p10-12-b")
    alias = {"provider": "ros2", "device_id": _TRS_TOPIC}
    await _seed(maker, other, _part(other, "their elbow", aliases=[alias]))
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DbEntityResolver(maker))

    assert await plumbing.resolve(project, _TRS_TOPIC, source="ros2") is None
