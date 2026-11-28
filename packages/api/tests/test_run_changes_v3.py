"""SOLUSDEV-330 P4-08: what changed between two runs from version 3 on (spec 1.9,
docs/api/bench-tools.md §7): the revision rows a run states at Record, the entity digest, and
`not_recorded` grouped by field.

`revision_changes` keys the rows by (what, subject): both recorded compares the values (a code
sha by prefix), anything else is not recorded and says where it was recorded. Nothing not
recorded ever counts as changed or unchanged; `swapped parts` is always listed."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from solus_api.graph import kinds
from solus_api.graph.read_scope import IN_GRAPH, ONBOARDED_BY
from solus_api.livebench.findings.measured_bands import MEASURED_ATTR
from solus_api.livebench.runs.analysis import compare
from solus_api.livebench.runs.models import (
    PartEvidence,
    RevisionSnapshot,
    RunManifest,
    RunSubject,
)
from solus_api.livebench.runs.recording_types import RunRevision
from solus_api.livebench.runs.run_changes import (
    UNIT_IDENTITY,
    config_rows_changed,
    revision_changes,
    snapshot_changes,
)
from solus_api.livebench.runs.snapshot import _entity_snapshot
from solus_api.models import Domain, GraphEntity

_TC3_START = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
_TC3_ROBOT = uuid.UUID("00000000-0000-4000-8000-000000000300")
_TC3_FIELDS = ("firmware build", "code commit", "working copy", "CAD revision", "config version")
_TC3_SHA = "0123456789abcdef0123456789abcdef01234567"


def _tc3_part(entity_id: uuid.UUID, name: str = "servo A") -> PartEvidence:
    return PartEvidence(
        entity_id=entity_id,
        name=name,
        device_id=f"usb:{name}",
        cad_revision="r1",
        code_site="fw/main.c:1",
    )


def _tc3_rev(
    what: Any, subject: uuid.UUID, value: str | None = None, *, name: str = "servo A", **more: Any
) -> RunRevision:
    """One revision row: recorded with `value`, else unknown with no producer (or `state`)."""
    state = more.pop("state", "recorded" if value is not None else "unknown")
    reason = "no producer" if state == "unknown" else None
    return RunRevision(
        what=what,
        subject_id=subject,
        subject_name=name,
        state=state,
        value=value,
        reason=reason,
        **more,
    )


def _tc3_run(
    *,
    version: Any = 3,
    parts: list[PartEvidence] | None = None,
    snapshots: list[RevisionSnapshot] | None = None,
    revisions: list[RunRevision] | None = None,
) -> RunManifest:
    return RunManifest(
        schema_version=version,
        subject=RunSubject(kind="robot", root_id=_TC3_ROBOT),
        robot_id=_TC3_ROBOT,
        started_at=_TC3_START,
        parts=parts or [],
        snapshots=snapshots or [],
        revisions=revisions or [],
    )


def _tc3_groups(changes: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {group["what"]: group for group in changes["not_recorded"]["items"]}


def _tc3_brain(entity_id: uuid.UUID, revision: str, digest: str) -> RevisionSnapshot:
    return RevisionSnapshot(
        entity_id=entity_id,
        kind=kinds.HARDWARE_BRAIN,
        name="board",
        revision=revision,
        data='{"specs": {}}',
        digest=digest,
    )


# ------------------------------------------------------------------------- entity digest


def test_a_brain_whose_attrs_changed_without_a_version_bump_reads_changed_by_digest() -> None:
    brain = uuid.uuid4()
    before = _tc3_run(snapshots=[_tc3_brain(brain, "4", "a" * 64)])
    after = _tc3_run(snapshots=[_tc3_brain(brain, "4", "b" * 64)])

    changes = snapshot_changes(before, after)

    (item,) = changes["entity_revisions"]["items"]
    assert (item["entity_id"], item["digest_changed"], item["changed_keys"]) == (
        str(brain),
        True,
        [],
    )
    assert changes["unchanged"]["entity_revisions"] == 0


def test_a_version_bump_with_an_equal_digest_is_churn_and_unchanged() -> None:
    """A baseline's bands or a sync stamp bump the version; the digest skips them (6.B19)."""
    brain = uuid.uuid4()
    before = _tc3_run(snapshots=[_tc3_brain(brain, "4", "a" * 64)])
    after = _tc3_run(snapshots=[_tc3_brain(brain, "9", "a" * 64)])

    changes = snapshot_changes(before, after)

    assert changes["entity_revisions"]["items"] == []
    assert changes["unchanged"]["entity_revisions"] == 1


def _tc3_entity(**attrs: Any) -> GraphEntity:
    return GraphEntity(
        id=uuid.UUID("00000000-0000-4000-8000-000000000301"),
        project_id=uuid.uuid4(),
        kind=kinds.HARDWARE_BRAIN,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="board",
        version=3,
        attrs=attrs,
    )


_TC3_ATTRS: dict[str, Any] = {
    "specs": {"flash_kb": 32},
    "clock": {"hz": 16_000_000},
    "synced_at": "2026-11-19T09:00:00+00:00",
}


def test_baseline_bands_in_graph_flags_and_stamps_leave_the_digest_equal() -> None:
    first = _entity_snapshot(_tc3_entity(**_TC3_ATTRS)).digest
    churned = {
        **_TC3_ATTRS,
        MEASURED_ATTR: {"servo1.current": {"p1": 0.1}},
        IN_GRAPH: False,
        ONBOARDED_BY: str(uuid.uuid4()),
        "synced_at": "2026-11-20T10:00:00+00:00",
        "checked_at": "2026-11-20T10:00:01+00:00",
    }

    assert first is not None and len(first) == 64
    assert _entity_snapshot(_tc3_entity(**churned)).digest == first


def test_a_changed_clock_or_spec_attribute_changes_the_digest_and_only_the_hash_is_kept() -> None:
    first = _entity_snapshot(_tc3_entity(**_TC3_ATTRS))
    clock = _entity_snapshot(_tc3_entity(**{**_TC3_ATTRS, "clock": {"hz": 8_000_000}}))
    specs = _entity_snapshot(_tc3_entity(**{**_TC3_ATTRS, "specs": {"flash_kb": 64}}))

    assert len({first.digest, clock.digest, specs.digest}) == 3
    assert first.data is not None and "clock" not in first.data and "16000000" not in first.data


# ------------------------------------------------------------------------- revision rows


def test_a_field_neither_run_has_is_listed_as_recorded_in_neither() -> None:
    run = _tc3_run(parts=[_tc3_part(uuid.uuid4())])

    rows = revision_changes(run, run)
    groups = _tc3_groups(snapshot_changes(run, run))

    assert {row["what"] for row in rows["not_recorded"] if row["recorded_in"] == "neither"} == {
        "firmware_build",
        "code_commit",
        "working_copy",
        "cad_revision",
        "config_version",
    }
    for field in _TC3_FIELDS:
        assert (groups[field]["count"], groups[field]["recorded_in"]) == (0, ["neither"]), field


def test_a_version_2_run_reads_every_new_field_not_recorded_before_p4_never_unchanged() -> None:
    brain, root, node = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    before = _tc3_run(version=2)
    after = _tc3_run(
        revisions=[
            _tc3_rev("firmware_build", brain, "f" * 64, name="board"),
            _tc3_rev("code_commit", root, _TC3_SHA, name="firmware"),
            _tc3_rev("cad_revision", node, name="servo bracket"),
        ]
    )

    rows = revision_changes(before, after)
    groups = _tc3_groups(snapshot_changes(before, after))

    assert (rows["changed"], rows["unchanged"]) == ([], 0)
    sides = {row["what"]: row["recorded_in"] for row in rows["not_recorded"]}
    assert sides == {
        "firmware_build": "after",
        "code_commit": "after",
        "cad_revision": "both",
        "working_copy": "neither",
        "config_version": "neither",
    }
    assert all(row["reason"] == "recorded before P4" for row in rows["not_recorded"])
    assert all("recorded before P4" in groups[field]["reasons"] for field in _TC3_FIELDS)
    assert groups["firmware build"]["names"] == ["board"]


def test_thirty_shared_parts_list_every_field_with_its_own_count() -> None:
    parts = [_tc3_part(uuid.uuid4(), f"servo {n:02d}") for n in range(30)]
    counts = {"firmware_build": 3, "code_commit": 2, "working_copy": 2, "cad_revision": 30}
    rows = [
        _tc3_rev(what, part.entity_id, name=part.name)
        for what, count in counts.items()
        for part in parts[:count]
    ]
    rows += [_tc3_rev("config_version", p.entity_id, "c" * 64, name=p.name) for p in parts]
    before = _tc3_run(parts=parts, revisions=rows)
    after = _tc3_run(parts=parts, revisions=[r for r in rows if r.what != "config_version"])

    groups = _tc3_groups(snapshot_changes(before, after))

    assert {what: group["count"] for what, group in groups.items()} == {
        "firmware build": 3,
        "code commit": 2,
        "working copy": 2,
        "CAD revision": 30,
        "config version": 30,
        UNIT_IDENTITY: 30,
    }
    assert all(len(group["names"]) <= 4 for group in groups.values())
    assert groups["config version"]["recorded_in"] == ["before"]
    assert groups["CAD revision"]["recorded_in"] == ["both"]


def test_a_short_and_a_full_sha_of_one_commit_compare_by_prefix() -> None:
    root = uuid.uuid4()
    before = _tc3_run(revisions=[_tc3_rev("code_commit", root, _TC3_SHA[:12])])
    same = _tc3_run(revisions=[_tc3_rev("code_commit", root, _TC3_SHA)])
    other = _tc3_run(revisions=[_tc3_rev("code_commit", root, "f" * 40)])

    assert (
        revision_changes(before, same)["changed"],
        revision_changes(before, same)["unchanged"],
    ) == (
        [],
        1,
    )
    (item,) = revision_changes(before, other)["changed"]
    assert (item["what"], item["before"], item["after"]) == ("code_commit", _TC3_SHA[:12], "f" * 40)


def test_a_working_copy_that_applies_to_neither_run_is_neither_listed_nor_compared() -> None:
    root = uuid.uuid4()
    run = _tc3_run(revisions=[_tc3_rev("working_copy", root, state="not_applicable")])

    rows = revision_changes(run, run)

    assert (rows["changed"], rows["unchanged"], rows["not_applicable"]) == ([], 0, 1)
    assert [row for row in rows["not_recorded"] if row["what"] == "working_copy"] == []
    assert "working copy" not in _tc3_groups(snapshot_changes(run, run))


def test_a_field_both_runs_recorded_is_never_listed_as_recorded_in_neither() -> None:
    """Review round 1 (S4.1): a field both runs recorded is counted unchanged, a field that
    applies to neither is counted not applicable; neither is a `not_recorded` group. The fields
    no row told anything of still read `neither`, and `swapped parts` is still listed."""
    brain, root = uuid.uuid4(), uuid.uuid4()
    rows = [
        _tc3_rev("firmware_build", brain, "f" * 64, name="board"),
        _tc3_rev("working_copy", root, state="not_applicable", name="firmware"),
    ]
    before, after = _tc3_run(revisions=rows), _tc3_run(revisions=list(rows))

    changes = snapshot_changes(before, after)
    groups = _tc3_groups(changes)

    assert "firmware build" not in groups and "working copy" not in groups
    assert changes["unchanged"]["revisions"] == 1
    for field in ("code commit", "CAD revision", "config version"):
        assert (groups[field]["count"], groups[field]["recorded_in"]) == (0, ["neither"]), field
    assert UNIT_IDENTITY in groups
    said = {row["what"] for row in revision_changes(before, after)["not_recorded"]}
    assert said == {"code_commit", "cad_revision", "config_version"}


def test_a_field_one_run_recorded_names_that_run() -> None:
    brain = uuid.uuid4()
    before = _tc3_run(revisions=[_tc3_rev("firmware_build", brain, "f" * 64, name="board")])
    after = _tc3_run(revisions=[_tc3_rev("firmware_build", brain, name="board")])

    group = _tc3_groups(snapshot_changes(before, after))["firmware build"]

    assert (group["count"], group["names"], group["recorded_in"]) == (1, ["board"], ["before"])


def test_swapped_parts_are_always_listed_even_with_no_part_in_common() -> None:
    before = _tc3_run(parts=[_tc3_part(uuid.uuid4(), "servo A")])
    after = _tc3_run(parts=[_tc3_part(uuid.uuid4(), "servo B")])

    group = _tc3_groups(snapshot_changes(before, after))[UNIT_IDENTITY]

    assert (group["count"], group["names"], group["recorded_in"]) == (0, [], ["neither"])


def test_a_new_config_version_with_the_same_payload_is_unchanged_and_the_reverse_changed() -> None:
    part = uuid.uuid4()

    def run(version: str, digest: str) -> RunManifest:
        config = RevisionSnapshot(
            entity_id=part, kind="hardware_config", name="Accepted hardware configuration"
        )
        return _tc3_run(
            parts=[_tc3_part(part)],
            snapshots=[config.model_copy(update={"revision": version})],
            revisions=[_tc3_rev("config_version", part, digest, label=f"version {version}")],
        )

    bumped = snapshot_changes(run("3", "a" * 64), run("4", "a" * 64))
    moved = snapshot_changes(run("3", "a" * 64), run("3", "b" * 64))

    assert (bumped["config_versions"]["items"], bumped["unchanged"]["config_versions"]) == ([], 1)
    assert (bumped["revisions"]["items"], bumped["unchanged"]["revisions"]) == ([], 1)
    (item,) = moved["config_versions"]["items"]
    assert (item["entity_id"], item["before"], item["after"]) == (str(part), "3", "3")
    assert moved["revisions"]["items"][0]["what"] == "config_version"


def test_compare_runs_config_rows_and_what_changed_agree_on_a_pair() -> None:
    part, brain, root, node = (uuid.uuid4() for _ in range(4))
    shared = [_tc3_rev("working_copy", root, state="not_applicable")]
    before = _tc3_run(
        parts=[_tc3_part(part)],
        revisions=[
            _tc3_rev("firmware_build", brain, "a" * 64),
            _tc3_rev("code_commit", root, _TC3_SHA),
            _tc3_rev("cad_revision", node, "11"),
            _tc3_rev("config_version", part, "c" * 64),
            *shared,
        ],
    )
    after = _tc3_run(
        parts=[_tc3_part(part)],
        revisions=[
            _tc3_rev("firmware_build", brain, "b" * 64),
            _tc3_rev("code_commit", root, "e" * 40),
            _tc3_rev("cad_revision", node, "12"),
            _tc3_rev("config_version", part, "d" * 64),
            *shared,
        ],
    )

    told = {
        (row["entity_id"], row["field"], row["before"], row["after"])
        for row in compare(before, after)["config_changes"]
    }
    listed = {
        (item["subject_id"], item["what"], item["before"], item["after"])
        for item in snapshot_changes(before, after)["revisions"]["items"]
    }

    assert len(listed) == 4
    assert told == listed == {tuple(row.values()) for row in config_rows_changed(before, after)}
