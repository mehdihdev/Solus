"""SOLUSDEV-330 P8-20: the server reads a part's joint zero and direction (spec 1.9 rule 5, A2).

`zero_of` and `direction_of` read the two optional calibration keys `twin_zero` and
`twin_direction` (docs/schemas/hardware-config.md "Joint zero"): a value of the wrong type reads
as absent, never an error. `derive_binding` bounds the zero by the joint's kind. The service
reads a part's calibration only for a part the viewer may read.
"""

from __future__ import annotations

import math
import re
import uuid
from pathlib import Path
from typing import Any, Final

import pytest
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartCalibration,
    PartConfig,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.twin import twin_bindings
from solus_api.livebench.twin.twin_bindings import (
    TWIN_DIRECTION_KEY,
    TWIN_ZERO_KEY,
    TWIN_ZERO_MAX_DEG,
    TWIN_ZERO_MAX_MM,
    BindingPart,
    derive_binding,
    direction_of,
    zero_of,
)
from solus_api.livebench.twin.twin_types import JointKind, TwinBinding, TwinJoint
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_twin_service import _tts_twin
from test_twin_walk import _ttw_arm, _ttw_hardware, _ttw_link, _ttw_project

_TTZ_DOC: Final = Path(__file__).resolve().parents[3] / "docs" / "schemas" / "hardware-config.md"
_TTZ_NODE: Final = uuid.UUID(int=1)
_TTZ_PARENT: Final = uuid.UUID(int=2)
_TTZ_USER: Final = ProvenanceRecord(by=FieldProvenance.USER)


def _ttz_binding(zero: float | None, kind: JointKind = "revolute", **extra: Any) -> TwinBinding:
    part = BindingPart(
        part_id=uuid.UUID(int=3),
        position_channels=("arm.position",),
        lower=None,
        upper=None,
        zero=zero,
        links=1,
        **extra,
    )
    joint = TwinJoint(
        id=uuid.UUID(int=4),
        kind=kind,
        parent_body=_TTZ_PARENT,
        child_body=_TTZ_NODE,
        axis=[0.0, 0.0, 1.0],
        origin_m=[0.0, 0.0, 0.0],
        from_mate_order=True,
    )
    return derive_binding(part, _TTZ_NODE, [joint], None, frozenset())


async def _ttz_calibrate(db: AsyncSession, part: GraphEntity, values: dict[str, float]) -> None:
    config = EntityHardwareConfig(
        entity_id=part.id,
        component=PartConfig(
            telemetry=[TelemetryChannel(name="arm.position", unit="deg")],
            calibration=PartCalibration(values=values),
        ),
        provenance={"component": _TTZ_USER},
    )
    await put_entity_config(db, part.project_id, part, config, expected_version=0, created_by=None)


# --------------------------------------------------------------------- the constants


def test_the_constants_equal_the_committed_table() -> None:
    doc = _TTZ_DOC.read_text(encoding="utf-8")
    zero_row = next(line for line in doc.splitlines() if line.startswith("| `twin_zero`"))
    degrees, millimetres = re.search(r"at most ([\d,]+) degrees, or ([\d,]+) mm", zero_row).groups()  # type: ignore[union-attr]

    assert re.search(rf"^\| `{TWIN_ZERO_KEY}` ", doc, re.MULTILINE)
    assert re.search(rf"^\| `{TWIN_DIRECTION_KEY}` ", doc, re.MULTILINE)
    assert (TWIN_ZERO_KEY, TWIN_DIRECTION_KEY) == ("twin_zero", "twin_direction")
    assert TWIN_ZERO_MAX_DEG == float(degrees.replace(",", "")) == 360.0
    assert TWIN_ZERO_MAX_MM == float(millimetres.replace(",", "")) == 10_000.0


# --------------------------------------------------------------------- zero_of


@pytest.mark.parametrize(("raw", "read"), [(12, 12.0), (12.5, 12.5), (-90, -90.0), (0, 0.0)])
def test_zero_of_reads_an_int_and_a_float(raw: float, read: float) -> None:
    value = zero_of({"twin_zero": raw})

    assert value == read and isinstance(value, float)


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"range_min": 3.0},
        {"twin_zero": True},
        {"twin_zero": "12"},
        {"twin_zero": None},
        {"twin_zero": [1]},
        {"twin_zero": math.nan},
        {"twin_zero": math.inf},
        {"twin_zero": -math.inf},
        {"twin_zero": 10**400},
    ],
)
def test_zero_of_ignores_what_is_not_a_finite_number(values: dict[str, Any] | None) -> None:
    assert zero_of(values) is None


# --------------------------------------------------------------------- direction_of


@pytest.mark.parametrize(("raw", "read"), [(1, 1), (-1, -1), (1.0, 1), (-1.0, -1)])
def test_direction_of_reads_exactly_one_or_minus_one(raw: float, read: int) -> None:
    value = direction_of({"twin_direction": raw})

    assert value == read and isinstance(value, int) and not isinstance(value, bool)


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"twin_direction": 0},
        {"twin_direction": 2},
        {"twin_direction": 0.5},
        {"twin_direction": -1.5},
        {"twin_direction": True},
        {"twin_direction": "-1"},
        {"twin_direction": math.nan},
        {"twin_direction": math.inf},
        {"twin_direction": 10**400},
    ],
)
def test_direction_of_reads_one_for_anything_else(values: dict[str, Any] | None) -> None:
    assert direction_of(values) == 1


# --------------------------------------------------------------------- rule 5


def test_no_zero_reads_zero_not_confirmed() -> None:
    binding = _ttz_binding(None)

    assert (binding.zero, binding.zero_state, binding.reason) == (0.0, "not_confirmed", None)


@pytest.mark.parametrize(
    ("zero", "kind"),
    [(90, "revolute"), (-360, "revolute"), (360, "revolute"), (0, "revolute")]
    + [(9000, "prismatic"), (-10_000, "prismatic"), (10_000, "prismatic"), (361, "prismatic")],
)
def test_a_zero_within_its_joints_bound_reads_set(zero: float, kind: JointKind) -> None:
    binding = _ttz_binding(zero, kind)

    assert (binding.zero, binding.zero_state) == (float(zero), "set")
    assert (binding.status, binding.reason) == ("bound", None)


@pytest.mark.parametrize(
    ("zero", "kind"),
    [(361, "revolute"), (-360.5, "revolute"), (math.nan, "revolute"), (math.inf, "revolute")]
    + [(10_001, "prismatic"), (-10_000.5, "prismatic"), (math.nan, "prismatic")],
)
def test_a_zero_past_its_joints_bound_reads_out_of_range_and_stays_bound(
    zero: float, kind: JointKind
) -> None:
    binding = _ttz_binding(zero, kind)

    assert (binding.zero, binding.zero_state) == (0.0, "out_of_range")
    assert (binding.status, binding.reason) == ("bound", "zero_out_of_range")


def test_a_part_without_a_direction_binds_forward_and_one_reversed_binds_back() -> None:
    assert _ttz_binding(None).direction == 1
    assert _ttz_binding(5, direction=-1).direction == -1


def test_a_not_moved_binding_keeps_its_default_direction() -> None:
    part = BindingPart(uuid.UUID(int=3), ("a.position",), None, None, 5.0, 2, direction=-1)

    binding = derive_binding(part, _TTZ_NODE, [], None, frozenset())

    assert (binding.status, binding.reason, binding.direction) == ("not_moved", "two_cad_links", 1)


def test_a_binding_part_built_from_a_calibration_reads_both_keys() -> None:
    values = {TWIN_ZERO_KEY: 12.5, TWIN_DIRECTION_KEY: -1}
    part = BindingPart.from_calibration(uuid.UUID(int=3), ("arm.position",), -90, 90, values, 1)

    binding = derive_binding(
        part,
        _TTZ_NODE,
        [_ttz_joint()],
        None,
        frozenset(),
    )

    assert (binding.zero, binding.zero_state, binding.direction) == (12.5, "set", -1)
    assert (binding.lower, binding.upper) == (-90, 90)
    assert BindingPart.from_calibration(part.part_id, (), None, None, None, 0).zero is None


def _ttz_joint() -> TwinJoint:
    return TwinJoint(
        id=uuid.UUID(int=4),
        kind="revolute",
        parent_body=_TTZ_PARENT,
        child_body=_TTZ_NODE,
        axis=[0.0, 0.0, 1.0],
        origin_m=[0.0, 0.0, 0.0],
        from_mate_order=True,
    )


def test_the_module_reads_no_other_calibration_key() -> None:
    assert {TWIN_ZERO_KEY, TWIN_DIRECTION_KEY} == {"twin_zero", "twin_direction"}
    assert twin_bindings.zero_of({"twin_direction": 1, "range_min": 5}) is None


# --------------------------------------------------------------------- through the service


async def test_a_part_whose_calibration_holds_twin_zero_reads_set(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source, "servo")
    await _ttw_link(db, part, nodes["elbow"])
    await _ttz_calibrate(db, part, {"twin_zero": 12.5, "twin_direction": -1, "range_min": 0})

    twin = await _tts_twin(db, source, [root.id], [part.id])

    (binding,) = twin.bindings
    assert (binding.zero, binding.zero_state, binding.direction) == (12.5, "set", -1)
    assert binding.status == "bound"


async def test_a_part_with_no_calibration_reads_zero_not_confirmed(db: AsyncSession) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source, "servo")
    await _ttw_link(db, part, nodes["elbow"])
    await _ttz_calibrate(db, part, {"range_min": 0})

    twin = await _tts_twin(db, source, [root.id], [part.id])

    (binding,) = twin.bindings
    assert (binding.zero, binding.zero_state, binding.direction) == (0.0, "not_confirmed", 1)


async def test_a_zero_past_the_bound_reads_out_of_range_through_the_service(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    part = await _ttw_hardware(db, source, "servo")
    await _ttw_link(db, part, nodes["elbow"])
    await _ttz_calibrate(db, part, {"twin_zero": 361, "twin_direction": 2})

    twin = await _tts_twin(db, source, [root.id], [part.id])

    (binding,) = twin.bindings
    assert (binding.zero, binding.zero_state, binding.reason) == (
        0.0,
        "out_of_range",
        "zero_out_of_range",
    )
    assert (binding.status, binding.direction) == ("bound", 1)


async def test_the_calibration_of_a_part_the_viewer_may_not_read_is_never_read(
    db: AsyncSession,
) -> None:
    source = await _ttw_project(db)
    root, nodes = await _ttw_arm(db, source)
    alice = uuid.uuid4()
    hidden = await _ttw_hardware(
        db, source, "secret servo", **visibility_attrs(in_graph=False, onboarded_by=alice)
    )
    await _ttw_link(db, hidden, nodes["elbow"])
    await _ttz_calibrate(db, hidden, {"twin_zero": 12.5})

    blind = await _tts_twin(db, source, [root.id], [hidden.id])
    seen = await _tts_twin(db, source, [root.id], [hidden.id], viewer=alice)

    assert blind.bindings == [] and "12.5" not in blind.model_dump_json()
    assert [binding.zero for binding in seen.bindings] == [12.5]
