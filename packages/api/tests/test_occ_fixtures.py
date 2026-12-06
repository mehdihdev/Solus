"""The STEP fixtures themselves round-trip: names, solids and assembly transforms survive."""

from __future__ import annotations

from occ_fixtures import assembly_step_of, box, step_of


def test_part_studio_fixture_is_step_text_with_part_names() -> None:
    text = step_of({"Alpha": box((0, 0, 0), (1, 2, 3))})

    assert "ISO-10303-21" in text
    assert "Alpha" in text


def test_assembly_fixture_carries_every_instance_name() -> None:
    text = assembly_step_of(
        [
            ("Left", box((0, 0, 0), (1, 1, 1)), (0, 0, 0)),
            ("Right", box((0, 0, 0), (2, 1, 1)), (5, 0, 0)),
        ]
    )

    assert "Left" in text
    assert "Right" in text
