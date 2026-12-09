"""The data a compiled Onshape design plan is made of (ADR-047.3-5, docs/api/onshape-design.md
section 5).

`compile_plan` turns a validated `DesignPlan` into an ordered tuple of `Step`s. A step is one POST:
its endpoint is fixed at compile time, its JSON body is built by `Step.build` just before it is
posted, from the `Ids` the earlier steps produced (feature ids, new part ids, instance ids and the
latest microversion). Everything here is immutable; the executor replaces `Ids` rather than
mutating it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, Literal

StepKind = Literal["plane", "sketch", "extrude", "fillet", "chamfer", "instance", "move", "mate"]
Surface = Literal["partstudio", "assembly"]

#: Steps that post a feature (or instance) and count as one "feature" in the call estimate.
_FEATURE_KINDS: Final = frozenset({"sketch", "extrude", "fillet", "chamfer", "instance", "mate"})
#: The microversion read, then the final feature-state read and parts read.
_FIXED_READS: Final = 1 + 2
#: Onshape has no part-rename endpoint in the connectors yet, so a build posts no rename step
#: (a new body's first extrude is named after the body instead). Kept as a named term of the
#: doc's formula so adding the endpoint is a one-line change.
RENAME_CALLS: Final = 0


class MissingIdError(LookupError):
    """A step asked for an id no earlier step produced (a compiler or executor bug, never data)."""


def _frozen(values: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(values))


@dataclass(frozen=True, kw_only=True)
class DesignTarget:
    """The one Part Studio (and optional Assembly) a plan edits, in one document and workspace."""

    document_id: str
    workspace_id: str
    element_id: str
    assembly_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class Ids:
    """What earlier steps produced. `features` maps a step key to its Onshape feature id,
    `parts` a plan body id to its part id, `instances` a plan insert op id to its instance id."""

    microversion: str
    versions: Mapping[str, Any] = field(default_factory=lambda: _frozen({}))
    features: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    parts: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    instances: Mapping[str, str] = field(default_factory=lambda: _frozen({}))

    def feature(self, key: str) -> str:
        return _lookup(self.features, key, "feature")

    def part(self, body: str) -> str:
        return _lookup(self.parts, body, "part")

    def instance(self, op_id: str) -> str:
        return _lookup(self.instances, op_id, "instance")

    def with_feature(self, key: str, feature_id: str) -> Ids:
        return _replace(self, features={**self.features, key: feature_id})

    def with_parts(self, parts: Mapping[str, str]) -> Ids:
        return _replace(self, parts={**self.parts, **parts})

    def with_instance(self, op_id: str, instance_id: str) -> Ids:
        return _replace(self, instances={**self.instances, op_id: instance_id})

    def with_microversion(
        self, microversion: str, versions: Mapping[str, Any] | None = None
    ) -> Ids:
        merged = {**self.versions, **(versions or {})}
        return _replace(self, microversion=microversion, versions=merged)


def _lookup(table: Mapping[str, str], key: str, what: str) -> str:
    try:
        return table[key]
    except KeyError:
        raise MissingIdError(f"no {what} id has been produced for {key!r}") from None


def _replace(ids: Ids, **changes: Any) -> Ids:
    values = {
        "microversion": ids.microversion,
        "versions": ids.versions,
        "features": ids.features,
        "parts": ids.parts,
        "instances": ids.instances,
        **changes,
    }
    return Ids(
        microversion=values["microversion"],
        versions=_frozen(values["versions"]),
        features=_frozen(values["features"]),
        parts=_frozen(values["parts"]),
        instances=_frozen(values["instances"]),
    )


@dataclass(frozen=True, kw_only=True)
class Step:
    """One POST. `key` is unique in the plan; `op_id`/`op` name the plan op it came from;
    `build(ids)` returns the complete JSON body; `body_id` (instance steps) names the plan body
    whose part is inserted."""

    key: str
    op_id: str
    op: str
    kind: StepKind
    surface: Surface
    path: str
    build: Callable[[Ids], dict[str, Any]]
    body_id: str | None = None


@dataclass(frozen=True, kw_only=True)
class CompiledPlan:
    """The compiler's result. `new_bodies` maps each plan body this build creates to the name
    its first extrude carries; `existing_parts` maps an existing body's plan id to its part id."""

    steps: tuple[Step, ...]
    target: DesignTarget
    new_bodies: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    existing_parts: Mapping[str, str] = field(default_factory=lambda: _frozen({}))
    #: plan body id -> key of the step whose NEW extrude creates it (for error attribution)
    creators: Mapping[str, str] = field(default_factory=lambda: _frozen({}))

    @property
    def call_estimate(self) -> int:
        """Doc section 6: `1 (microversion) + construction planes + features + renames + 2
        (feature states, parts) + mate moves`, plus the two terms the real API forces: a move
        and a microversion refresh (Onshape answers a transform with no body, so the next
        feature's source microversion is re-read), and, with inserts, one assembly read before
        the first insert and one after each (the new instance's id is read back, not guessed).
        It is an upper bound: a response that carries the microversion skips its refresh."""
        counts: Counter[str] = Counter(step.kind for step in self.steps)
        features = sum(counts[kind] for kind in _FEATURE_KINDS)
        inserts = counts["instance"]
        instance_reads = inserts + 1 if inserts else 0
        return (
            _FIXED_READS
            + counts["plane"]
            + features
            + RENAME_CALLS
            + 2 * counts["move"]
            + instance_reads
        )
