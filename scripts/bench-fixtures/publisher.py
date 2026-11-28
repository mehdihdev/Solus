"""The bench fixture publisher (SOLUSDEV-330 P6-10): 12 s of small, known data on eight topics.

Run only by `record_bags.sh`, through `rosenv.sh` (ROS 2 jazzy's own `python3` and rclpy, a
private domain on localhost). It waits until every topic has a subscriber (the recorder), then
publishes on a fixed 100 Hz timetable:

- `/imu/data` (Imu) every tick; `/joint_states` (JointState) every 2nd tick, three joints
  (`wheel_left_joint`, `wheel_right_joint`, `arm`), `arm`'s position sweeping 0 to 1.5 rad so a
  limit of 1.0 rad is passed in the recording's second half;
- `/scan` (LaserScan, 360 ranges), `/battery/voltage` (Float64) and `/cmd_vel` (Twist) every
  10th tick; `/diagnostics` (DiagnosticArray) every 100th;
- `/camera/image_raw` (Image, rgb8 48 x 36) and `/camera/image/compressed` (CompressedImage,
  JPEG of the same frame) at 5 Hz: frames 0-19 (4 s) moving, 20-39 (4 s) frozen (identical
  bytes), 40-59 (4 s) dark (mean under 2 %, consecutive frames differing).

The counts it published are logged at the end (ROS's logger, under the recipe's temp dir).
"""

import io
import math
import sys
import time
from dataclasses import dataclass, field
from typing import Any

import rclpy  # type: ignore[import-not-found]
from diagnostic_msgs.msg import (  # type: ignore[import-not-found]
    DiagnosticArray,
    DiagnosticStatus,
    KeyValue,
)
from geometry_msgs.msg import Twist  # type: ignore[import-not-found]
from PIL import Image as PILImage
from sensor_msgs.msg import (  # type: ignore[import-not-found]
    CompressedImage,
    Image,
    Imu,
    JointState,
    LaserScan,
)
from std_msgs.msg import Float64  # type: ignore[import-not-found]

WIDTH, HEIGHT = 48, 36
STRETCH_FRAMES = 20  # frames a stretch at 5 Hz: 4 s
DURATION_S = 12.0
TICK_S = 0.01  # the 100 Hz base tick
JOINTS = ["wheel_left_joint", "wheel_right_joint", "arm"]
JOINT_MESSAGES = 600  # every 2nd tick over 12 s
ARM_SWEEP_RAD = 1.5
SCAN_POINTS = 360
JPEG_QUALITY = 80
SUBSCRIBER_WAIT_S = 20.0
MATCH_SETTLE_S = 1.0
DRAIN_S = 0.5
QUEUE_DEPTH = 10


def frame_bytes(i: int) -> bytes:
    """Frame `i`'s rgb8 bytes: moving, then frozen, then dark (see the module docstring)."""
    if i < STRETCH_FRAMES:  # moving: a gradient shifted 4 px a frame
        return bytes(
            v
            for y in range(HEIGHT)
            for x in range(WIDTH)
            for v in (((x + 4 * i) * 5) % 256, (y * 7) % 256, ((x + y + 4 * i) * 3) % 256)
        )
    if i < 2 * STRETCH_FRAMES:  # frozen: one frame, the same bytes every time
        return bytes(
            v
            for y in range(HEIGHT)
            for x in range(WIDTH)
            for v in (200, (x * 5) % 256, (y * 7) % 256)
        )
    # dark: values 0..4 shifting a frame, mean about 2 of 255 (0.8 %), never two frames alike
    return bytes(
        ((x + y + c + i) % 5) for y in range(HEIGHT) for x in range(WIDTH) for c in range(3)
    )


@dataclass
class FixturePublisher:
    """The node and its eight publishers (composition: rclpy is untyped for this checker)."""

    node: Any
    publishers: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, kind: Any, topic: str) -> None:
        self.publishers[topic] = self.node.create_publisher(kind, topic, QUEUE_DEPTH)
        self.counts[topic] = 0

    def publish(self, topic: str, msg: Any) -> None:
        self.publishers[topic].publish(msg)
        self.counts[topic] += 1

    def stamp(self, msg: Any, frame: str) -> Any:
        msg.header.stamp = self.node.get_clock().now().to_msg()
        msg.header.frame_id = frame
        return msg


TOPICS: tuple[tuple[Any, str], ...] = (
    (Image, "/camera/image_raw"),
    (CompressedImage, "/camera/image/compressed"),
    (LaserScan, "/scan"),
    (JointState, "/joint_states"),
    (Imu, "/imu/data"),
    (Float64, "/battery/voltage"),
    (Twist, "/cmd_vel"),
    (DiagnosticArray, "/diagnostics"),
)


def publish_images(fp: FixturePublisher, i: int) -> None:
    data = frame_bytes(i)
    raw = fp.stamp(Image(), "camera_optical")
    raw.height, raw.width, raw.encoding, raw.is_bigendian, raw.step = (
        HEIGHT,
        WIDTH,
        "rgb8",
        0,
        WIDTH * 3,
    )
    raw.data = data
    fp.publish("/camera/image_raw", raw)
    buf = io.BytesIO()
    PILImage.frombytes("RGB", (WIDTH, HEIGHT), data).save(buf, format="JPEG", quality=JPEG_QUALITY)
    jpeg = fp.stamp(CompressedImage(), "camera_optical")
    jpeg.format = "jpeg"
    jpeg.data = buf.getvalue()
    fp.publish("/camera/image/compressed", jpeg)


def publish_scan(fp: FixturePublisher, k: int) -> None:
    m = fp.stamp(LaserScan(), "laser")
    m.angle_min, m.angle_increment = -math.pi, 2 * math.pi / SCAN_POINTS
    m.angle_max = m.angle_min + (SCAN_POINTS - 1) * m.angle_increment
    m.time_increment, m.scan_time, m.range_min, m.range_max = 0.1 / SCAN_POINTS, 0.1, 0.12, 12.0
    m.ranges = [1.0 + 0.01 * j + 0.1 * k for j in range(SCAN_POINTS)]
    m.intensities = [float(j % 100) for j in range(SCAN_POINTS)]
    fp.publish("/scan", m)


def publish_joints(fp: FixturePublisher, k: int) -> None:
    m = fp.stamp(JointState(), "")
    m.name = JOINTS
    arm = ARM_SWEEP_RAD * k / (JOINT_MESSAGES - 1)
    m.position = [0.5 + 0.001 * k, -0.25 - 0.001 * k, arm]
    m.velocity = [0.1, -0.1, ARM_SWEEP_RAD / DURATION_S]
    m.effort = [1.5, 1.25, 0.75]
    fp.publish("/joint_states", m)


def publish_imu(fp: FixturePublisher, tick: int) -> None:
    m = fp.stamp(Imu(), "imu_link")
    m.orientation.w = 1.0
    m.orientation_covariance = [0.01, 0.0, 0.0, 0.0, 0.01, 0.0, 0.0, 0.0, 0.01]
    m.angular_velocity.z = 0.01 * tick
    m.linear_acceleration.z = 9.81
    fp.publish("/imu/data", m)


def publish_slow(fp: FixturePublisher, k: int) -> None:
    """The 10 Hz topics: the scan, the battery voltage and the velocity command."""
    publish_scan(fp, k)
    fp.publish("/battery/voltage", Float64(data=12.6 - 0.01 * k))
    twist = Twist()
    twist.linear.x, twist.angular.z = 0.2, 0.1 * (k % 3)
    fp.publish("/cmd_vel", twist)


def publish_diagnostics(fp: FixturePublisher, k: int) -> None:
    a = fp.stamp(DiagnosticArray(), "")
    ok = DiagnosticStatus(
        level=DiagnosticStatus.OK, name="battery", message="ok", hardware_id="bms0"
    )
    ok.values = [KeyValue(key="voltage", value="12.6"), KeyValue(key="tick", value=str(k))]
    warn = DiagnosticStatus(
        level=DiagnosticStatus.WARN, name="motor_left", message="hot", hardware_id="m1"
    )
    warn.values = [KeyValue(key="temp_c", value="71")]
    a.status = [ok, warn]
    fp.publish("/diagnostics", a)


def publish_tick(fp: FixturePublisher, tick: int) -> None:
    publish_imu(fp, tick)
    if tick % 2 == 0:
        publish_joints(fp, tick // 2)
    if tick % 10 == 0:
        publish_slow(fp, tick // 10)
    if tick % 20 == 0 and tick // 20 < 3 * STRETCH_FRAMES:
        publish_images(fp, tick // 20)
    if tick % 100 == 0:
        publish_diagnostics(fp, tick // 100)


def wait_for_subscribers(fp: FixturePublisher) -> bool:
    deadline = time.monotonic() + SUBSCRIBER_WAIT_S
    while any(p.get_subscription_count() == 0 for p in fp.publishers.values()):
        if time.monotonic() > deadline:
            return False
        rclpy.spin_once(fp.node, timeout_sec=0.1)
    time.sleep(MATCH_SETTLE_S)  # let the recorder's subscriptions finish matching
    return True


def run_timetable(fp: FixturePublisher) -> None:
    start = time.monotonic()
    ticks = round(DURATION_S / TICK_S)
    for tick in range(ticks):
        delay = start + tick * TICK_S - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        publish_tick(fp, tick)
    time.sleep(DRAIN_S)


def main() -> int:
    rclpy.init()
    fp = FixturePublisher(rclpy.create_node("bench_fixture_publisher"))
    for kind, topic in TOPICS:
        fp.add(kind, topic)
    log = fp.node.get_logger()
    if not wait_for_subscribers(fp):
        log.error(f"no subscriber on every topic within {SUBSCRIBER_WAIT_S:.0f} s")
        return 2
    run_timetable(fp)
    log.info(f"published {sorted(fp.counts.items())}")
    fp.node.destroy_node()
    rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
