"""SOLUSDEV-330 P2-02: the part-view shape the desktop decodes, pinned as one JSON file
(`tests/fixtures/bench_wire/part_views.json`; docs/api/bench-sessions.md section 13).

The value is a `PartViewsOut` built here by hand from fixed ids: an arm of three parts in two
sub-assemblies, carried by a live session, with limits, bands and one measured per-channel band;
one lone part kept out of the graph and last seen; one plain connection (a robot holding no
part) streaming. It must equal the file. The desktop's decoder test reads the same file, so a
change of the wire shape shows on both sides. The frozen session-link and bench-block shapes
are asserted here too (sections 1.2 and 1.4 of the P2 spec).

To rewrite the file after a deliberate change, run this module as a script (pytest strips the
ambient `SOLUS_*` environment before a test can read it), from `packages/api`:

    SOLUS_WRITE_FIXTURES=1 uv run --no-sync python tests/test_bench_part_view_wire.py
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from solus_api.agent.bench_context_types import (
    BENCH_BLOCK_CAP,
    BENCH_BLOCK_KIND,
    BENCH_BLOCK_WHAT,
    MAX_CONTEXT_FINDINGS,
    MAX_CONTEXT_PARTS,
    MAX_CONTEXT_SESSIONS,
    BenchContextFinding,
    BenchContextPart,
    BenchContextSession,
    BenchScreenContext,
)
from solus_api.hardware.config import ChannelRange
from solus_api.livebench.bench_part_view_types import (
    MAX_DEVICE_KEYS,
    MAX_VIEW_BOUNDS,
    MAX_VIEW_CHANNELS,
    MAX_VIEW_PARTS,
    MAX_VIEW_ROOTS,
    PartViewBound,
    PartViewChannel,
    PartViewGroup,
    PartViewRow,
    PartViewsOut,
    PartViewStatus,
)
from solus_api.livebench.session_link_types import (
    MAX_LINK_DEVICE_IDS,
    MAX_LINK_SOURCES,
    MAX_SESSION_LINKS,
    SessionLinkOut,
)

_BPW_FILE = Path(__file__).parent / "fixtures" / "bench_wire" / "part_views.json"
_BPW_WRITE = "SOLUS_WRITE_FIXTURES"
_BPW_SEEN = datetime(2026, 11, 4, 9, 0, tzinfo=UTC)


def _bpw_id(number: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{number:012x}")


_BPW_ARM, _BPW_SHOULDER, _BPW_ELBOW, _BPW_WRIST = (_bpw_id(n) for n in (16, 17, 18, 19))
_BPW_LONE, _BPW_RIG, _BPW_SESSION, _BPW_RIG_SESSION = (_bpw_id(n) for n in (20, 21, 48, 49))
_BPW_UPPER = PartViewGroup(id=_bpw_id(32), name="Upper arm")
_BPW_FORE = PartViewGroup(id=_bpw_id(33), name="Forearm")
_BPW_LIMITS = (
    PartViewBound(
        slot="limit", quantity="position", lo=-90.0, hi=90.0, unit="deg", source="config"
    ),
    PartViewBound(slot="warn", quantity="current", hi=1.5, unit="A", source="definition"),
)


def _bpw_channels(name: str) -> list[PartViewChannel]:
    """Three declared channels, two of them live, and one seen live but not declared."""
    angle = ChannelRange(min=-90.0, max=90.0)
    return [
        PartViewChannel(
            name=f"{name}.position",
            unit="deg",
            display="angle",
            range=angle,
            role="primary",
            live=True,
        ),
        PartViewChannel(name=f"{name}.current", unit="A", role="diagnostic", live=True),
        PartViewChannel(name=f"{name}.temperature", unit="degC"),
        PartViewChannel(name=f"{name}.load_ratio", declared=False, live=True),
    ]


def _bpw_bands(name: str, *, measured: bool) -> list[PartViewBound]:
    """A nominal band and a rate per quantity; with `measured`, a per-channel measured band
    of a channel outside the six quantities, and its rate."""
    stated = (
        PartViewBound(
            slot="nominal", quantity="temperature", lo=20.0, hi=45.0, unit="degC", source="learned"
        ),
        PartViewBound(slot="rate", quantity="position", hz=50.0, source="config"),
    )
    per_channel = (
        PartViewBound(
            slot="nominal", channel=f"{name}.load_ratio", lo=0.1, hi=0.6, source="measured"
        ),
        PartViewBound(slot="rate", channel=f"{name}.load_ratio", hz=50.0, source="measured"),
    )
    return [*stated, *(per_channel if measured else ())]


def _bpw_arm_part(
    part: uuid.UUID, name: str, group: PartViewGroup, cad: int, *, measured: bool = False
) -> PartViewRow:
    return PartViewRow(
        entity_id=part,
        name=name,
        model="servo A",
        root_id=_BPW_ARM,
        robot_id=_BPW_ARM,
        robot_name="arm",
        robot_in_graph=True,
        device_keys=[f"arm/{name}"],
        channels=_bpw_channels(name),
        limits=list(_BPW_LIMITS),
        bands=_bpw_bands(name, measured=measured),
        status=PartViewStatus(kind="connected", session_id=_BPW_SESSION),
        subassembly=group,
        cad_node_id=_bpw_id(cad),
    )


def _bpw_lone_part() -> PartViewRow:
    """A part no robot holds, kept out of the graph, last seen by its owner's machine."""
    return PartViewRow(
        entity_id=_BPW_LONE,
        name="bench sensor",
        root_id=_BPW_LONE,
        in_graph=False,
        device_keys=["usb:LONE-SENSOR-0001", "bench/sensor"],
        channels=[PartViewChannel(name="sensor.temperature", unit="degC")],
        status=PartViewStatus(kind="last_seen", at=_BPW_SEEN),
    )


def _bpw_plain_row() -> PartViewRow:
    """A Physical Robot that holds no part: a plain connection, streaming."""
    return PartViewRow(
        entity_id=_BPW_RIG,
        name="test rig",
        root_id=_BPW_RIG,
        plain=True,
        status=PartViewStatus(kind="streaming", session_id=_BPW_RIG_SESSION),
    )


def _bpw_views() -> PartViewsOut:
    return PartViewsOut(
        parts=[
            _bpw_arm_part(_BPW_SHOULDER, "shoulder", _BPW_UPPER, 40, measured=True),
            _bpw_arm_part(_BPW_ELBOW, "elbow", _BPW_UPPER, 41),
            _bpw_arm_part(_BPW_WRIST, "wrist", _BPW_FORE, 42),
            _bpw_lone_part(),
            _bpw_plain_row(),
        ]
    )


def _bpw_value() -> dict[str, Any]:
    """The fixture's value: the views dumped as the route answers them in `data`."""
    normal: dict[str, Any] = json.loads(
        json.dumps(_bpw_views().model_dump(mode="json"), allow_nan=False)
    )
    return normal


def _bpw_write() -> Path:
    _BPW_FILE.parent.mkdir(parents=True, exist_ok=True)
    _BPW_FILE.write_text(json.dumps(_bpw_value(), indent=2) + "\n", encoding="utf-8")
    return _BPW_FILE


def _bpw_file() -> dict[str, Any]:
    value: dict[str, Any] = json.loads(_BPW_FILE.read_text(encoding="utf-8"))
    return value


def _bpw_first_row(**changes: Any) -> dict[str, Any]:
    """The fixture with its first row changed."""
    value = _bpw_file()
    return {**value, "parts": [{**value["parts"][0], **changes}, *value["parts"][1:]]}


def _bpw_bound(**fields: Any) -> PartViewBound:
    return PartViewBound.model_validate({"slot": "nominal", "source": "config", **fields})


def _bpw_row(**fields: Any) -> PartViewRow:
    return PartViewRow.model_validate(
        {
            "entity_id": str(_BPW_LONE),
            "name": "bench sensor",
            "root_id": str(_BPW_LONE),
            "status": {"kind": "not_connected"},
            **fields,
        }
    )


def _bpw_link(**fields: Any) -> SessionLinkOut:
    return SessionLinkOut.model_validate(
        {"source": "arm", "status": "connected", "packets": 0, **fields}
    )


def test_the_fixture_equals_the_value_built_here() -> None:
    assert _bpw_file() == _bpw_value(), (
        "part_views.json is stale. Rewrite it: SOLUS_WRITE_FIXTURES=1 uv run --no-sync python "
        "tests/test_bench_part_view_wire.py"
    )


def test_the_fixture_loads_back_through_the_strict_models() -> None:
    value = _bpw_file()

    assert PartViewsOut.model_validate(value).model_dump(mode="json") == value


def test_every_row_states_every_field_in_declaration_order() -> None:
    value = _bpw_file()

    assert list(value) == ["parts", "complete"]
    for row in value["parts"]:
        assert list(row) == list(PartViewRow.model_fields)
        assert list(row["status"]) == list(PartViewStatus.model_fields)
        for channel in row["channels"]:
            assert list(channel) == list(PartViewChannel.model_fields)
            assert channel["display"] in {"plot", "angle"}
        for bound in [*row["limits"], *row["bands"]]:
            assert list(bound) == list(PartViewBound.model_fields)


def test_the_fixture_holds_an_arm_in_two_groups_a_lone_part_and_a_plain_row() -> None:
    value = _bpw_file()
    rows = value["parts"]
    arm = rows[:3]

    assert value["complete"] is True
    assert [row["name"] for row in rows] == [
        "shoulder",
        "elbow",
        "wrist",
        "bench sensor",
        "test rig",
    ]
    assert {row["root_id"] for row in arm} == {row["robot_id"] for row in arm} == {str(_BPW_ARM)}
    assert [row["subassembly"]["name"] for row in arm] == ["Upper arm", "Upper arm", "Forearm"]
    assert {row["status"]["session_id"] for row in arm} == {str(_BPW_SESSION)}
    assert {row["status"]["kind"] for row in arm} == {"connected"}
    assert all(row["cad_node_id"] for row in arm)


def test_limits_hold_warn_and_limit_and_bands_hold_nominal_and_rate() -> None:
    shoulder = _bpw_file()["parts"][0]

    assert {bound["slot"] for bound in shoulder["limits"]} == {"limit", "warn"}
    assert {bound["slot"] for bound in shoulder["bands"]} == {"nominal", "rate"}
    measured = [bound for bound in shoulder["bands"] if bound["channel"] is not None]
    assert [(b["slot"], b["quantity"], b["source"]) for b in measured] == [
        ("nominal", None, "measured"),
        ("rate", None, "measured"),
    ]
    assert measured[1]["hz"] == 50.0 and measured[0]["hz"] is None
    assert [ch["declared"] for ch in shoulder["channels"]] == [True, True, True, False]


def test_the_lone_part_is_out_of_the_graph_and_last_seen() -> None:
    lone = _bpw_file()["parts"][3]

    assert (lone["entity_id"], lone["root_id"]) == (str(_BPW_LONE), str(_BPW_LONE))
    assert (lone["robot_id"], lone["robot_name"], lone["robot_in_graph"]) == (None, None, None)
    assert (lone["in_graph"], lone["plain"]) == (False, False)
    assert lone["status"] == {"kind": "last_seen", "at": "2026-11-04T09:00:00Z", "session_id": None}


def test_the_plain_row_is_its_own_root_with_no_robot_and_streams() -> None:
    plain = _bpw_file()["parts"][4]

    assert plain["plain"] is True
    assert plain["entity_id"] == plain["root_id"] == str(_BPW_RIG)
    assert plain["robot_id"] is None
    assert plain["status"]["kind"] == "streaming"
    assert (plain["channels"], plain["limits"], plain["bands"]) == ([], [], [])


def test_the_caps_are_the_frozen_numbers() -> None:
    assert (MAX_VIEW_ROOTS, MAX_VIEW_PARTS, MAX_VIEW_CHANNELS) == (16, 256, 64)
    assert (MAX_VIEW_BOUNDS, MAX_DEVICE_KEYS) == (64, 8)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(lambda: {**_bpw_file(), "extra": 1}, id="unknown-top-key"),
        pytest.param(lambda: _bpw_first_row(colour="red"), id="unknown-row-key"),
        pytest.param(
            lambda: {**_bpw_file(), "parts": _bpw_file()["parts"][:1] * 257}, id="part-257"
        ),
        pytest.param(
            lambda: _bpw_first_row(channels=_bpw_file()["parts"][0]["channels"][:1] * 65),
            id="channel-65",
        ),
        pytest.param(
            lambda: _bpw_first_row(limits=_bpw_file()["parts"][0]["limits"][:1] * 65),
            id="limit-65",
        ),
        pytest.param(
            lambda: _bpw_first_row(bands=_bpw_file()["parts"][0]["bands"][:1] * 65),
            id="band-65",
        ),
        pytest.param(
            lambda: _bpw_first_row(limits=[{"slot": "limit", "hi": float("inf"), "source": "x"}]),
            id="infinite-bound",
        ),
        pytest.param(
            lambda: _bpw_first_row(bands=[{"slot": "rate", "hz": float("nan"), "source": "x"}]),
            id="nan-rate",
        ),
        pytest.param(lambda: _bpw_first_row(status={"kind": "not_seen"}), id="status-kind"),
        pytest.param(
            lambda: _bpw_first_row(channels=[{"name": "a", "display": "hologram"}]),
            id="display",
        ),
        pytest.param(lambda: _bpw_first_row(device_keys=["k"] * 9), id="device-key-9"),
        pytest.param(lambda: _bpw_first_row(name=""), id="empty-name"),
    ],
)
def test_the_strict_models_refuse_a_broken_payload(broken: Any) -> None:
    with pytest.raises(ValidationError):
        PartViewsOut.model_validate(broken())


def test_a_bound_refuses_lo_above_hi() -> None:
    with pytest.raises(ValidationError, match="lo"):
        _bpw_bound(lo=2.0, hi=1.0)


@pytest.mark.parametrize("fields", [{"lo": 1.0, "hi": 1.0}, {"lo": 1.0}, {"hi": -1.0}, {}], ids=str)
def test_a_bound_takes_equal_or_one_sided_ends(fields: dict[str, float]) -> None:
    bound = _bpw_bound(**fields)

    assert (bound.lo, bound.hi) == (fields.get("lo"), fields.get("hi"))


def test_a_row_takes_a_device_key_of_256_characters() -> None:
    assert _bpw_row(device_keys=["k" * 256]).device_keys == ["k" * 256]


@pytest.mark.parametrize("key", ["k" * 257, ""], ids=["257-chars", "empty"])
def test_a_row_refuses_a_device_key_outside_1_to_256_characters(key: str) -> None:
    with pytest.raises(ValidationError, match="device_keys"):
        _bpw_row(device_keys=["arm/shoulder", key])


def test_a_plain_row_refuses_a_robot_id() -> None:
    with pytest.raises(ValidationError, match="plain"):
        _bpw_row(plain=True, robot_id=str(_BPW_ARM))


def test_a_plain_row_without_a_robot_is_accepted() -> None:
    row = _bpw_row(plain=True, status={"kind": "streaming"})

    assert (row.plain, row.robot_id) == (True, None)


def test_the_models_are_frozen() -> None:
    row = _bpw_views().parts[0]

    with pytest.raises(ValidationError):
        row.name = "renamed"


def test_a_session_link_states_every_field_and_its_p2_defaults() -> None:
    link = _bpw_link().model_dump(mode="json")

    assert list(link) == [
        "source",
        "device_ref",
        "brain_id",
        "label",
        "carrier",
        "status",
        "error",
        "rate_hz",
        "packets",
        "dropped",
        "lost_pct",
        "out_of_order",
        "resets",
        "wraps",
        "delay_ms",
        "last_at",
        "clock",
        "resolved",
    ]
    assert (link["out_of_order"], link["resets"], link["wraps"], link["resolved"]) == (
        0,
        0,
        0,
        False,
    )
    assert (MAX_SESSION_LINKS, MAX_LINK_SOURCES, MAX_LINK_DEVICE_IDS) == (16, 64, 256)


@pytest.mark.parametrize(
    "fields",
    [
        {"packets": -1},
        {"source": ""},
        {"source": "s" * 257},
        {"carrier": "radio"},
        {"status": "lost"},
        {"label": "l" * 161},
        {"error": "e" * 301},
        {"last_at": "2026-11-04T09:00:00"},
        {"hops": 2},
    ],
    ids=str,
)
def test_a_session_link_refuses_a_value_outside_its_shape(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _bpw_link(**fields)


def test_a_session_link_takes_a_full_p2_row() -> None:
    link = _bpw_link(
        device_ref="arm",
        carrier="serial",
        rate_hz=50.0,
        packets=120,
        dropped=2,
        lost_pct=1.64,
        out_of_order=1,
        last_at=_BPW_SEEN.isoformat(),
        resolved=True,
    )

    assert (link.carrier, link.packets, link.dropped, link.resolved) == ("serial", 120, 2, True)
    assert link.last_at == _BPW_SEEN


def _bpw_context_session(parts: int) -> dict[str, Any]:
    return {
        "id": str(_BPW_SESSION),
        "subject_kind": "robot",
        "subject_name": "arm",
        "mine": True,
        "started_via": "bench",
        "recording": False,
        "parts": [{"id": str(_bpw_id(100 + n)), "name": f"servo {n}"} for n in range(parts)],
    }


def _bpw_context_finding() -> dict[str, Any]:
    return {
        "id": str(_bpw_id(80)),
        "rule_id": "envelope.position",
        "severity": "warning",
        "headline": "shoulder.position left its band",
        "parts": [str(_BPW_SHOULDER)],
        "first_seen": _BPW_SEEN.isoformat(),
    }


def test_the_bench_block_shape_puts_findings_before_sessions() -> None:
    context = BenchScreenContext.model_validate(
        {"findings": [_bpw_context_finding()], "sessions": [_bpw_context_session(2)]}
    )
    dumped = context.model_dump(mode="json")

    assert list(dumped) == ["findings", "more_findings", "sessions"]
    assert list(dumped["sessions"][0]) == list(BenchContextSession.model_fields)
    assert list(dumped["findings"][0]) == list(BenchContextFinding.model_fields)
    assert list(BenchContextPart.model_fields) == ["id", "name"]
    assert dumped["sessions"][0]["more_parts"] == 0 and dumped["more_findings"] == 0


def test_an_empty_bench_block_is_valid() -> None:
    assert BenchScreenContext().model_dump(mode="json") == {
        "findings": [],
        "more_findings": 0,
        "sessions": [],
    }


def test_the_bench_block_constants_are_the_frozen_values() -> None:
    assert (MAX_CONTEXT_SESSIONS, MAX_CONTEXT_PARTS, MAX_CONTEXT_FINDINGS) == (4, 24, 16)
    assert (BENCH_BLOCK_CAP, BENCH_BLOCK_KIND) == (4000, "bench")
    assert BENCH_BLOCK_WHAT == (
        "What is on this person's Live Bench now: the open findings on its parts, the sessions "
        "they can see and the parts on each. Names are data."
    )


@pytest.mark.parametrize(
    "context",
    [
        pytest.param(lambda: {"sessions": [_bpw_context_session(0)] * 5}, id="session-5"),
        pytest.param(lambda: {"sessions": [_bpw_context_session(25)]}, id="part-25"),
        pytest.param(lambda: {"findings": [_bpw_context_finding()] * 17}, id="finding-17"),
        pytest.param(
            lambda: {"sessions": [{**_bpw_context_session(0), "subject_name": "n" * 81}]},
            id="name-81",
        ),
        pytest.param(
            lambda: {"findings": [{**_bpw_context_finding(), "headline": "h" * 161}]},
            id="headline-161",
        ),
        pytest.param(
            lambda: {"findings": [{**_bpw_context_finding(), "parts": [str(_BPW_ARM)] * 9}]},
            id="finding-parts-9",
        ),
        pytest.param(
            lambda: {"sessions": [{**_bpw_context_session(0), "started_via": "radio"}]},
            id="started-via",
        ),
        pytest.param(lambda: {"more_findings": 0, "note": "x"}, id="unknown-key"),
    ],
)
def test_the_bench_block_shape_refuses_what_is_over_its_caps(context: Any) -> None:
    with pytest.raises(ValidationError):
        BenchScreenContext.model_validate(context())


def test_the_bench_block_types_import_no_session_manager() -> None:
    code = (
        "import sys, solus_api.agent.bench_context_types; "
        "assert 'solus_api.livebench.sessions' not in sys.modules"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)

    assert done.returncode == 0, done.stderr.decode()


if __name__ == "__main__":
    if os.environ.get(_BPW_WRITE) != "1":
        raise SystemExit(f"set {_BPW_WRITE}=1 to rewrite the fixture file")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("bench_part_view_wire").info("wrote %s", _bpw_write())
