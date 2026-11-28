"""The encoders keep the budget `open` agreed for each video channel (P10 review round 2, K34 (a)).

The bitrate cap sits right after the encoder's own name in its fixed branch, so a stream and its
stills fit the agreed bytes with a quarter spare; an H.264 pass-through unit, or a stream, past
the agreed budget is dropped on the robot and counted. The children are the encoders suite's
spies (no camera, no real encoder).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from lb_stream_encoders_test import (
    _TENC_CAM,
    AUD,
    GST_X264,
    IDR,
    PPS,
    SLICE,
    SPS,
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
from livebench.definitions import stream_encoders as defs
from livebench.stream.robot import encoders
from solus_api.livebench.robot_link import link_keys
from solus_api.livebench.robot_link.link_offer import OfferCamera, OfferPlan, choose_channels
from solus_api.livebench.robot_link.link_receive import LinkReceiver, ReceiveChannel
from solus_api.livebench.robot_link.link_wire import (
    DatagramSender,
    DatagramType,
    InnerHeader,
    fragment_unit,
)

__all__ = ["killed", "spawned"]  # the encoders suite's spies, as fixtures here
_TEB_LINK = bytes.fromhex("0102030405060708")
_TEB_KBPS = (1024 * 1024 - encoders.STILL_HZ * encoders.STILL_BYTES) * 6 // 1000  # 3/4 of 8 bits
_TEB_CAPS = [
    (encoders.EncoderChoice("hardware", "gst", defs.HARDWARE_H264[0], True),
     [f"bitrate={_TEB_KBPS * 1000}"]),
    (GST_X264, [f"bitrate={_TEB_KBPS}", "vbv-buf-capacity=500"]),
    (encoders.EncoderChoice("x264", "av", "libx264", True),
     ["-maxrate", f"{_TEB_KBPS}k", "-bufsize", f"{_TEB_KBPS // 2}k"]),
    (encoders.EncoderChoice("vp8", "av", "libvpx", True),
     ["-maxrate", f"{_TEB_KBPS}k", "-bufsize", f"{_TEB_KBPS // 2}k"]),
]  # fmt: skip


@pytest.mark.parametrize(("choice", "cap"), _TEB_CAPS, ids=[c[0].name for c in _TEB_CAPS])
def test_the_agreed_bytes_cap_each_encoders_bitrate_right_after_its_name(
    choice: encoders.EncoderChoice, cap: list[str]
) -> None:
    """K34 (a): a stream and its five stills a second fit the agreed bytes with a quarter spare;
    with no agreed bytes the branch is the definitions' own (the golden argv)."""
    capped = encoders.encoder_tail(choice, {**_TENC_CAM, "bytes_per_s": 1024 * 1024}, None, 3)
    at = capped.index(choice.name) + 1
    assert capped[at : at + len(cap)] == cap
    plain = encoders.encoder_tail(choice, _TENC_CAM, None, 3)
    assert capped[:at] + capped[at + len(cap) :] == plain
    assert _TEB_KBPS * 1000 // 8 + encoders.STILL_HZ * encoders.STILL_BYTES <= 0.85 * (1 << 20)


@pytest.mark.parametrize("agreed", [0, "1048576", 6 * 1024 * 1024 + 1])
def test_agreed_bytes_outside_their_grammar_refuse_the_pipeline(agreed: Any) -> None:
    with pytest.raises(encoders.EncoderRefusedError, match="bytes"):
        encoders.encoder_tail(GST_X264, {**_TENC_CAM, "bytes_per_s": agreed}, None, 3)


class _TebTimedLink(_TencLink):
    def __init__(self, clock: _TencClock) -> None:
        super().__init__()
        self.clock = clock
        self.at: list[float] = []

    def send_unit(
        self, channel: int, seq: int, producer_us: int, unit: bytes, flags: int = 0
    ) -> bool:
        self.at.append(self.clock.now)
        return super().send_unit(channel, seq, producer_us, unit, flags)


def _teb_offered_camera() -> tuple[dict[str, Any], ReceiveChannel]:
    """A camera's `open` item and receive channel, as the laptop's offer makes them."""
    cam = OfferCamera("/dev/video0", uuid.uuid4(), "cam-front")
    choice = choose_channels(OfferPlan("ssh:" + "A" * 43, 64, cameras=(cam,)), {})
    (ask,) = choice.ask.cams
    return ask.model_dump(), choice.receive[ask.c]


def test_video_at_the_capped_bitrate_plus_five_stills_a_second_is_never_dropped(
    spawned: list[_TencProc], killed: list[tuple[int, int]], tmp_path: Path
) -> None:
    """K34 (a), end to end: the robot keeps it whole, and the laptop's receiver built as the
    offer builds it releases every unit and never ends the link."""
    item, spec = _teb_offered_camera()
    assert item["bytes_per_s"] == spec.bytes_per_s  # the robot caps to what the laptop judges
    stream = _TEB_KBPS * 1000 // 8 + encoders.STILL_HZ * encoders.STILL_BYTES
    assert stream <= 0.85 * item["bytes_per_s"]  # within the budget itself, slack unused
    part, clock = _tenc_part(tmp_path), _TencClock()
    part.clock, link = clock, _TebTimedLink(clock)
    part.opened({"cams": [item]}, link, _tenc_run(tmp_path))
    frame, still = _TEB_KBPS * 1000 // 8 // 30, encoders.STILL_BYTES
    for n in range(6 * 30):  # six seconds at 30 fps, a key unit a second, five stills a second
        body = SPS + PPS + IDR if n % 30 == 0 else SLICE
        spawned[0].emit(AUD + body + b"\x07" * (frame - len(AUD + body)))
        if n % 6 == 0:
            spawned[0].emit(b"\xff\xd8" + b"\x01" * (still - 4) + b"\xff\xd9", still=True)
        _tenc_ready(part)
        clock.now += 1 / 30
    assert link.drops == {"queue": 0, "budget": 0, "reader": 0} and len(link.units) >= 200
    keys = link_keys.derive_link_keys(bytes(32), _TEB_LINK, bytes(32))
    receiver = LinkReceiver(_TEB_LINK, keys, {item["c"]: spec}, 99.0)
    robot, released = DatagramSender(link_keys.LinkDirection.R2L, _TEB_LINK, keys), 0
    for (channel, seq, unit, flags), at in zip(link.units, link.at, strict=True):
        parts = fragment_unit(unit)
        for index, piece in enumerate(parts):
            inner = InnerHeader(channel, seq, 0, index, len(parts), flags)
            datagram = robot.datagram(DatagramType.DATA, inner, piece)
            released += len(receiver.feed(datagram, "udp", at))
    assert receiver.ended is None and receiver.counters.dropped == 0
    assert released == len(link.units)
    part.unlink()


def test_a_pass_through_stream_over_its_budget_is_dropped_on_the_robot_and_counted(
    spawned: list[_TencProc], tmp_path: Path
) -> None:
    """K34 (a): an H.264 pass-through unit past the agreed bytes, or a stream past them, is
    dropped and counted in `drops.budget` (the deltas then wait for a key unit); never an end."""
    sources = _TencSources()
    part, link = _tenc_part(tmp_path, sources), _TencLink()
    image = {"c": 6, "topic": "/cam/h264", "width": 64, "height": 48, "fps": 30,
             "units_per_s": 65, "bytes_per_s": 10_000}  # fmt: skip
    part.opened({"images": [image]}, link, _tenc_run(tmp_path))
    sink = sources.image_sinks[6]
    key, delta = AUD + SPS + PPS + IDR, AUD + SLICE
    sink(1, "h264", key + b"\x07" * 12_000 + delta)  # a key unit past a second of bytes
    sink(2, "h264", delta + key)
    assert link.drops["budget"] == 1 and link.drops["queue"] == 2 and link.units == []
    sink(3, "h264", (b"\x07" * 3_000 + delta) * 4 + key)  # the key unit fits, then 3 KB deltas
    assert link.drops["budget"] >= 1 + 1 and part.streams[6].ended is None
    assert sum(len(u[2]) for u in link.units) <= 10_000
    part.unlink()
