"""SOLUSDEV-330 P5-07 — a camera's limit keys (decision 25) as envelopes, through the database:
the builder's key-to-slot table, the window evaluator (which builds the measures a part declares
or streams, keyed by the part's config version), `part_envelopes`' default (the six quantities
SOL's context and `get_envelope` read, unchanged) and the part views (each bound drawn once).

The seed is the fake arm; a part's config is rewritten as a person's edit would be
(`put_entity_config` at the version it is at).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any, Final

from fixtures.fake_arm import LIMITS, seed_fake_arm
from solus_api.graph.packet import TelemetryPacket
from solus_api.hardware.config import (
    EntityHardwareConfig,
    FieldProvenance,
    PartConfig,
    PartLimits,
    ProvenanceRecord,
    TelemetryChannel,
)
from solus_api.hardware.store import put_entity_config
from solus_api.livebench.bench_part_view_types import PartViewBound
from solus_api.livebench.findings.envelopes import (
    QUANTITIES,
    Bound,
    Envelope,
    build_envelope,
    part_envelopes,
)
from solus_api.livebench.findings.measure_limits import MEASURES
from solus_api.livebench.runs.models import PartEvidence, RunManifest
from solus_api.livebench.runs.recording_types import OverviewRow
from solus_api.livebench.runs.run_signal_reader import part_overview_keys
from solus_api.models import GraphEntity
from solus_api.orchestration.config import EnvelopesConfig
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_bench_part_views import _bpv_patch, _bpv_read, _bpv_row, _bpv_seed
from test_solus_layer import _project
from test_window_evaluator import (
    T0,
    _CountingBuffer,
    _evaluator,
    _event_time,
    _feed,
    _Seen,
    _session_view,
)

_TME_CONFIG: Final = EnvelopesConfig()
_TME_USER: Final = ProvenanceRecord(by=FieldProvenance.USER)
_TME_CAMERA: Final = (("cam.brightness", "%"), ("cam.frame_rate", "hz"))
_TME_DEVICE: Final = "usb:TME-CAMERA-0001"


def _tme_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _tme_configure(
    db: AsyncSession,
    project: uuid.UUID,
    part_id: uuid.UUID,
    limits: Mapping[str, float],
    channels: Sequence[tuple[str, str | None]],
    *,
    version: int,
) -> None:
    """The part's config replaced by `limits` and `channels`, from the `version` it is at."""
    part = await db.get(GraphEntity, part_id)
    assert part is not None
    component = PartConfig(
        telemetry=[TelemetryChannel(name=name, unit=unit) for name, unit in channels],
        limits=PartLimits(values=dict(limits)),
    )
    config = EntityHardwareConfig(
        entity_id=part_id, component=component, provenance={"component": _TME_USER}
    )
    await put_entity_config(db, project, part, config, expected_version=version, created_by=None)


def _tme_by_quantity(envelopes: Sequence[Envelope]) -> dict[str, Envelope]:
    return {envelope.quantity: envelope for envelope in envelopes}


# ---------------------------------------------------------------------------- the builder


async def test_the_limit_keys_build_measure_envelopes_and_the_default_builds_six(
    engine: AsyncEngine,
) -> None:
    maker = _tme_maker(engine)
    project = await _project(maker)
    async with maker() as db:
        arm = await seed_fake_arm(db, project, user_id=None)
        part = arm.parts[0]
        stated = {**LIMITS, "brightness_min_pct": 20, "frame_rate_min_hz": 10}
        await _tme_configure(db, project, part, stated, _TME_CAMERA, version=1)
        await db.commit()
        wide = await part_envelopes(
            db, project, [part], envelopes=_TME_CONFIG, quantities=(*QUANTITIES, *MEASURES)
        )
        default = await part_envelopes(db, project, [part], envelopes=_TME_CONFIG)

    built = _tme_by_quantity(wide[part])
    brightness, frame_rate = built["brightness"], built["frame_rate"]
    assert (brightness.limit, brightness.unit) == (Bound(lo=20.0), "%")
    assert brightness.bounds_source == {"limit": "config"}  # a lone lower limit: no warn
    assert (frame_rate.limit, frame_rate.unit) == (Bound(lo=10.0), "Hz")  # `hz` spelled `Hz`
    assert "closest_range" not in built  # no key stated
    assert {envelope.quantity for envelope in default[part]} <= set(QUANTITIES)
    assert [e.quantity for e in default[part]] == [q for q in QUANTITIES if q in built]


async def test_a_baseline_with_segments_teaches_a_measure_no_nominal(db: AsyncSession) -> None:
    """6.B24: P4 reads a full-rate baseline's bands only for the six quantities' channels, so a
    brightness envelope keeps its config limit and learns no nominal; an overview-only baseline
    (no bands) learns from its sample as before."""
    part = uuid.uuid4()
    values = [40.0 + index % 5 for index in range(25)]
    manifest = RunManifest(
        robot_id=uuid.uuid4(),
        started_at=T0,
        parts=[PartEvidence(entity_id=part, name="bench cam", device_id=_TME_DEVICE)],
        packets=[
            TelemetryPacket(
                device_id=_TME_DEVICE,
                timestamp=T0 + timedelta(seconds=index / 5),
                values={"cam.brightness": value},
                units={"cam.brightness": "%"},
            )
            for index, value in enumerate(values)
        ],
        overview=[
            OverviewRow(
                device_id=_TME_DEVICE,
                signal="cam.brightness",
                unit="%",
                count=len(values),
                first_at=T0,
                last_at=T0 + timedelta(seconds=5),
                min=min(values),
                max=max(values),
                lo=[min(values)],
                hi=[max(values)],
            )
        ],
    )
    config = PartConfig(
        telemetry=[TelemetryChannel(name="cam.brightness", unit="%")],
        limits=PartLimits(values={"brightness_min_pct": 20}),
    )
    inputs: dict[str, Any] = {
        "config": config,
        "definition": None,
        "scene_joint": None,
        "expected": None,
        "baseline_run": manifest,
        "envelopes": _TME_CONFIG,
    }
    keys = part_overview_keys(manifest)

    recorded = await build_envelope(db, uuid.uuid4(), part, "brightness", **inputs, bands={})
    sampled = await build_envelope(db, uuid.uuid4(), part, "brightness", **inputs)

    assert keys == []  # the brightness row is no envelope quantity's: no band is read for it
    assert recorded is not None and sampled is not None
    assert (recorded.limit, recorded.nominal) == (Bound(lo=20.0), None)
    assert recorded.bounds_source == {"limit": "config"}
    assert sampled.nominal is not None and sampled.bounds_source["nominal"] == "learned"


# ---------------------------------------------------------------------------- the evaluator


async def test_the_evaluator_builds_a_streamed_measure_and_sees_a_limit_set_mid_session(
    engine: AsyncEngine,
) -> None:
    """A part that declares no measure channel but streams a bare `brightness` gets a brightness
    envelope (the streamed names `_load` passes); a limit changed while the session runs reaches
    the next tick (the config version is in the cache key). An actuator gains nothing."""
    maker = _tme_maker(engine)
    project = await _project(maker)
    async with maker() as db:
        arm = await seed_fake_arm(db, project, user_id=None)
        servo1, servo2 = arm.parts[0], arm.parts[1]
        declared = [(f"servo1.{q}", u) for q, u in (("position", "deg"), ("current", "A"))]
        await _tme_configure(
            db, project, servo1, {**LIMITS, "brightness_min_pct": 20}, declared, version=1
        )
        await db.commit()
    buffer, seen = _CountingBuffer(), _Seen()
    await _feed(buffer, project, servo1, "brightness", "%", [50.0] * 20, start=0.0)
    await _feed(buffer, project, servo2, "servo2.current", "A", [0.5] * 20, start=0.0)
    streams = {servo1: {"brightness": _event_time(0)}, servo2: {"servo2.current": _event_time(0)}}
    view = _session_view(project, arm, streams)
    evaluator = _evaluator(maker, buffer, rules=(seen,))

    await evaluator.tick(view)
    first = {w.part_id: w.envelopes for w in seen.windows}
    async with maker() as db:
        await _tme_configure(
            db, project, servo1, {**LIMITS, "brightness_min_pct": 30}, declared, version=2
        )
        await db.commit()
    await _feed(buffer, project, servo1, "brightness", "%", [50.0] * 20, start=1.0)
    await evaluator.tick(view)
    latest = {w.part_id: w.envelopes for w in seen.windows}

    brightness = first[servo1]["brightness"]
    assert (brightness.limit, brightness.unit) == (Bound(lo=20.0), "%")
    assert latest[servo1]["brightness"].limit == Bound(lo=30.0)
    assert "frame_rate" not in latest[servo1]  # neither declared nor streamed
    assert set(latest[servo2]) <= set(QUANTITIES)


# ---------------------------------------------------------------------------- the part views


async def test_the_part_views_draw_the_brightness_limit_and_its_band_once(
    db: AsyncSession,
) -> None:
    bench = await _bpv_seed(db)
    part = bench.arm.parts[0]
    stated = {**LIMITS, "brightness_min_pct": 20}
    await _tme_configure(db, bench.project, part, stated, (("cam.brightness", "%"),), version=1)
    band = {"n": 40, "run_id": str(uuid.uuid4()), "measured_at": "2026-11-04T09:00:00+00:00"}
    measured = {"cam.brightness": {**band, "lo": 30.0, "hi": 70.0, "unit": "%"}}
    await _bpv_patch(db, part, measured=measured)

    row = _bpv_row(await _bpv_read(db, bench.project), part)

    told = [b for b in (*row.limits, *row.bands) if "brightness" in (b.quantity or b.channel or "")]
    assert told == [
        PartViewBound(slot="limit", quantity="brightness", lo=20.0, unit="%", source="config"),
        PartViewBound(
            slot="nominal", quantity="brightness", lo=30.0, hi=70.0, unit="%", source="measured"
        ),
    ]
