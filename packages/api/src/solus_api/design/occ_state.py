"""The bookkeeping of one local build: what each plan op produced, and what the build recorded for
the compiler (anchors, frames, mate moves). Internal and mutable; the public `LocalBuild` built
from it is immutable. Holds geometry only in memory and never logs it (CLAUDE.md section 7)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from solus_contracts.design import models as m

from solus_api.design.occ_select import SelectorError
from solus_api.design.types import Anchor, DesignOpFailedError, Frame, MateMove


@dataclass
class Instance:
    """An assembly instance this plan inserted: its part, and its geometry under its current
    transform (moved in place by each mate that names it as the moving side)."""

    body: str
    name: str
    shape: Any


@dataclass
class BuildState:
    plan: m.DesignPlan
    index: dict[str, int]
    #: reference Part Studio parts and existing assembly parts, by part name
    parts: dict[str, list[Any]]
    assembly: dict[str, list[Any]]
    #: body op id -> the body's current solid (absent while a new body has no pad yet)
    tips: dict[str, Any] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    #: body op id -> reference part name, for bodies that edit an existing part
    edited: dict[str, str] = field(default_factory=dict)
    #: op id -> the solid it left behind (what a selector's `of` names)
    results: dict[str, Any] = field(default_factory=dict)
    #: sketch/feature op id -> the body op id it belongs to
    owner: dict[str, str] = field(default_factory=dict)
    sketches: dict[str, m.Sketch] = field(default_factory=dict)
    sketch_metrics: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    anchors: dict[str, Anchor] = field(default_factory=dict)
    #: sketch op id and hole op id -> the frame it was drawn in
    frames: dict[str, Frame] = field(default_factory=dict)
    instances: dict[str, Instance] = field(default_factory=dict)
    moves: list[MateMove] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        plan: m.DesignPlan,
        parts: list[tuple[str, Any]],
        assembly: list[tuple[str, Any]],
    ) -> BuildState:
        return cls(
            plan=plan,
            index={op.id: i for i, op in enumerate(plan.ops)},
            parts=_by_name(parts),
            assembly=_by_name(assembly),
        )

    def path(self, op_id: str, tail: str) -> str:
        """The JSON path validation would name: `$.ops[i]` plus `tail` (`.face`, `.edges[1]`)."""
        return f"$.ops[{self.index[op_id]}]{tail}"

    def solid(self, of: str | None, body_id: str, *, op_id: str, op: str) -> Any:
        """The solid a selector's `of` names, or the tip of `body_id` when `of` is omitted."""
        found = self.results.get(of) if of is not None else self.tips.get(body_id)
        if found is None:
            raise DesignOpFailedError(op_id, op, "invalid_shape")
        return found

    def record(self, op_id: str, body_id: str, shape: Any) -> None:
        """`shape` is the new tip of `body_id`, the result of op `op_id`."""
        self.tips[body_id] = shape
        self.results[op_id] = shape
        self.owner[op_id] = body_id

    @contextmanager
    def guard(self, op_id: str, op: str, tail: str) -> Iterator[None]:
        """Turn a selector failure into the op's failure, naming the selector's path."""
        try:
            yield
        except SelectorError as error:
            raise DesignOpFailedError(op_id, op, error.reason, self.path(op_id, tail)) from None


def _by_name(parts: list[tuple[str, Any]]) -> dict[str, list[Any]]:
    grouped: dict[str, list[Any]] = {}
    for name, shape in parts:
        grouped.setdefault(name, []).append(shape)
    return grouped
