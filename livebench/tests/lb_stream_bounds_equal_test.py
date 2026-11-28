"""The bounds the robot repeats as literals equal the laptop's (spec 1.2; P10 review, round 1).

The streamer runs on the robot's own Python with no import from the API, so it repeats the
bounds it enforces. This test imports both sides (the livebench tests already import
`solus_api.livebench.robot_link.link_types`) and holds every repeated value equal, so an edit to
either side alone goes red.
"""

from __future__ import annotations

from typing import Any

import pytest
from livebench.stream.robot import encoders, link, recorder, recordings, ros_reader, streamer
from solus_api.livebench.robot_link import link_types as lt

_BE_PAIRS: list[tuple[str, Any, Any]] = [
    ("recorder.ROBOT_RUN_CAP", recorder.ROBOT_RUN_CAP, lt.ROBOT_RUN_CAP),
    ("recorder.ROBOT_TOTAL_CAP", recorder.ROBOT_TOTAL_CAP, lt.ROBOT_TOTAL_CAP),
    ("recorder.ROBOT_FREE_FLOOR", recorder.ROBOT_FREE_FLOOR, lt.ROBOT_FREE_FLOOR),
    ("recorder.ROBOT_SEGMENT_BYTES", recorder.ROBOT_SEGMENT_BYTES, lt.ROBOT_SEGMENT_BYTES),
    ("recordings.REC_READ_MAX", recordings.REC_READ_MAX, lt.REC_READ_MAX),
    ("recordings.LEFTOVERS_MAX", recordings.LEFTOVERS_MAX, lt.LEFTOVERS_MAX),
    ("recordings.ROBOT_SEGMENTS", recordings.ROBOT_SEGMENTS, lt.ROBOT_SEGMENTS),
    ("recordings.ROBOT_SEGMENT_MAX", recordings.ROBOT_SEGMENT_MAX, lt.ROBOT_SEGMENT_MAX),
    ("streamer.HEARTBEAT_LOST_S", streamer.HEARTBEAT_LOST_S, lt.HEARTBEAT_LOST_S),
    ("link.SSH_QUEUE_BYTES", link.SSH_QUEUE_BYTES, lt.SSH_QUEUE_BYTES),
    ("link.ROBOT_UDP_QUIET_S", link.ROBOT_UDP_QUIET_S, lt.ROBOT_UDP_QUIET_S),
    ("ros_reader.READER_RECORD_MAX", ros_reader.READER_RECORD_MAX, lt.READER_RECORD_MAX),
    ("ros_reader.IMAGE_RAW_MAX", ros_reader.IMAGE_RAW_MAX, lt.IMAGE_RAW_MAX),
    ("ros_reader.DEFINITION_MAX_BYTES", ros_reader.DEFINITION_MAX_BYTES, lt.DEFINITION_MAX_BYTES),
    ("ros_reader.OFFERED_MAX", ros_reader.OFFERED_MAX, lt.OFFERED_MAX),
    ("encoders.STILL_HZ", encoders.STILL_HZ, lt.STILL_HZ),
    ("encoders.STILL_MAX_SIDE", encoders.STILL_MAX_SIDE, lt.STILL_MAX_SIDE),
    ("encoders.CAMERAS_MAX", encoders.CAMERAS_MAX, lt.HELLO_CAMS_MAX),
    ("encoders.CPU_PCT_MAX", encoders.CPU_PCT_MAX, lt.ENCODER_CPU_PCT_MAX),
    (
        "streamer._ST_RATES",
        streamer._ST_RATES,
        {
            "numbers": lt.NUMBERS_MAX_HZ,
            "video": lt.VIDEO_FPS_MAX,
            "scan": lt.SCAN_MAX_HZ,
            "points": lt.POINTS_MAX_HZ,
        },
    ),
]


@pytest.mark.parametrize(("name", "robot", "laptop"), _BE_PAIRS, ids=[p[0] for p in _BE_PAIRS])
def test_each_bound_the_robot_repeats_equals_the_laptops(
    name: str, robot: Any, laptop: Any
) -> None:
    assert robot == laptop, name


def test_a_changed_literal_goes_red(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison is by value: one literal moved by one is caught."""
    monkeypatch.setattr(recordings, "REC_READ_MAX", recordings.REC_READ_MAX + 1)
    assert recordings.REC_READ_MAX != lt.REC_READ_MAX
