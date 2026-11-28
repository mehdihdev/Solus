"""The robot's video says what it really streams (SOLUSDEV-330 P10 live proof, defects 1 and 2).

A raw image topic streams at its own size whatever size the laptop asked for (the encoder starts
at the first frame's size, within the caps); a source at the asked rate with a little jitter
loses no frame to the pace, a faster one is held to the asked rate; the counters line's `fps`
counts video units only (never stills) and carries the size really encoded; the reader
subscribes reliably when every publisher of the topic offers it (a large best-effort message is
lost whole when one fragment is). The children are the encoders suite's spies.
"""

from __future__ import annotations

import struct
import types
from pathlib import Path
from typing import Any, cast

from lb_stream_encoders_test import (
    _TENC_CAM,
    _tenc_h264,
    _tenc_jpeg,
    _tenc_part,
    _tenc_ready,
    _tenc_run,
    _TencClock,
    _TencLink,
    _TencProc,
    _TencSources,
    killed,
    spawned,
)
from livebench.stream.robot import encoders, ros_reader

__all__ = ["killed", "spawned"]  # the encoders suite's spies, as fixtures here
_VT_ASKED = {"c": 6, "topic": "/cam/image_raw", "width": 1280, "height": 720, "fps": 30}


def _vt_image_part(tmp_path: Path, fps: int = 30) -> tuple[Any, _TencSources, _TencLink]:
    sources = _TencSources()
    part, link = _tenc_part(tmp_path, sources), _TencLink()
    part.opened({"images": [{**_VT_ASKED, "fps": fps}]}, link, _tenc_run(tmp_path))
    return part, sources, link


def test_vt_a_raw_frame_of_another_size_than_asked_starts_the_encoder_at_its_own_size(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, sources, link = _vt_image_part(tmp_path)
    assert part.counters()["enc"][0]["width"] is None  # nothing is known before the first frame
    frame = bytes(32 * 16 * 3)
    sources.image_sinks[6](1, "bgr8", frame, (32, 16))
    (proc,) = spawned
    assert "width=32" in proc.argv and "height=16" in proc.argv
    assert "width=1280" not in proc.argv and proc.heard() == frame
    (load,) = part.counters()["enc"]
    assert (load["width"], load["height"]) == (32, 16) and link.drops["reader"] == 0
    part.unlink()


def test_vt_a_frame_of_another_size_than_the_encoder_started_at_is_dropped_and_counted(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, sources, link = _vt_image_part(tmp_path)
    clock = cast(_TencClock, part.clock)
    sources.image_sinks[6](1, "bgr8", bytes(32 * 16 * 3), (32, 16))
    clock.now += 0.1
    sources.image_sinks[6](2, "bgr8", bytes(16 * 16 * 3), (16, 16))
    assert link.drops["reader"] == 1 and len(spawned) == 1
    assert spawned[0].heard() == bytes(32 * 16 * 3)
    part.unlink()


def test_vt_a_frame_past_the_caps_ends_its_stream_with_size_and_starts_nothing(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, sources, _link = _vt_image_part(tmp_path)
    sources.image_sinks[6](1, "mono8", bytes(1300 * 16), (1300, 16))
    assert spawned == [] and part.streams[6].ended == "size"
    part.unlink()


def test_vt_an_odd_side_ends_an_h264_stream_with_size_before_any_child(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    """A 4:2:0 H.264 encoder refuses an odd side: the stream says `size`, never `died`."""
    for size in ((33, 16), (32, 17)):
        part, sources, _link = _vt_image_part(tmp_path / f"{size[0]}x{size[1]}")
        sources.image_sinks[6](1, "mono8", bytes(size[0] * size[1]), size)
        assert spawned == [] and part.streams[6].ended == "size", size
        part.unlink()


def test_vt_an_odd_side_is_taken_by_vp8(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, sources, _link = _vt_image_part(tmp_path)
    part.choice = part.streams[6].choice = encoders.EncoderChoice("vp8", "av", "libvpx", True)
    sources.image_sinks[6](1, "mono8", bytes(33 * 17), (33, 17))
    assert len(spawned) == 1 and "33x17" in spawned[0].argv and not part.streams[6].ended
    part.unlink()


def test_vt_an_image_topics_codec_states_the_level_of_the_largest_size_the_caps_allow(
    tmp_path: Path,
) -> None:
    """Its size is known only at its first frame: the level holds 1280 x 720 at the asked fps;
    a camera's is its asked size (the pipeline scales to it)."""
    sources = _TencSources()
    part, link = _tenc_part(tmp_path, sources), _TencLink()
    small = {"width": 320, "height": 240}
    images = [{**_VT_ASKED, **small, "fps": 30}, {**_VT_ASKED, **small, "c": 7, "fps": 60}]
    out = part.opened({"images": images}, link, _tenc_run(tmp_path))
    assert [v["codec"] for v in out["video"]] == ["avc1.42E01F", "avc1.42E020"]
    assert [(v["width"], v["height"]) for v in out["video"]] == [(320, 240)] * 2  # as asked
    part.unlink()


def test_vt_the_reader_route_passes_a_frame_of_any_size_with_its_size() -> None:
    fed: list[tuple[Any, ...]] = []
    link = types.SimpleNamespace(drops={"queue": 0, "budget": 0, "reader": 0})
    route = ros_reader.ReaderRoute(
        [], [dict(_VT_ASKED)], link, {6: lambda *a: fed.append(a)}, [], lambda: 100.0
    )
    pixels = bytes(range(256)) * 6  # 32 x 16 rgb8
    body = struct.pack(">HqIIB", 0, 7_000, 32, 16, 1) + pixels
    assert route.on_record(ros_reader.RECORD_IMAGE, body) is True
    assert fed == [(7_000, "rgb8", pixels, (32, 16))] and link.drops["reader"] == 0


def _vt_heard_frames(proc: _TencProc, size: int) -> int:
    return len(proc.heard()) // size


def test_vt_a_source_at_the_asked_rate_with_jitter_loses_no_frame_to_the_pace(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    """Two seconds at exactly the asked 30 a second, every fifth frame 30 ms late (it lands
    just before the next one, as frames do after a stall): at most one is decimated (the old
    deadline pace lost 12 of 60)."""
    part, sources, link = _vt_image_part(tmp_path)
    clock, frame, heard = cast(_TencClock, part.clock), bytes(16 * 16 * 3), 0
    start = clock.now
    for n in range(60):
        clock.now = start + n / 30 + (0.030 if n % 5 == 0 else 0.0)
        sources.image_sinks[6](n, "bgr8", frame, (16, 16))
        heard += _vt_heard_frames(spawned[0], len(frame))
    assert heard >= 59 and link.drops == {"queue": 0, "budget": 0, "reader": 0}
    part.unlink()


def test_vt_a_faster_source_is_held_to_the_asked_rate(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, sources, _link = _vt_image_part(tmp_path)
    clock, frame, heard = cast(_TencClock, part.clock), bytes(16 * 16 * 3), 0
    start = clock.now
    for n in range(240):  # four seconds at 60 a second
        clock.now = start + n / 60
        sources.image_sinks[6](n, "bgr8", frame, (16, 16))
        heard += _vt_heard_frames(spawned[0], len(frame))
    assert 4 * 30 - 1 <= heard <= 4 * 30 + 2
    part.unlink()


def test_vt_the_counters_fps_counts_video_units_never_stills(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    part, link = _tenc_part(tmp_path), _TencLink()
    part.opened({"cams": [{**_TENC_CAM, "c": 4}]}, link, _tenc_run(tmp_path))
    spawned[0].emit(_tenc_h264(6))
    for n in range(4):
        spawned[0].emit(_tenc_jpeg(n), still=True)
    _tenc_ready(part)
    _tenc_ready(part)
    stills = [u for u in link.units if u[2].startswith(b"\xff\xd8")]
    assert len(stills) == 4 and len(link.units) == 5 + 4
    cast(_TencClock, part.clock).now += 1.0
    (load,) = part.counters()["enc"]
    assert load["fps"] == 5.0 and (load["width"], load["height"]) == (640, 360)
    part.unlink()


# --- the reader's subscription matches its publishers' reliability ---------------------------


class _VtNode:
    def __init__(self, offers: list[str] | None) -> None:
        self.offers, self.made = offers, []  # type: list[str] | None, list[tuple[str, Any]]
        self.gots, self.destroyed = [], []  # type: list[tuple[Any, dict[str, Any]]], list[int]

    def get_publishers_info_by_topic(self, _topic: str) -> list[Any]:
        if self.offers is None:
            raise RuntimeError("no graph")
        return [types.SimpleNamespace(qos_profile=types.SimpleNamespace(reliability=r))
                for r in self.offers]  # fmt: skip

    def create_subscription(self, _cls: Any, topic: str, got: Any, qos: Any, **kw: Any) -> int:
        self.made.append((topic, qos))
        self.gots.append((got, kw))
        return len(self.made)

    def destroy_subscription(self, sub: int) -> bool:
        self.destroyed.append(sub)
        return True


def _vt_reader(offers: list[str] | None) -> tuple[Any, _VtNode, Any, Any]:
    ns: dict[str, Any] = {"__name__": "lb_reader_probe_vt"}
    exec(compile(ros_reader.READER_CODE, "<reader>", "exec"), ns)  # noqa: S102 - test only
    node = _VtNode(offers)
    best = types.SimpleNamespace(reliability="best_effort")
    sure = types.SimpleNamespace(reliability="reliable")
    return ns["_RrReader"](node, best, lambda _name: object, sure), node, best, sure


def test_vt_an_image_topic_whose_publishers_all_offer_reliable_is_read_reliably() -> None:
    reader, node, _best, sure = _vt_reader(["reliable", "reliable"])
    reader._image(0, "/image", "sensor_msgs/msg/Image")
    reader._raw(1, "/cloud", "sensor_msgs/msg/PointCloud2")
    assert node.made == [("/image", sure), ("/cloud", sure)]


def test_vt_a_best_effort_publisher_no_publisher_or_no_graph_keeps_best_effort() -> None:
    for offers in (["reliable", "best_effort"], [], None):
        reader, node, best, _sure = _vt_reader(offers)
        reader._image(0, "/image", "sensor_msgs/msg/Image")
        reader._raw(1, "/imu", "sensor_msgs/msg/Imu")
        assert node.made == [("/image", best), ("/imu", best)], offers


def test_vt_a_reliable_read_turns_best_effort_at_once_when_a_best_effort_publisher_joins() -> None:
    """A reliable reader never hears a best-effort publisher: the read must not go silent."""
    reader, node, best, sure = _vt_reader(["reliable"])
    reader._image(0, "/image", "sensor_msgs/msg/Image")
    reader._raw(1, "/cloud", "sensor_msgs/msg/PointCloud2")
    reader.requalify(10.0)
    assert node.made == [("/image", sure), ("/cloud", sure)] and node.destroyed == []
    node.offers = ["reliable", "best_effort"]  # a camera driver with sensor-data QoS starts
    reader.requalify(10.5)
    assert node.made[2:] == [("/image", best), ("/cloud", best)] and node.destroyed == [1, 2]
    assert node.gots[2] == (node.gots[0][0], {}) and node.gots[3] == (
        node.gots[1][0],
        {"raw": True},
    )
    reader.requalify(11.0)
    assert len(node.made) == 4  # settled: nothing is made again


def test_vt_a_best_effort_read_turns_reliable_only_after_a_stable_interval() -> None:
    reader, node, best, sure = _vt_reader(["best_effort"])
    reader._raw(0, "/cloud", "sensor_msgs/msg/PointCloud2")
    stable = reader.STABLE_S
    node.offers = ["reliable"]  # the best-effort publisher left
    reader.requalify(10.0)
    reader.requalify(10.0 + stable - 0.5)
    node.offers = ["reliable", "best_effort"]  # it came back: the interval starts again
    reader.requalify(10.0 + stable)
    node.offers = ["reliable"]
    reader.requalify(11.0 + stable)
    reader.requalify(11.0 + 2 * stable - 0.5)
    assert node.made == [("/cloud", best)] and node.destroyed == []
    reader.requalify(11.0 + 2 * stable)
    assert node.made == [("/cloud", best), ("/cloud", sure)] and node.destroyed == [1]


def test_vt_no_graph_or_no_publisher_moves_no_read() -> None:
    cases: tuple[list[str] | None, ...] = (None, [])
    for offers in cases:
        reader, node, _best, sure = _vt_reader(["reliable"])
        reader._raw(0, "/cloud", "sensor_msgs/msg/PointCloud2")
        node.offers = offers
        for at in (10.0, 100.0):
            reader.requalify(at)
        assert node.made == [("/cloud", sure)] and node.destroyed == [], offers
