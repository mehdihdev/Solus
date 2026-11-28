from datetime import UTC, datetime, timedelta

from livebench.anomaly.session import SessionObservers
from solus_api.graph.packet import TelemetryPacket


def packet(
    n: int, value: float = 1, *, device: str = "d", unit: str = "rad", seq: int | None = None
) -> TelemetryPacket:
    return TelemetryPacket(
        device_id=device,
        timestamp=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=n),
        values={"q": value},
        units={"q": unit},
        seq=seq,
    )


def baseline(observer: SessionObservers, device: str = "d") -> None:
    for n in range(50):
        assert observer.add(packet(n, device=device)) == []


def test_emits_existing_change_point_after_warmup_and_relearns() -> None:
    observer = SessionObservers()
    baseline(observer)
    events = observer.add(packet(50, 5))
    assert len(events) == 1
    assert events[0]["kind"] == "change_point"
    assert events[0]["device_id"] == "d"
    assert events[0]["detail"]["baseline_mean"] == 1
    assert observer.add(packet(51, 5)) == []


def test_devices_sessions_and_units_never_share_baselines() -> None:
    observer = SessionObservers()
    baseline(observer)
    assert observer.add(packet(50, 5, device="other")) == []
    assert SessionObservers().add(packet(50, 5)) == []
    assert observer.add(packet(50, 5, unit="deg")) == []


def test_duplicate_reordered_packets_do_not_change_baseline() -> None:
    observer = SessionObservers()
    for n in range(50):
        observer.add(packet(n, seq=n))
    assert observer.add(packet(51, 999, seq=48)) == []
    assert len(observer.add(packet(52, 5, seq=50))) == 1
    fresh = SessionObservers()
    baseline(fresh)
    assert fresh.add(packet(10, 999)) == []


def test_forget_starts_a_devices_signals_again_and_leaves_the_others() -> None:
    """SOLUSDEV-330 P3: a device whose producer restarted (its seq back to 0) is forgotten, so
    its next packet is observed, not dropped as out of order, and its CUSUM learns again. The
    new baseline (5) differs from the old one (1), so a kept state cannot pass."""
    observer = SessionObservers()
    for n in range(50):
        observer.add(packet(n, seq=n))
        observer.add(packet(n, device="other", seq=n))
    assert observer.add(packet(50, 5, seq=3)) == []  # dropped: behind seq 49
    observer.forget("d")
    observer.forget("never-seen")  # a no-op
    for n in range(50):  # a fresh warm-up on 5
        assert observer.add(packet(60 + n, 5, seq=n)) == []
    assert observer.add(packet(110, 5, seq=50)) == []  # 5 is the new baseline: no change
    (event,) = observer.add(packet(111, 1, seq=51))  # observed again: a change point
    assert (event["kind"], event["detail"]["baseline_mean"]) == ("change_point", 5)
    assert observer.add(packet(112, 999, seq=3)) == []  # behind seq 51 again: dropped
    other = observer.add(packet(50, 5, device="other", seq=50))
    assert len(other) == 1 and other[0]["device_id"] == "other"  # its baseline was kept


def test_memory_is_bounded_and_numeric_extremes_do_not_break_ingest() -> None:
    observer = SessionObservers(max_signals=1)
    baseline(observer)
    for n in range(60):
        assert observer.add(packet(n, 5, device="other")) == []
    assert len(observer.add(packet(60, 5))) == 1
    extreme = SessionObservers()
    for n in range(100):
        assert extreme.add(packet(n, 1e308 if n % 2 else -1e308)) == []
