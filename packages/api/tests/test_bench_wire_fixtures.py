"""SOLUSDEV-330 P1-09: the run shapes the desktop decodes, pinned as JSON files
(`tests/fixtures/bench_wire/`; docs/api/bench-runs.md, "The desktop's decoders").

Each file is what a route answers in `data`: a `RunRead` (`store.summary`), the run list, or a
run detail (`store.detail`). The values are built here from fixed ids and times, through the
models and the store, and each must equal its file. The desktop's decoder tests read the same
files, so a change of the wire shape shows on both sides.

To rewrite the files after a deliberate change, run this module as a script (pytest strips the
ambient `SOLUS_*` environment before a test can read it), from `packages/api`:

    SOLUS_WRITE_FIXTURES=1 uv run --no-sync python tests/test_bench_wire_fixtures.py
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, parse_manifest
from solus_api.livebench.runs.store import RunRead
from solus_api.models import Domain, GraphEntity

_BWF_DIR = Path(__file__).parent / "fixtures" / "bench_wire"
_BWF_WRITE = "SOLUS_WRITE_FIXTURES"
_BWF_START = datetime(2026, 11, 4, 9, 0, tzinfo=UTC)
#: the part run's board counts µs since boot and wraps at 2^32 µs (SOLUSDEV-330 P3): its first
#: recorded packet's own time, 50 ms before the wrap, and the segment offset that placed it at
#: `_BWF_START`; the second packet, 100 ms on, is 50 ms past the wrap, so it is unwrapped
_BWF_WRAP_US = 2**32
_BWF_BOOT = datetime(1970, 1, 1, tzinfo=UTC)
_BWF_PRODUCED = _BWF_BOOT + timedelta(microseconds=_BWF_WRAP_US - 50_000)
_BWF_OFFSET_US = (_BWF_START - _BWF_PRODUCED) // timedelta(microseconds=1)
_BWF_FILES = (
    "run_summary_robot.json",
    "run_summary_part.json",
    "run_list.json",
    "run_detail_part.json",
    "run_detail_sim.json",
    "run_detail_legacy.json",
)


def _bwf_id(number: int) -> uuid.UUID:
    return uuid.UUID(f"00000000-0000-4000-8000-{number:012x}")


_BWF_PROJECT, _BWF_USER = _bwf_id(1), _bwf_id(2)
_BWF_ROBOT, _BWF_ELBOW, _BWF_WRIST, _BWF_BOARD = (_bwf_id(n) for n in (16, 17, 18, 19))


def _bwf_part(part: uuid.UUID, name: str, device: str) -> dict[str, Any]:
    return {
        "entity_id": str(part),
        "name": name,
        "device_id": device,
        "position_signal": f"{name}.position",
        "position_unit": "deg",
    }


def _bwf_packets(name: str, device: str) -> list[dict[str, Any]]:
    return [
        {
            "device_id": device,
            "timestamp": (_BWF_START + timedelta(milliseconds=100 * n)).isoformat(),
            "values": {f"{name}.position": 10.0 + n, f"{name}.temperature": 31.5},
            "units": {f"{name}.position": "deg", f"{name}.temperature": "degC"},
            "seq": n,
        }
        for n in range(2)
    ]


def _bwf_read(summary: dict[str, Any], **flags: bool) -> RunRead:
    """The summary as a route reads it: off the run's record, with the record's own flags."""
    record = GraphEntity(
        id=uuid.UUID(summary["id"]),
        project_id=_BWF_PROJECT,
        kind=run_store.RUN_KIND,
        domain=Domain.PROJECT,
        origin="system",
        name=summary["name"],
        attrs={"summary": summary, **flags},
    )
    return run_store.summary(record)


def _bwf_stored(info: RunSummary) -> dict[str, Any]:
    """What `new_record` stores of a summary built today."""
    stored: dict[str, Any] = run_store.new_record(_BWF_PROJECT, info, _BWF_USER).attrs["summary"]
    return stored


def _bwf_summary(run: int, **fields: Any) -> RunSummary:
    return RunSummary.model_validate(
        {
            "id": str(_bwf_id(run)),
            "name": f"Sweep {run - 31}",
            "origin": "live",
            "status": "completed",
            "started_at": _BWF_START.isoformat(),
            "ended_at": (_BWF_START + timedelta(seconds=30)).isoformat(),
            "packet_count": 2,
            **fields,
        }
    )


def _bwf_robot_run() -> tuple[RunRead, RunManifest]:
    """A robot's run: the subject lists the robot's recorded parts."""
    parts = [str(_BWF_ELBOW), str(_BWF_WRIST)]
    subject = {"kind": "robot", "root_id": str(_BWF_ROBOT), "part_ids": parts}
    info = _bwf_summary(
        32,
        subject=subject,
        session_ids=[str(_bwf_id(48))],
        packet_count=4,
        artifact_id=str(_bwf_id(64)),
    )
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _BWF_START.isoformat(),
            "parts": [
                _bwf_part(_BWF_ELBOW, "elbow", "arm/elbow"),
                _bwf_part(_BWF_WRIST, "wrist", "arm/wrist"),
            ],
            "packets": [*_bwf_packets("elbow", "arm/elbow"), *_bwf_packets("wrist", "arm/wrist")],
        }
    )
    return _bwf_read(_bwf_stored(info), baseline=True), manifest


def _bwf_board_clock(device: str) -> dict[str, Any]:
    """A since-boot board's clock row (`RunClock`): settled at seq 0, wrapped once at seq 1,
    refined 180 µs since."""
    return {
        "source": device,
        "device_id": device,
        "basis": "since_boot",
        "stamped_by": "device",
        "method": "arrival_min",
        "offset_us": _BWF_OFFSET_US + 180,
        "jitter_us": 800,
        "modulus_us": _BWF_WRAP_US,
        "wraps": 1,
        "resets": 0,
        "segments": [{"from_seq": 0, "offset_us": _BWF_OFFSET_US}],
    }


def _bwf_producer_at(n: int) -> datetime:
    """Packet `n`'s own time: 100 ms a packet from `_BWF_PRODUCED`, wrapped at 2^32 µs."""
    since_boot = (_BWF_PRODUCED - _BWF_BOOT) // timedelta(microseconds=1) + 100_000 * n
    return _BWF_BOOT + timedelta(microseconds=since_boot % _BWF_WRAP_US)


def _bwf_part_run() -> tuple[RunRead, RunManifest]:
    """A lone part's run, recorded over two sessions: no robot."""
    subject = {"kind": "part", "root_id": str(_BWF_BOARD), "part_ids": [str(_BWF_BOARD)]}
    info = _bwf_summary(
        33,
        subject=subject,
        session_ids=[str(_bwf_id(49)), str(_bwf_id(50))],
        artifact_id=str(_bwf_id(65)),
    )
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _BWF_START.isoformat(),
            "parts": [_bwf_part(_BWF_BOARD, "board", "usb:LONE-BOARD-0001")],
            "packets": [
                {**packet, "producer_at": _bwf_producer_at(n)}
                for n, packet in enumerate(_bwf_packets("board", "usb:LONE-BOARD-0001"))
            ],
            "clocks": [_bwf_board_clock("usb:LONE-BOARD-0001")],
            "snapshots": [
                {
                    "entity_id": str(_BWF_BOARD),
                    "kind": "part",
                    "name": "board",
                    "revision": "3",
                    "data": "{}",
                }
            ],
        }
    )
    return _bwf_read(_bwf_stored(info), pinned=True), manifest


def _bwf_sim_run() -> tuple[RunRead, RunManifest]:
    """A simulated run of the robot: `source` says so on both halves."""
    subject = {
        "kind": "robot",
        "root_id": str(_BWF_ROBOT),
        "part_ids": [str(_BWF_ELBOW)],
        "source": "sim_session",
    }
    info = _bwf_summary(34, subject=subject, origin="sim", artifact_id=str(_bwf_id(66)))
    manifest = RunManifest.model_validate(
        {
            "subject": subject,
            "started_at": _BWF_START.isoformat(),
            "parts": [_bwf_part(_BWF_ELBOW, "elbow", "arm/elbow")],
            "packets": _bwf_packets("elbow", "arm/elbow"),
            "sim": {
                "provider": "a simulator",
                "family": "rigid-body",
                "version": "3.2.1",
                "model_sha256": "ab" * 32,
                "scene_ref": "scenes/bench.xml",
                "routine": {"kind": "sweep", "joint": "elbow", "seconds": 2.5},
            },
        }
    )
    return _bwf_read(_bwf_stored(info)), manifest


def _bwf_legacy_run() -> tuple[RunRead, RunManifest]:
    """An imported run stored before P1: neither half states a subject. Loaded, then dumped."""
    summary = {
        "id": str(_bwf_id(35)),
        "robot_id": str(_BWF_ROBOT),
        "session_id": None,
        "name": "Imported sweep",
        "origin": "recorded",
        "status": "completed",
        "started_at": _BWF_START.isoformat(),
        "ended_at": (_BWF_START + timedelta(seconds=30)).isoformat(),
        "packet_count": 2,
        "drop_count": 0,
        "artifact_id": str(_bwf_id(67)),
    }
    stored = {
        "schema_version": 1,
        "robot_id": str(_BWF_ROBOT),
        "started_at": _BWF_START.isoformat(),
        "packets": _bwf_packets("elbow", "arm/elbow"),
        "sensors": [],
        "parts": [_bwf_part(_BWF_ELBOW, "elbow", "arm/elbow")],
        "snapshots": [],
    }
    return _bwf_read(summary), parse_manifest(json.dumps(stored).encode())


def _bwf_values() -> dict[str, Any]:
    """Every fixture file's value, by file name."""
    robot, part, sim, legacy = _bwf_robot_run(), _bwf_part_run(), _bwf_sim_run(), _bwf_legacy_run()
    runs = [info.model_dump(mode="json") for info, _ in (robot, part, sim, legacy)]
    values = {
        "run_summary_robot.json": runs[0],
        "run_summary_part.json": runs[1],
        "run_list.json": {"runs": runs, "next_cursor": str(legacy[0].id)},
        "run_detail_part.json": run_store.detail(*part),
        "run_detail_sim.json": run_store.detail(*sim),
        "run_detail_legacy.json": run_store.detail(*legacy),
    }
    normal: dict[str, Any] = json.loads(json.dumps(values, allow_nan=False))
    return normal


def _bwf_write() -> list[Path]:
    """Rewrite every fixture file from the values above; the paths written."""
    _BWF_DIR.mkdir(parents=True, exist_ok=True)
    written = []
    for name, value in _bwf_values().items():
        path = _BWF_DIR / name
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written


def _bwf_file(name: str) -> Any:
    return json.loads((_BWF_DIR / name).read_text(encoding="utf-8"))


def test_the_fixture_files_are_exactly_the_six_named() -> None:
    """The run fixtures are exactly the six this file builds. The folder also holds the bench's
    other wire fixtures (SOLUSDEV-330 P2: `part_views.json`, with its own test), so only the
    `run_*` files are counted here."""
    assert set(_bwf_values()) == set(_BWF_FILES)
    assert sorted(path.name for path in _BWF_DIR.glob("run_*.json")) == sorted(_BWF_FILES)


@pytest.mark.parametrize("name", _BWF_FILES)
def test_each_fixture_equals_the_value_the_server_builds(name: str) -> None:
    assert _bwf_file(name) == _bwf_values()[name], (
        f"{name} is stale. Rewrite it: SOLUS_WRITE_FIXTURES=1 uv run --no-sync python "
        "tests/test_bench_wire_fixtures.py"
    )


@pytest.mark.parametrize("name", _BWF_FILES)
def test_each_fixture_loads_back_through_the_strict_models(name: str) -> None:
    value = _bwf_file(name)
    summaries = value["runs"] if "runs" in value else [value.get("summary", value)]
    for summary in summaries:
        assert RunRead.model_validate(summary).model_dump(mode="json") == summary
    if "manifest" in value:
        loaded = RunManifest.model_validate(value["manifest"])
        assert loaded.model_dump(mode="json") == value["manifest"]


def test_a_robot_summary_lists_the_parts_its_run_recorded() -> None:
    summary = _bwf_file("run_summary_robot.json")
    _, manifest = _bwf_robot_run()

    assert summary["subject"]["kind"] == "robot"
    assert summary["robot_id"] == summary["subject"]["root_id"] == str(_BWF_ROBOT)
    assert summary["subject"]["part_ids"] == [str(part.entity_id) for part in manifest.parts]
    assert summary["subject"]["part_ids"] == [str(_BWF_ELBOW), str(_BWF_WRIST)]
    assert (summary["session_id"], summary["session_ids"]) == (str(_bwf_id(48)), [str(_bwf_id(48))])
    assert (summary["baseline"], summary["pinned"]) == (True, False)


def test_a_part_summary_has_no_robot_and_lists_itself() -> None:
    summary = _bwf_file("run_summary_part.json")

    assert summary["robot_id"] is None
    assert summary["subject"] == {
        "kind": "part",
        "root_id": str(_BWF_BOARD),
        "part_ids": [str(_BWF_BOARD)],
        "source": "live",
    }
    assert summary["session_id"] == summary["session_ids"][0] and len(summary["session_ids"]) == 2


def test_a_part_detail_states_one_subject_and_no_robot_on_both_halves() -> None:
    detail = _bwf_file("run_detail_part.json")

    assert detail["summary"] == _bwf_file("run_summary_part.json")
    assert detail["summary"]["subject"] == detail["manifest"]["subject"]
    assert detail["summary"]["robot_id"] is None and detail["manifest"]["robot_id"] is None
    assert [part["entity_id"] for part in detail["manifest"]["parts"]] == [str(_BWF_BOARD)]


def test_a_part_detail_carries_a_since_boot_devices_clock_row_and_its_producer_times() -> None:
    """SOLUSDEV-330 P3: the part run's board was placed (since boot, stamped by the device), so
    its manifest carries the board's clock row (version 3 from P4). A state the clock can reach:
    its one segment starts at the first packet's seq; a packet before the wrap is placed at its
    producer time plus the segment's offset, one after it (its producer time fell back) plus the
    modulus as well; the row's offset is the segment's, refined since."""
    manifest = _bwf_file("run_detail_part.json")["manifest"]

    (row,) = manifest["clocks"]
    assert manifest["schema_version"] == 3
    assert (row["source"], row["device_id"]) == ("usb:LONE-BOARD-0001",) * 2
    assert (row["basis"], row["stamped_by"], row["method"]) == (
        "since_boot",
        "device",
        "arrival_min",
    )
    assert (row["modulus_us"], row["wraps"], row["resets"]) == (2**32, 1, 0)
    packets = manifest["packets"]
    (segment,) = row["segments"]
    assert segment == {"from_seq": packets[0]["seq"], "offset_us": _BWF_OFFSET_US}
    assert row["offset_us"] == _BWF_OFFSET_US + 180
    wraps, last = 0, None
    for packet in packets:
        placed = datetime.fromisoformat(packet["timestamp"])
        produced = datetime.fromisoformat(packet["producer_at"])
        assert produced - _BWF_BOOT < timedelta(microseconds=row["modulus_us"])
        wraps += last is not None and produced < last
        last = produced
        unwrapped = segment["offset_us"] + row["modulus_us"] * wraps
        assert placed - produced == timedelta(microseconds=unwrapped)
    assert wraps == row["wraps"]


def test_a_sim_detail_says_sim_session_on_both_halves() -> None:
    detail = _bwf_file("run_detail_sim.json")

    assert detail["summary"]["subject"]["source"] == "sim_session"
    assert detail["manifest"]["subject"]["source"] == "sim_session"
    assert detail["summary"]["origin"] == "sim"
    assert detail["manifest"]["sim"]["provider"] == "a simulator"
    assert sorted(detail["manifest"]["sim"]) == [
        "family",
        "model_sha256",
        "provider",
        "routine",
        "scene_ref",
        "version",
    ]


def test_a_legacy_detail_states_one_subject_on_both_halves() -> None:
    detail = _bwf_file("run_detail_legacy.json")

    assert detail["summary"]["subject"] == detail["manifest"]["subject"]
    assert detail["summary"]["subject"] == {
        "kind": "robot",
        "root_id": str(_BWF_ROBOT),
        "part_ids": [str(_BWF_ELBOW)],
        "source": "recording",
    }
    assert detail["summary"]["robot_id"] == detail["manifest"]["robot_id"] == str(_BWF_ROBOT)
    assert (detail["summary"]["session_id"], detail["summary"]["session_ids"]) == (None, [])
    assert detail["manifest"]["sim"] is None


def test_the_run_list_holds_every_kind_of_run_and_a_cursor() -> None:
    listing = _bwf_file("run_list.json")

    assert sorted(listing) == ["next_cursor", "runs"]
    assert [run["subject"]["kind"] for run in listing["runs"]] == [
        "robot",
        "part",
        "robot",
        "robot",
    ]
    assert [run["subject"]["source"] for run in listing["runs"]] == [
        "live",
        "live",
        "sim_session",
        "recording",
    ]
    assert listing["next_cursor"] == listing["runs"][-1]["id"]
    assert all("session_ids" in run and "baseline" in run for run in listing["runs"])


if __name__ == "__main__":
    if os.environ.get(_BWF_WRITE) != "1":
        raise SystemExit(f"set {_BWF_WRITE}=1 to rewrite the fixture files")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for written_path in _bwf_write():
        logging.getLogger("bench_wire_fixtures").info("wrote %s", written_path)
