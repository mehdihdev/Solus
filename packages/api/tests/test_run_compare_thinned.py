"""SOLUSDEV-330 P4-08: comparing runs whose sample was thinned (spec 1.9, `analysis._series`).

A run over the manifest's budget keeps one sample a cell (`sample_cell_ms`). Two runs line up on
the larger of their two cells, on the grid the recorder thinned on (from each run's own
`started_at`, a slot's first sample kept); two runs under the budget (cell 0) line up on the
exact millisecond from each run's first sample, as before P4."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from solus_api.graph.packet import TelemetryPacket
from solus_api.livebench.runs.analysis import compare
from solus_api.livebench.runs.models import PartEvidence, RunManifest, RunSubject

_TCT_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TCT_ROBOT = uuid.UUID("00000000-0000-4000-8000-000000000310")
_TCT_PART = uuid.UUID("00000000-0000-4000-8000-000000000311")
_TCT_DEVICE = "usb:BOARD-0001"
_TCT_CELL = 1280


def _tct_run(cell: int, samples: Sequence[tuple[int, float]]) -> RunManifest:
    """A run of one part's `current` at each (ms after `started_at`, value)."""
    packets = [
        TelemetryPacket(
            device_id=_TCT_DEVICE,
            timestamp=_TCT_START + timedelta(milliseconds=at),
            values={"current": value},
            units={"current": "A"},
        )
        for at, value in samples
    ]
    part = PartEvidence(entity_id=_TCT_PART, name="servo A", device_id=_TCT_DEVICE)
    return RunManifest(
        subject=RunSubject(kind="robot", root_id=_TCT_ROBOT),
        robot_id=_TCT_ROBOT,
        started_at=_TCT_START,
        packets=packets,
        parts=[part],
        sample_cell_ms=cell,
    )


def _tct_divergence(result: dict[str, Any]) -> dict[str, Any] | None:
    found = [row for row in result["divergences"] if row["device_id"] == _TCT_DEVICE]
    return found[0] if found else None


def test_two_thinned_runs_align_on_their_cell_and_find_a_divergence() -> None:
    # one sample a cell, kept at another moment of the cell in each run
    before = _tct_run(_TCT_CELL, [(n * _TCT_CELL, 1.0) for n in range(8)])
    after = _tct_run(_TCT_CELL, [(0, 1.0), *((n * _TCT_CELL + 300, 1.0) for n in range(1, 8))])
    diverged = _tct_run(_TCT_CELL, [(0, 1.0), *((n * _TCT_CELL + 300, 1.5) for n in range(1, 8))])

    same, moved = compare(before, after), compare(before, diverged)

    assert _tct_divergence(same) is None and same["insufficient"] == []
    found = _tct_divergence(moved)
    assert found is not None
    assert (found["aligned_samples"], found["max_difference"]) == (8, 0.5)


def test_a_thinned_run_against_an_unthinned_one_snaps_to_the_coarser_cell() -> None:
    thinned = _tct_run(_TCT_CELL, [(n * _TCT_CELL, 2.0) for n in range(4)])
    # every 10 ms, 3 ms off the thinned run's moments: no millisecond but the first is shared
    times = [0, *(n * 10 + 3 for n in range(1, 512))]
    every = _tct_run(0, [(at, 2.0) for at in times])
    raised = _tct_run(0, [(at, 2.0 if at < 2 * _TCT_CELL else 2.25) for at in times])

    same, moved = compare(thinned, every), compare(every, raised)

    assert same["insufficient"] == [] and _tct_divergence(same) is None
    # two unthinned runs: exact milliseconds, one aligned sample per packet
    found = _tct_divergence(moved)
    assert found is not None and found["aligned_samples"] == 512
    snapped = _tct_divergence(compare(thinned, raised))
    assert snapped is not None
    assert (snapped["aligned_samples"], snapped["max_difference"]) == (4, 0.25)


def _tct_ramp(cell: int, moments: Sequence[int]) -> RunManifest:
    """A ramp, `current` = the ms after `started_at` / 1000, sampled at each moment."""
    return _tct_run(cell, [(at, at / 1000) for at in moments])


#: Two runs' jitter past each cell's start (S1/S2 keep the first packet of a cell), below and
#: above each first packet's own.
_TCT_JITTER_A = (5, 2, 9, 0, 7, 3, 1, 8)
_TCT_JITTER_B = (1, 6, 0, 9, 2, 8, 5, 4)


def test_two_thinned_recordings_of_one_motion_compare_equal_on_the_recorders_grid() -> None:
    """Review round 1 (S4.2): each sample is slotted on the thinning grid from the run's own
    `started_at`, so a kept packet a few ms early in its cell never lands one cell back."""
    a = _tct_ramp(_TCT_CELL, [n * _TCT_CELL + eps for n, eps in enumerate(_TCT_JITTER_A)])
    b = _tct_ramp(_TCT_CELL, [n * _TCT_CELL + eps for n, eps in enumerate(_TCT_JITTER_B)])

    result = compare(a, b)

    assert result["insufficient"] == []
    found = _tct_divergence(result)
    assert found is None or found["max_difference"] < 0.01, found


def test_an_unthinned_run_pairs_its_first_sample_of_each_cell_with_the_thinned_one() -> None:
    thinned = _tct_ramp(_TCT_CELL, [n * _TCT_CELL + eps for n, eps in enumerate(_TCT_JITTER_A)])
    every = _tct_ramp(0, [3 + 10 * n for n in range(len(_TCT_JITTER_A) * _TCT_CELL // 10)])

    result = compare(thinned, every)

    # P4 review round 2 (T2.7): the samples line up, so the channel is compared, never set
    # aside as insufficient, and the small jitter shows as a divergence of every cell
    assert result["insufficient"] == []
    found = _tct_divergence(result)
    assert found is not None and found["aligned_samples"] == len(_TCT_JITTER_A) > 0
    assert found["max_difference"] < 0.01, found


def test_two_runs_under_the_budget_compare_on_the_exact_millisecond_as_before() -> None:
    before = _tct_run(0, [(n * 100, 1.0) for n in range(5)])
    # 5 ms off after the first sample, with other values: only the first sample lines up
    shifted = _tct_run(0, [(0, 1.0), *((n * 100 + 5, 3.0) for n in range(1, 5))])
    moved = _tct_run(0, [(0, 1.0), *((n * 100, 3.0) for n in range(1, 5))])

    assert _tct_divergence(compare(before, shifted)) is None
    found = _tct_divergence(compare(before, moved))
    assert found is not None and (found["aligned_samples"], found["max_difference"]) == (5, 2.0)
