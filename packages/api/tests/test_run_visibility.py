"""SOLUSDEV-330 P1 fixes: a run as its reader may read it (livebench/runs/run_visibility.py,
docs/api/bench-runs.md "Per viewer").

A run a member may see can still hold hardware hidden from them: a part recorded under a robot
in the graph, later taken off it and kept out of the graph by its onboarder. Every reader of a
run's manifest goes through `load_visible`, so the detail, findings, narrate and compare routes
and SOL's run tools all leave that hardware out the same way: its part, snapshots, findings and
packets, its id in `subject.part_ids`, and its rows of a kept configuration snapshot (the
robot's, which wired it when the run was recorded). A comparison is computed from what is left, so
`source_snapshots_changed` and the simulation verdicts never tell of a hidden part's change.

A run whose roots are hidden from the reader is not found at all, also when two members each
keep one of its roots out of the graph.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.agent.tools.bench_tool_types import COMPARE_RUNS, LIST_RUNS, OPEN_RUN
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.hardware.operations import HardwareEntityCreate, ReviewedHardwareOperations
from solus_api.livebench.runs import run_visibility
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import (
    PartEvidence,
    RevisionSnapshot,
    RunManifest,
    SensorReference,
)
from solus_api.livebench.runs.run_compare_service import compare_run_pair
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_bench_run_tools import (
    _BRT_SECRET,
    _BRT_START,
    _brt_config,
    _brt_entity,
    _brt_file,
    _brt_finding,
    _brt_ok,
    _brt_part,
    _brt_robot_subject,
    _BrtRig,
)
from test_bench_run_tools import brt as brt
from test_run_subject import _hide
from test_runs_compare_twin import _routine_sim, _shoulder, _stalled_run

_RV_DEVICE = "usb:SECRET"
_RV_RATING = 7.125
_RV_MODEL = "SG-HIDDEN-90"
#: What a reader who may not see the hidden part must never be answered.
_RV_HELD_BACK = (_BRT_SECRET, _RV_DEVICE, "grip.", "secret_rule", str(_RV_RATING), _RV_MODEL)


def _rv_row(part: uuid.UUID, address: str, model: str) -> dict[str, Any]:
    return {"protocol": "bus", "address": address, "part_entity_id": str(part), "model": model}


def _rv_robot_config(
    robot: uuid.UUID, rows: list[dict[str, Any]], version: str = "1"
) -> RevisionSnapshot:
    """The robot's accepted configuration as a run keeps it: one bus row per wired part, each
    row's leaves recorded by position (`bus_map.<row>.<leaf>`), as hardware/config.py stores."""
    records = {
        f"bus_map.{index}.{leaf}": {"by": "user", "source": f"{row['model']}.yaml"}
        for index, row in enumerate(rows)
        for leaf in row
    }
    payload = {"schema_version": 2, "entity_id": str(robot), "bus_map": rows, "provenance": records}
    return RevisionSnapshot(
        entity_id=robot,
        kind="hardware_config",
        name="Accepted hardware configuration",
        revision=version,
        data=json.dumps(payload),
    )


def _rv_stall(device: str, prefix: str, current: float, *, at: int = 0) -> list[dict[str, Any]]:
    """Ten packets of a part held still at 0 deg against a 90 deg command, drawing `current`."""
    start = _BRT_START + timedelta(seconds=at)
    names = (f"{prefix}.position", f"{prefix}.command", f"{prefix}.current")
    return [
        {
            "device_id": device,
            "timestamp": start + timedelta(milliseconds=500 * n),
            "values": dict(zip(names, (0.0, 90.0, current), strict=True)),
            "units": dict(zip(names, ("deg", "deg", "A"), strict=True)),
        }
        for n in range(10)
    ]


def _rv_stalling_part(
    entity_id: uuid.UUID, name: str, device: str, prefix: str, rating: float, **fields: Any
) -> PartEvidence:
    return _brt_part(
        entity_id,
        name,
        device,
        current_signal=f"{prefix}.current",
        position_signal=f"{prefix}.position",
        command_signal=f"{prefix}.command",
        stall_current_a=rating,
        position_unit="deg",
        **fields,
    )


def _rv_manifest(shown: uuid.UUID, secret: uuid.UUID, robot: uuid.UUID) -> RunManifest:
    """A robot run that recorded a part the reader may see and one hidden from them."""
    parts = [
        _brt_part(shown, "elbow", "arm/elbow"),
        _brt_part(secret, _BRT_SECRET, _RV_DEVICE),
    ]
    return RunManifest.model_validate(
        {
            "robot_id": robot,
            "subject": _brt_robot_subject(robot, parts),
            "started_at": _BRT_START,
            "parts": [part.model_dump() for part in parts],
            "snapshots": [
                _brt_config(shown, "1").model_dump(),
                _brt_config(secret, "1").model_dump(),
            ],
            "findings": [
                _brt_finding(shown, "seen").model_dump(),
                _brt_finding(secret, "secret_rule").model_dump(),
            ],
            "packets": [
                *_rv_stall("arm/elbow", "elbow", 2.5),
                *_rv_stall(_RV_DEVICE, "grip", 9.0),
                *_rv_stall("arm/unlisted", "loose", 1.0),
            ],
        }
    )


# ------------------------------------------------------------------------- the pure filters


def test_without_hidden_drops_the_part_and_everything_recorded_of_it() -> None:
    robot, shown, secret = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    stored = _rv_manifest(shown, secret, robot)

    read = run_visibility.without_hidden(stored, frozenset({secret}))

    assert [part.entity_id for part in read.parts] == [shown]
    assert [snap.entity_id for snap in read.snapshots] == [shown]
    assert [found.rule_id for found in read.findings] == ["seen"]
    # the packets of the dropped part go too; a device no part names stays
    assert {packet.device_id for packet in read.packets} == {"arm/elbow", "arm/unlisted"}
    assert read.subject is not None and read.subject.part_ids == [shown]
    assert (read.subject.kind, read.subject.root_id, read.robot_id) == ("robot", robot, robot)
    # a copy: the stored manifest still holds everything
    assert len(stored.parts) == 2 and len(stored.packets) == 30
    assert stored.subject is not None and len(stored.subject.part_ids) == 2
    # nothing hidden: the manifest itself
    assert run_visibility.without_hidden(stored, frozenset()) is stored


def test_without_hidden_cleans_a_kept_configuration_that_names_the_hidden_part() -> None:
    """The robot is in the graph, so its accepted configuration is kept; the row that wired the
    hidden part, and the records of that row, are not. The rows after it move up with theirs."""
    robot, shown, secret, wrist = (uuid.uuid4() for _ in range(4))
    rows = [
        _rv_row(shown, "1", "elbow-servo"),
        _rv_row(secret, "7", _RV_MODEL),
        _rv_row(wrist, "9", "wrist-servo"),
    ]
    config = _rv_robot_config(robot, rows, version="4")
    untouched = _rv_robot_config(wrist, [rows[0]])
    stored = _rv_manifest(shown, secret, robot)
    stored = stored.model_copy(update={"snapshots": [*stored.snapshots, config, untouched]})

    read = run_visibility.without_hidden(stored, frozenset({secret}))

    assert str(secret) not in read.model_dump_json() and _RV_MODEL not in read.model_dump_json()
    kept = {(snap.entity_id, snap.kind): snap for snap in read.snapshots}
    cleaned = kept[robot, "hardware_config"]
    assert cleaned.revision == "4" and cleaned.data is not None
    document = json.loads(cleaned.data)
    assert document["bus_map"] == [rows[0], rows[2]]
    assert (document["schema_version"], document["entity_id"]) == (2, str(robot))
    # each kept row still reads its own records, at its new place
    assert set(document["provenance"]) == {
        f"bus_map.{index}.{leaf}" for index in (0, 1) for leaf in rows[0]
    }
    assert document["provenance"]["bus_map.0.model"]["source"] == "elbow-servo.yaml"
    assert document["provenance"]["bus_map.1.model"]["source"] == "wrist-servo.yaml"
    # a configuration that names nothing hidden is the stored one; the stored manifest is whole
    assert kept[wrist, "hardware_config"] is untouched
    assert _RV_MODEL in (config.data or "") and config in stored.snapshots


def test_without_hidden_cleans_a_configuration_keyed_by_part() -> None:
    """A configuration stored as one document per robot keeps each part's under its id."""
    robot, shown, secret = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    payload = {
        "schema_version": 1,
        "robot_entity_id": str(robot),
        "bus_map": [_rv_row(secret, "7", _RV_MODEL)],
        "parts": {str(shown): {"lifecycle": "live"}, str(secret): {"lifecycle": "planned"}},
        "provenance": {
            "bus_map": {"by": "user", "source": None},
            f"parts.{shown}.lifecycle": {"by": "user", "source": None},
            f"parts.{secret}.lifecycle": {"by": "user", "source": None},
        },
    }
    config = _brt_config(robot, "2").model_copy(update={"data": json.dumps(payload)})
    stored = _rv_manifest(shown, secret, robot)
    stored = stored.model_copy(update={"snapshots": [*stored.snapshots, config]})

    read = run_visibility.without_hidden(stored, frozenset({secret}))

    assert str(secret) not in read.model_dump_json() and _RV_MODEL not in read.model_dump_json()
    (cleaned,) = [snap for snap in read.snapshots if snap.entity_id == robot]
    assert json.loads(cleaned.data or "") == {
        "schema_version": 1,
        "robot_entity_id": str(robot),
        "bus_map": [],
        "parts": {str(shown): {"lifecycle": "live"}},
        "provenance": {
            "bus_map": {"by": "user", "source": None},
            f"parts.{shown}.lifecycle": {"by": "user", "source": None},
        },
    }


@pytest.mark.parametrize(
    "shape",
    [
        '{{"note": "wired beside {secret}"}}',
        '{{"bus_map": "{secret}"}}',
        '{{"bus_map": [["{secret}"]], "parts": ["{secret}"], "provenance": 3}}',
        '{{"provenance": {{"parts.{upper}.lifecycle": 1}}, "links": [{{"to": "{upper}"}}]}}',
        '["{secret}"]',
        "not json {secret}",
        # written more tightly than a run writes: cleaned, it would outgrow what was stored
        '{{"parts":{{"{secret}":0}},"pad":[' + ",".join("0" * 80) + "]}}",
    ],
)
def test_without_hidden_withholds_data_it_cannot_clean_of_the_hidden_part(shape: str) -> None:
    """Fail closed: data that still names the hidden part after the known places are cleaned is
    not answered at all. The snapshot stays, with its revision."""
    robot, shown, secret = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    data = shape.format(secret=secret, upper=str(secret).upper())
    odd = _brt_config(robot, "3").model_copy(update={"kind": "robot", "data": data})
    stored = _rv_manifest(shown, secret, robot)
    stored = stored.model_copy(update={"snapshots": [*stored.snapshots, odd]})

    read = run_visibility.without_hidden(stored, frozenset({secret}))

    (kept,) = [snap for snap in read.snapshots if snap.entity_id == robot]
    assert (kept.kind, kept.revision, kept.data) == ("robot", "3", None)
    assert str(secret) not in read.model_dump_json().lower()
    assert odd.data == data  # a copy


def test_without_hidden_drops_the_packets_of_a_device_named_hidden_elsewhere() -> None:
    """A device that is a hidden part's in another run read beside this one: its packets go
    here too, though this run lists no part for it."""
    robot, shown, secret = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    before = _rv_manifest(shown, secret, robot)
    after = before.model_copy(update={"parts": before.parts[:1]})

    named = run_visibility.hidden_texts([before, after], frozenset({secret}))
    read = run_visibility.without_hidden(after, frozenset({secret}), named)

    assert named == frozenset({str(secret), _RV_DEVICE})
    assert {packet.device_id for packet in read.packets} == {"arm/elbow", "arm/unlisted"}
    assert run_visibility.hidden_texts([before], frozenset()) == frozenset()


def test_compared_unhidden_drops_every_item_naming_hidden_hardware() -> None:
    shown, secret = str(uuid.uuid4()), str(uuid.uuid4())
    result: dict[str, Any] = {
        "config_changes": [{"entity_id": shown}, {"entity_id": secret}],
        "divergences": [{"device_id": "arm/elbow"}, {"device_id": _RV_DEVICE}],
        "finding_deltas": [{"subjects": [shown]}, {"subjects": [shown, secret]}],
        "clamp_attributions": [{"entity_id": secret}],
        "insufficient": [{"device_id": _RV_DEVICE, "signal": "grip.force"}],
        "expected_source": "sim",
        "evidence": {
            "real_passed": True,
            "residuals": {shown: {"status": "consistent"}, secret: {}},
        },
    }

    read = run_visibility.compared_unhidden(result, frozenset({secret, _RV_DEVICE}))

    assert read == {
        "config_changes": [{"entity_id": shown}],
        "divergences": [{"device_id": "arm/elbow"}],
        "finding_deltas": [{"subjects": [shown]}],
        "clamp_attributions": [],
        "insufficient": [],
        "expected_source": "sim",
        "evidence": {"real_passed": True, "residuals": {shown: {"status": "consistent"}}},
    }
    assert len(result["config_changes"]) == 2  # a copy
    assert run_visibility.compared_unhidden(result, frozenset()) == result


def test_summary_without_hidden_counts_only_the_parts_the_reader_may_see() -> None:
    robot, shown, secret = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    info = run_store.RunRead.model_validate(
        {
            "id": uuid.uuid4(),
            "subject": {"kind": "robot", "root_id": robot, "part_ids": [shown, secret]},
            "name": "Sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _BRT_START,
            "baseline": True,
        }
    )

    read = run_visibility.summary_without_hidden(info, frozenset({secret}))

    assert read.subject is not None and read.subject.part_ids == [shown]
    assert (read.baseline, read.robot_id, read.id) == (True, robot, info.id)
    assert info.subject is not None and len(info.subject.part_ids) == 2  # a copy
    assert run_visibility.summary_without_hidden(info, frozenset()) is info


def _rv_sight_run(*, camera: bool) -> RunManifest:
    """A run of two parts, a lidar row on a device that is none of theirs, and (`camera`) a
    camera row on the first part's device."""
    start = _BRT_START
    parts = [
        PartEvidence.model_construct(entity_id=uuid.uuid4(), device_id="usb:RV-SHOWN"),
        PartEvidence.model_construct(entity_id=uuid.uuid4(), device_id="usb:RV-OTHER"),
    ]
    lidar = SensorReference(
        artifact_id=uuid.uuid4(), timestamp=start, kind="lidar", device_id="usb:RV-LIDAR"
    )
    eye = SensorReference(
        artifact_id=uuid.uuid4(), timestamp=start, kind="camera", device_id="usb:RV-SHOWN"
    )
    sensors = [lidar, eye] if camera else [lidar]
    devices = ["usb:RV-SHOWN", "usb:RV-OTHER", "usb:RV-LIDAR"]
    return RunManifest(robot_id=uuid.uuid4(), started_at=start).model_copy(
        update={"parts": parts, "sensors": sensors, "devices": devices}
    )


def _rv_sight_left_out(stored: RunManifest, left_out: str) -> RunManifest:
    """The manifest as a reader reads it with exactly one kind of row left out."""
    if left_out == "part":
        return stored.model_copy(update={"parts": stored.parts[:1]})
    if left_out == "device":
        return stored.model_copy(update={"devices": stored.devices[:2]})
    if left_out == "sensor_row":
        return stored.model_copy(update={"sensors": stored.sensors[1:]})
    return run_visibility.without_hidden(stored, frozenset())


@pytest.mark.parametrize("camera", [False, True], ids=["no_camera", "camera"])
@pytest.mark.parametrize("left_out", ["nothing", "part", "device", "sensor_row"])
def test_video_sight_says_whether_nothing_of_the_run_is_withheld(
    camera: bool, left_out: str
) -> None:
    stored = _rv_sight_run(camera=camera)
    visible = _rv_sight_left_out(stored, left_out)

    sight = run_visibility.video_sight(stored, visible)

    # a camera or not: the reader's view keeps every part, device and sensor row, or it does not
    assert sight.nothing_withheld is (left_out == "nothing")
    # `whole` is as it always was: it also needs a camera row
    assert sight.whole is (camera and left_out == "nothing")
    assert sight.whole is run_visibility.video_whole(stored, visible)


@pytest.mark.parametrize("camera", [False, True], ids=["no_camera", "camera"])
def test_video_sight_of_a_part_hidden_through_without_hidden_withholds(camera: bool) -> None:
    stored = _rv_sight_run(camera=camera)
    hidden = stored.parts[1].entity_id

    sight = run_visibility.video_sight(
        stored, run_visibility.without_hidden(stored, frozenset({hidden}))
    )

    assert (sight.nothing_withheld, sight.whole) == (False, False)


def test_video_sight_of_a_recorder_only_device_left_out_withholds() -> None:
    stored = _rv_sight_run(camera=False)

    seen = run_visibility.without_hidden(stored, frozenset(), frozenset({"usb:RV-LIDAR"}))

    sight = run_visibility.video_sight(stored, seen)
    assert (sight.nothing_withheld, sight.whole) == (False, False)


def test_a_video_sight_made_with_one_argument_withholds_nothing_it_does_not_say() -> None:
    sight = run_visibility.VideoSight(True)

    assert (sight.whole, sight.cameras, sight.nothing_withheld) == (True, frozenset(), False)
    assert run_visibility.VideoSight(False, frozenset({"usb:RV"}), True).nothing_withheld is True


# ------------------------------------------------- a visible run that holds a hidden part


@pytest.fixture
async def rv_pair(brt: _BrtRig, db: AsyncSession) -> SimpleNamespace:
    """Two runs of a robot in the graph. Each recorded `elbow` and a part Alice has since kept
    out of the graph; both parts stall. The robot's accepted configuration wired both parts when
    the runs were recorded. The runs differ only in the hidden part: its CAD revision, its
    config snapshot, its row of the robot's configuration and what it drew."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    shown = await _brt_entity(db, brt.project, "elbow")
    secret = await _brt_entity(db, brt.project, _BRT_SECRET)
    await _hide(db, brt.alice, secret)
    runs = []
    for at, revision in enumerate(("r1", "r2")):
        wired = [_rv_row(shown, "1", "elbow-servo"), _rv_row(secret, "7", f"{_RV_MODEL}-{at}")]
        parts = [
            _rv_stalling_part(shown, "elbow", "arm/elbow", "elbow", 2.0),
            _rv_stalling_part(
                secret, _BRT_SECRET, _RV_DEVICE, "grip", _RV_RATING, cad_revision=revision
            ),
        ]
        packets = [
            *_rv_stall("arm/elbow", "elbow", 2.5),
            *_rv_stall(_RV_DEVICE, "grip", 9.0 + at),
        ]
        runs.append(
            await _brt_file(
                brt,
                db,
                subject=_brt_robot_subject(robot, parts),
                parts=parts,
                snapshots=[_brt_config(secret, str(at)), _rv_robot_config(robot, wired)],
                findings=[_brt_finding(shown, "seen"), _brt_finding(secret, "secret_rule")],
                packets=packets,
                at=at,
            )
        )
    return SimpleNamespace(robot=robot, shown=shown, secret=secret, first=runs[0], second=runs[1])


def _rv_url(rig: _BrtRig, *parts: object) -> str:
    return rig.team.url("bench", "runs", *(str(part) for part in parts))


def _rv_held_back(text: str, secret: uuid.UUID) -> list[str]:
    """What `text` tells of the hidden part."""
    return [held for held in (*_RV_HELD_BACK, str(secret)) if held in text]


async def test_the_run_routes_leave_out_a_part_hidden_from_the_caller(
    client: AsyncClient,
    app: FastAPI,
    brt: _BrtRig,
    rv_pair: SimpleNamespace,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /runs/{id}, its /findings and /narrate, GET /runs and POST /runs/compare, as the
    teammate and as the onboarder."""
    sent: list[str] = []

    async def complete(query: str, **kwargs: Any) -> Any:
        sent.append(query + kwargs["conversation"].system + kwargs["conversation"].messages[0].text)
        return SimpleNamespace(text="{}")

    monkeypatch.setattr(app.state.write_ups, "complete", complete)
    pair = {"baseline_id": str(rv_pair.first), "candidate_id": str(rv_pair.second)}

    async def read(headers: dict[str, str]) -> dict[str, Any]:
        detail = await client.get(_rv_url(brt, rv_pair.first), headers=headers)
        found = await client.get(_rv_url(brt, rv_pair.first, "findings"), headers=headers)
        told = await client.post(_rv_url(brt, rv_pair.first, "narrate"), headers=headers)
        compared = await client.post(_rv_url(brt, "compare"), headers=headers, json=pair)
        listed = await client.get(_rv_url(brt), headers=headers)
        answers = {
            "detail": detail,
            "findings": found,
            "narrate": told,
            "compare": compared,
            "list": listed,
        }
        for name, response in answers.items():
            assert response.status_code == 200, (name, response.text)
        return {name: response.json()["data"] for name, response in answers.items()}

    his = await read(bob_headers)
    to_model_for_him = list(sent)
    sent.clear()
    hers = await read(alice_headers)

    for name, body in his.items():
        assert _rv_held_back(json.dumps(body), rv_pair.secret) == [], name
    assert _rv_held_back(" ".join(to_model_for_him), rv_pair.secret) == []
    # the filter drops only what is hidden: the visible part is still read, judged and narrated
    assert [part["name"] for part in his["detail"]["manifest"]["parts"]] == ["elbow"]
    one_part = [str(rv_pair.shown)]
    assert his["detail"]["manifest"]["subject"]["part_ids"] == one_part
    assert his["detail"]["summary"]["subject"]["part_ids"] == one_part
    # the robot's configuration is still his to read, without the row that wired the hidden part
    (robot_config,) = his["detail"]["manifest"]["snapshots"]
    assert robot_config["entity_id"] == str(rv_pair.robot)
    assert [row["model"] for row in json.loads(robot_config["data"])["bus_map"]] == ["elbow-servo"]
    assert [card["headline"] for card in his["findings"]["findings"]] == ["Possible stall at elbow"]
    told_him = [ln for ln in his["narrate"]["write_up"]["blocks"]["findings"] if ln["finding_id"]]
    assert (his["narrate"]["stored"], [line["text"] for line in told_him]) == (False, ["seen"])
    assert len(to_model_for_him) == 1 and '"elbow"' in to_model_for_him[0]
    assert [delta["rule_id"] for delta in his["compare"]["finding_deltas"]] == ["seen"]
    # the runs differ only in the hidden part: for him nothing changed
    assert his["compare"]["source_snapshots_changed"] is False
    assert his["compare"]["config_changes"] == his["compare"]["divergences"] == []
    listed = {row["id"]: row["subject"]["part_ids"] for row in his["list"]["runs"]}
    assert listed == {str(rv_pair.first): one_part, str(rv_pair.second): one_part}

    # the onboarder reads her own part everywhere
    for name in ("detail", "findings", "compare"):
        text = json.dumps(hers[name])
        assert str(rv_pair.secret) in text, name
    assert _RV_DEVICE in json.dumps(hers["detail"]) and _BRT_SECRET in " ".join(sent)
    assert f"{_RV_MODEL}-0" in json.dumps(hers["detail"])
    told_her = [ln for ln in hers["narrate"]["write_up"]["blocks"]["findings"] if ln["finding_id"]]
    assert len(hers["findings"]["findings"]) == len(told_her) == 2
    assert hers["compare"]["source_snapshots_changed"] is True
    assert {change["field"] for change in hers["compare"]["config_changes"]} == {"cad_revision"}
    assert len(hers["list"]["runs"][0]["subject"]["part_ids"]) == 2


async def test_a_summary_never_lists_a_part_hidden_from_the_caller(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    rv_pair: SimpleNamespace,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Every route that answers a run's summary (pin, stop, the detail), also for a run of
    picked parts that are all hidden from the caller. (Baseline plans over every part of the
    run, so a hidden part is its 404.)"""
    picked = await _brt_file(
        brt,
        db,
        subject={"kind": "parts", "root_id": str(rv_pair.robot), "part_ids": [str(rv_pair.secret)]},
        parts=[_brt_part(rv_pair.secret, _BRT_SECRET, _RV_DEVICE)],
        at=9,
    )

    async def subjects(headers: dict[str, str], run: uuid.UUID) -> list[list[str]]:
        detail = await client.get(_rv_url(brt, run), headers=headers)
        answers = [
            await client.post(_rv_url(brt, run, "pin"), headers=headers),
            await client.post(_rv_url(brt, run, "stop"), headers=headers),
        ]
        for response in (detail, *answers):
            assert response.status_code == 200, response.text
        halves = detail.json()["data"]
        return [
            halves["summary"]["subject"]["part_ids"],
            halves["manifest"]["subject"]["part_ids"],
            *(response.json()["data"]["subject"]["part_ids"] for response in answers),
        ]

    one, both = [str(rv_pair.shown)], sorted([str(rv_pair.shown), str(rv_pair.secret)])
    assert await subjects(bob_headers, rv_pair.first) == [one] * 4
    assert await subjects(bob_headers, picked) == [[]] * 4
    assert [sorted(ids) for ids in await subjects(alice_headers, rv_pair.first)] == [both] * 4
    assert await subjects(alice_headers, picked) == [[str(rv_pair.secret)]] * 4


async def test_the_run_tools_read_through_the_same_loader_as_the_routes(
    brt: _BrtRig, rv_pair: SimpleNamespace
) -> None:
    """`bench.compare_runs` tells of no change in a hidden part, and `bench.list_runs` counts
    the parts `bench.open_run` lists."""
    pair = {"baseline_id": str(rv_pair.first), "candidate_id": str(rv_pair.second)}

    his_compared = await brt.call(brt.bob, COMPARE_RUNS, pair)
    his_listed = await brt.call(brt.bob, LIST_RUNS, {})
    his_opened = await brt.call(brt.bob, OPEN_RUN, {"run_id": str(rv_pair.first)})
    her_compared = _brt_ok(await brt.call(brt.alice, COMPARE_RUNS, pair))
    her_listed = _brt_ok(await brt.call(brt.alice, LIST_RUNS, {}))

    assert _brt_ok(his_compared)[0]["source_snapshots_changed"] is False
    assert her_compared[0]["source_snapshots_changed"] is True
    counted = {row["run_id"]: row["subject"]["parts"] for row in _brt_ok(his_listed)[1:]}
    assert counted == {str(rv_pair.first): 1, str(rv_pair.second): 1}
    assert len(_brt_ok(his_opened)[0]["parts"]) == counted[str(rv_pair.first)]
    assert {row["subject"]["parts"] for row in her_listed[1:]} == {2}
    for answer in (his_compared, his_listed, his_opened):
        assert answer.value is not None
        assert _rv_held_back(answer.value["text"], rv_pair.secret) == []


async def test_load_visible_reads_as_the_bound_viewer(
    brt: _BrtRig, db: AsyncSession, rv_pair: SimpleNamespace
) -> None:
    with bind_scope(GraphReadScope(brt.project, viewer_id=brt.alice)):
        record = await run_store.record(db, brt.project, rv_pair.first)
    ttl = brt.deps.settings.artifact_ttl_seconds

    async def load(viewer: uuid.UUID | None) -> RunManifest:
        with bind_scope(GraphReadScope(brt.project, viewer_id=viewer)):
            return await run_visibility.load_visible(db, brt.artifacts, record, brt.alice, ttl)

    assert [part.name for part in (await load(brt.bob)).parts] == ["elbow"]
    assert len((await load(brt.alice)).parts) == 2
    assert len((await load(None)).parts) == 2  # the system view hides nothing


async def test_a_simulation_verdict_never_tells_of_a_hidden_parts_stall(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    engine: AsyncEngine,
    brt: _BrtRig,
) -> None:
    """The run's only stall is the shoulder's, which Alice has since kept out of the graph. Read
    against the simulation, the teammate's verdict says nothing; hers says the run failed."""
    robot = await _brt_entity(db, brt.project, "arm", kinds.PHYSICAL_ROBOT)
    part = await _shoulder(db, brt.project)
    sim = await _routine_sim(engine, brt.project, robot)
    run, _ = await _stalled_run(db, app, brt.project, robot, part)
    await _hide(db, brt.alice, part)
    ttl, captures = brt.deps.settings.artifact_ttl_seconds, brt.deps.captures
    assert captures is not None

    async def compared(viewer: uuid.UUID) -> dict[str, Any]:
        with bind_scope(GraphReadScope(brt.project, viewer_id=viewer)):
            return await compare_run_pair(
                db,
                brt.artifacts,
                captures,
                brt.project,
                viewer,
                ttl,
                uuid.UUID(run),
                uuid.UUID(run),
                sim,
            )

    his, hers = (await compared(brt.bob))["evidence"], (await compared(brt.alice))["evidence"]

    assert (hers["real_passed"], hers["sim_control"]) == (False, "electrical_or_mechanical")
    assert str(part) in hers["residuals"]
    assert (his["real_passed"], his["sim_control"], his["residuals"]) == (None, None, {})
    assert his["simulation_gap"] is False


# ------------------------------------------ a rootless run with a root hidden from the reader


async def _rv_lone(db: AsyncSession, rig: _BrtRig, onboarder: uuid.UUID, name: str) -> uuid.UUID:
    """A part on no robot, in the graph, that `onboarder` onboarded."""
    created, _ = await ReviewedHardwareOperations(db, rig.project, onboarder).create(
        uuid.uuid4(),
        HardwareEntityCreate.model_validate({"kind": "part", "name": name}),
        in_graph=True,
        onboarded_by=onboarder,
    )
    await db.commit()
    return uuid.UUID(str(created["entity"]["id"]))


async def test_a_rootless_run_is_not_found_by_a_reader_one_of_its_roots_is_hidden_from(
    client: AsyncClient,
    brt: _BrtRig,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    """Alice and Bob each onboarded one lone part of a run of both. Each then keeps their own
    part out of the graph: nobody sees both roots, so nobody reads the run."""
    hers = await _rv_lone(db, brt, brt.alice, "Left board")
    his = await _rv_lone(db, brt, brt.bob, "Right board")
    parts = [_brt_part(hers, "Left board", "usb:LEFT"), _brt_part(his, _BRT_SECRET, _RV_DEVICE)]
    subject = {"kind": "parts", "root_id": None, "part_ids": sorted(str(p) for p in (hers, his))}
    run = await _brt_file(
        brt,
        db,
        subject=subject,
        parts=parts,
        findings=[_brt_finding(his, "secret_rule")],
        packets=_rv_stall(_RV_DEVICE, "grip", 9.0),
    )

    async def seen(headers: dict[str, str]) -> dict[str, Any]:
        listed = await client.get(_rv_url(brt), headers=headers)
        assert listed.status_code == 200, listed.text
        return {
            "detail": (await client.get(_rv_url(brt, run), headers=headers)).status_code,
            "findings": (
                await client.get(_rv_url(brt, run, "findings"), headers=headers)
            ).status_code,
            "narrate": (
                await client.post(_rv_url(brt, run, "narrate"), headers=headers)
            ).status_code,
            "listed": str(run) in {row["id"] for row in listed.json()["data"]["runs"]},
        }

    async def keep_out(headers: dict[str, str], part: uuid.UUID) -> None:
        url = brt.team.url("hardware", "entities", str(part), "graph")
        response = await client.put(url, headers=headers, json={"in_graph": False})
        assert response.status_code == 200, response.text

    everything = {"detail": 200, "findings": 200, "narrate": 200, "listed": True}
    nothing = {"detail": 404, "findings": 404, "narrate": 404, "listed": False}
    assert await seen(alice_headers) == await seen(bob_headers) == everything

    await keep_out(alice_headers, hers)
    assert (await seen(alice_headers), await seen(bob_headers)) == (everything, nothing)
    await keep_out(bob_headers, his)  # the run stays Alice's by its flags: his part is in it
    assert (await seen(alice_headers), await seen(bob_headers)) == (nothing, nothing)
    for viewer in (brt.alice, brt.bob):
        listed = await brt.call(viewer, LIST_RUNS, {})
        opened = await brt.call(viewer, OPEN_RUN, {"run_id": str(run)})
        assert str(run) not in json.dumps(_brt_ok(listed)) and not opened.ok
