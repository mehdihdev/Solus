"""SOLUSDEV-330 P1-15: what changed between two recorded runs, from their snapshots alone
(livebench/runs/run_changes.py, docs/api/bench-tools.md §7).

`snapshot_changes(before, after)` is pure: two manifests in, one JSON-ready answer out. It reports
only what both runs recorded. A field with no snapshot on both sides is never changed and never
unchanged: it is `not_recorded`, grouped by field (SOLUSDEV-330 P4), every revision field and
`swapped parts` always listed."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from solus_api.livebench.runs.models import PartEvidence, RevisionSnapshot, RunManifest
from solus_api.livebench.runs.run_changes import CHANGE_CAP, UNIT_IDENTITY, snapshot_changes

_RC_START = datetime(2026, 11, 5, 9, 0, tzinfo=UTC)
_RC_ROBOT = uuid.UUID("00000000-0000-4000-8000-000000000100")


def _rc_part(entity_id: uuid.UUID, name: str = "elbow", **fields: Any) -> PartEvidence:
    return PartEvidence.model_validate(
        {"entity_id": entity_id, "name": name, "device_id": f"arm/{name}", **fields}
    )


def _rc_config(entity_id: uuid.UUID, version: str | None) -> RevisionSnapshot:
    return RevisionSnapshot(
        entity_id=entity_id,
        kind="hardware_config",
        name="Accepted hardware configuration",
        revision=version,
        data="{}",
    )


def _rc_entity(
    entity_id: uuid.UUID, revision: str | None, data: dict[str, Any] | None, name: str = "elbow"
) -> RevisionSnapshot:
    return RevisionSnapshot(
        entity_id=entity_id,
        kind="part",
        name=name,
        revision=revision,
        data=None if data is None else json.dumps(data),
    )


def _rc_run(
    parts: list[PartEvidence] | None = None, snapshots: list[RevisionSnapshot] | None = None
) -> RunManifest:
    return RunManifest(
        robot_id=_RC_ROBOT,
        started_at=_RC_START,
        parts=parts or [],
        snapshots=snapshots or [],
    )


def _rc_groups(changes: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """`not_recorded`'s groups, by their field words."""
    return {group["what"]: group for group in changes["not_recorded"]["items"]}


def test_a_config_version_change_is_listed_per_entity() -> None:
    elbow, wrist = uuid.uuid4(), uuid.uuid4()
    before = _rc_run(snapshots=[_rc_config(elbow, "3"), _rc_config(wrist, "1")])
    after = _rc_run(snapshots=[_rc_config(elbow, "4"), _rc_config(wrist, "1")])

    changes = snapshot_changes(before, after)

    assert changes["config_versions"] == {
        "items": [
            {
                "entity_id": str(elbow),
                "name": "Accepted hardware configuration",
                "before": "3",
                "after": "4",
            }
        ],
        "more": 0,
    }
    assert changes["unchanged"]["config_versions"] == 1


def test_an_entity_revision_change_names_only_the_data_keys_that_changed() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(snapshots=[_rc_entity(elbow, "7", {"mass": 1, "gear": 3, "old": True})])
    after = _rc_run(snapshots=[_rc_entity(elbow, "8", {"mass": 2, "gear": 3, "new": "x"})])

    (item,) = snapshot_changes(before, after)["entity_revisions"]["items"]

    assert (item["entity_id"], item["kind"], item["before"], item["after"]) == (
        str(elbow),
        "part",
        "7",
        "8",
    )
    assert item["changed_keys"] == ["mass", "new", "old"]
    assert item["keys_more"] == 0


def test_a_data_change_under_the_same_revision_is_still_a_change() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(snapshots=[_rc_entity(elbow, "7", {"mass": 1})])
    after = _rc_run(snapshots=[_rc_entity(elbow, "7", {"mass": 2})])

    (item,) = snapshot_changes(before, after)["entity_revisions"]["items"]

    assert item["changed_keys"] == ["mass"]


def test_parts_added_and_removed_are_listed() -> None:
    kept, gone, new = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    before = _rc_run(parts=[_rc_part(kept, "elbow"), _rc_part(gone, "wrist")])
    after = _rc_run(parts=[_rc_part(kept, "elbow"), _rc_part(new, "gripper")])

    changes = snapshot_changes(before, after)

    assert changes["parts_added"]["items"] == [
        {"entity_id": str(new), "name": "gripper", "device_id": "arm/gripper"}
    ]
    assert changes["parts_removed"]["items"] == [
        {"entity_id": str(gone), "name": "wrist", "device_id": "arm/wrist"}
    ]


def test_a_device_id_change_on_a_shared_part_is_listed() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(parts=[_rc_part(elbow, device_id="usb:AAA")])
    after = _rc_run(parts=[_rc_part(elbow, device_id="usb:BBB")])

    changes = snapshot_changes(before, after)

    assert changes["device_ids"]["items"] == [
        {"entity_id": str(elbow), "name": "elbow", "before": "usb:AAA", "after": "usb:BBB"}
    ]
    assert changes["unchanged"]["device_ids"] == 0


def test_a_changed_cad_revision_and_code_site_are_listed_per_shared_part() -> None:
    elbow, wrist = uuid.uuid4(), uuid.uuid4()
    before = _rc_run(
        parts=[
            _rc_part(elbow, cad_revision="r1", code_site="fw/elbow.c:10"),
            _rc_part(wrist, "wrist", cad_revision="r5", code_site="fw/wrist.c:3"),
        ]
    )
    after = _rc_run(
        parts=[
            _rc_part(elbow, cad_revision="r2", code_site="fw/elbow.c:12"),
            _rc_part(wrist, "wrist", cad_revision="r5", code_site="fw/wrist.c:3"),
        ]
    )

    changes = snapshot_changes(before, after)

    assert changes["cad_revisions"]["items"] == [
        {"entity_id": str(elbow), "name": "elbow", "before": "r1", "after": "r2"}
    ]
    assert changes["code_sites"]["items"] == [
        {
            "entity_id": str(elbow),
            "name": "elbow",
            "before": "fw/elbow.c:10",
            "after": "fw/elbow.c:12",
        }
    ]
    assert (changes["unchanged"]["cad_revisions"], changes["unchanged"]["code_sites"]) == (1, 1)


def test_a_field_null_on_either_side_is_not_recorded_and_never_changed_or_unchanged() -> None:
    elbow, wrist = uuid.uuid4(), uuid.uuid4()
    before = _rc_run(
        parts=[_rc_part(elbow, cad_revision=None, code_site="a"), _rc_part(wrist, "wrist")]
    )
    after = _rc_run(
        parts=[_rc_part(elbow, cad_revision="r2", code_site=None), _rc_part(wrist, "wrist")]
    )

    changes = snapshot_changes(before, after)

    assert changes["cad_revisions"]["items"] == [] and changes["code_sites"]["items"] == []
    assert (changes["unchanged"]["cad_revisions"], changes["unchanged"]["code_sites"]) == (0, 0)
    groups = _rc_groups(changes)
    assert (groups["CAD revision"]["count"], groups["code site"]["count"]) == (2, 2)
    assert groups["CAD revision"]["names"] == groups["code site"]["names"] == ["elbow", "wrist"]


def test_every_revision_field_and_the_swapped_parts_are_always_listed_as_not_recorded() -> None:
    run = _rc_run(parts=[_rc_part(uuid.uuid4(), cad_revision="r1", code_site="a")])

    changes = snapshot_changes(run, run)

    fields = ["firmware build", "code commit", "working copy", "CAD revision", "config version"]
    assert [group["what"] for group in changes["not_recorded"]["items"]] == [*fields, UNIT_IDENTITY]


def test_a_snapshot_on_one_side_only_is_not_recorded_never_unchanged() -> None:
    elbow, wrist = uuid.uuid4(), uuid.uuid4()
    before = _rc_run(snapshots=[_rc_config(elbow, "3"), _rc_entity(wrist, "1", {"a": 1})])
    after = _rc_run(snapshots=[_rc_config(wrist, "2")])

    changes = snapshot_changes(before, after)

    assert changes["config_versions"]["items"] == []
    assert changes["entity_revisions"]["items"] == []
    assert changes["unchanged"]["config_versions"] == 0
    assert changes["unchanged"]["entity_revisions"] == 0
    groups = _rc_groups(changes)
    assert groups["config version"]["count"] == 2
    assert groups["config version"]["recorded_in"] == ["before", "after", "neither"]
    assert groups["entity revision"]["count"] == 1


def test_a_snapshot_with_no_revision_on_one_side_is_not_recorded() -> None:
    elbow, wrist = uuid.uuid4(), uuid.uuid4()
    before = _rc_run(snapshots=[_rc_config(elbow, None), _rc_entity(wrist, None, None)])
    after = _rc_run(snapshots=[_rc_config(elbow, "4"), _rc_entity(wrist, "2", {"a": 1})])

    changes = snapshot_changes(before, after)

    assert changes["config_versions"]["items"] == []
    assert changes["entity_revisions"]["items"] == []
    groups = _rc_groups(changes)
    assert groups["config version"]["count"] == groups["entity revision"]["count"] == 1


def test_a_missing_revision_with_matching_data_is_not_recorded_never_unchanged() -> None:
    wrist = uuid.uuid4()
    before = _rc_run(snapshots=[_rc_entity(wrist, None, {"a": 1})])
    after = _rc_run(snapshots=[_rc_entity(wrist, "2", {"a": 1})])

    changes = snapshot_changes(before, after)

    assert changes["entity_revisions"]["items"] == []
    assert changes["unchanged"]["entity_revisions"] == 0
    assert _rc_groups(changes)["entity revision"]["count"] == 1


def test_a_missing_revision_with_other_data_is_still_a_change() -> None:
    wrist = uuid.uuid4()
    before = _rc_run(snapshots=[_rc_entity(wrist, None, {"a": 1})])
    after = _rc_run(snapshots=[_rc_entity(wrist, "2", {"a": 2})])

    changes = snapshot_changes(before, after)

    [item] = changes["entity_revisions"]["items"]
    assert (item["changed_keys"], item["data_changed"]) == (["a"], True)
    assert changes["unchanged"]["entity_revisions"] == 0


def test_identical_runs_change_nothing_and_count_what_both_recorded() -> None:
    elbow = uuid.uuid4()
    run = _rc_run(
        parts=[_rc_part(elbow, cad_revision="r1", code_site="a")],
        snapshots=[_rc_config(elbow, "3"), _rc_entity(elbow, "7", {"mass": 1})],
    )

    changes = snapshot_changes(run, run)

    for key in (
        "config_versions",
        "entity_revisions",
        "parts_added",
        "parts_removed",
        "device_ids",
        "cad_revisions",
        "code_sites",
    ):
        assert changes[key] == {"items": [], "more": 0}, key
    assert changes["unchanged"] == {
        "config_versions": 1,
        "entity_revisions": 1,
        "device_ids": 1,
        "cad_revisions": 1,
        "code_sites": 1,
        "revisions": 0,
    }
    counts = {what: group["count"] for what, group in _rc_groups(changes).items()}
    assert counts == {**dict.fromkeys(counts, 0), UNIT_IDENTITY: 1} and len(counts) == 6


def test_each_list_is_capped_with_a_count_of_the_rest() -> None:
    added = [_rc_part(uuid.uuid4(), f"servo{n:02d}") for n in range(CHANGE_CAP + 8)]
    keys = {f"k{n:02d}": n for n in range(CHANGE_CAP + 3)}
    elbow = uuid.uuid4()
    nulls = [_rc_part(uuid.uuid4(), f"null{n:02d}") for n in range(CHANGE_CAP)]
    before = _rc_run(parts=nulls, snapshots=[_rc_entity(elbow, "1", {})])
    after = _rc_run(parts=[*nulls, *added], snapshots=[_rc_entity(elbow, "2", keys)])

    changes = snapshot_changes(before, after)

    assert CHANGE_CAP == 32
    assert len(changes["parts_added"]["items"]) == CHANGE_CAP
    assert changes["parts_added"]["more"] == 8
    assert [item["name"] for item in changes["parts_added"]["items"]][:2] == ["servo00", "servo01"]
    (item,) = changes["entity_revisions"]["items"]
    assert (len(item["changed_keys"]), item["keys_more"]) == (CHANGE_CAP, 3)
    # two null fields on each of 32 shared parts: each field counts all 32 and names four
    for group in (_rc_groups(changes)[what] for what in ("CAD revision", "code site")):
        assert (group["count"], len(group["names"])) == (CHANGE_CAP, 4)


def test_the_two_manifests_are_not_changed() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(parts=[_rc_part(elbow, cad_revision="r1")], snapshots=[_rc_config(elbow, "1")])
    after = _rc_run(parts=[_rc_part(elbow, cad_revision="r2")], snapshots=[_rc_config(elbow, "2")])
    dumped = (before.model_dump(), after.model_dump())

    snapshot_changes(before, after)

    assert (before.model_dump(), after.model_dump()) == dumped


def test_the_answer_is_plain_json() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(parts=[_rc_part(elbow)], snapshots=[_rc_entity(elbow, "1", {"a": 1})])
    after = _rc_run(parts=[_rc_part(elbow)], snapshots=[_rc_entity(elbow, "2", {"a": 2})])

    changes = snapshot_changes(before, after)

    assert json.loads(json.dumps(changes)) == changes


def test_data_that_is_not_an_object_compares_as_a_whole() -> None:
    elbow = uuid.uuid4()
    before = _rc_run(snapshots=[_rc_entity(elbow, "1", None)])
    before.snapshots[0].data = "not json"
    after = _rc_run(snapshots=[_rc_entity(elbow, "1", {"a": 1})])

    (item,) = snapshot_changes(before, after)["entity_revisions"]["items"]

    assert item["changed_keys"] == [] and (item["before"], item["after"]) == ("1", "1")
    assert item["data_changed"] is True
