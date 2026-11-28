"""SOLUSDEV-330 P1-15, P4-08: what changed between two recorded runs, read from their snapshots
alone (docs/api/bench-tools.md §7, `bench.what_changed`).

`snapshot_changes(before, after)` is pure (neither manifest touched) and JSON-ready. Each list is
capped at `CHANGE_CAP` with a count of the rest: `config_versions` (by payload digest when both
runs recorded one, else by version), `entity_revisions` with the data keys that changed (both
digests held: the digest decides, not the revision, so a baseline or a sync stamp is no change,
spec 6.B19), `parts_added`, `parts_removed`, per shared part `device_ids`, `cad_revisions` and
`code_sites`, and `revisions` (the rows stated at Record that changed, `revision_changes`).
Only what both runs recorded is reported; everything else is `not_recorded`, never changed nor
`unchanged`, one group a field `{what, count, names (at most four), recorded_in, reasons}`:
`UNIT_IDENTITY` always, a revision field when a run did not record it (`neither` when no run
told anything of it), never when both recorded it or it applies to neither. Names are as the
runs recorded them.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, Literal, NamedTuple
from uuid import UUID

from solus_api.livebench.runs.models import PartEvidence, RevisionSnapshot, RunManifest

#: The most items one list of the answer holds; `more` counts the rest.
CHANGE_CAP: Final = 32
#: The one field always listed under `not_recorded` (ruling 17, Q17 a).
UNIT_IDENTITY: Final = "swapped parts"
#: The reason every revision of a run of version 1 or 2 reads.
BEFORE_P4: Final = "recorded before P4"
#: The snapshot kind of an accepted hardware configuration (`runs/snapshot.py`).
CONFIG_KIND: Final = "hardware_config"
#: The fields of a shared part that are compared, in the answer's order.
_PART_FIELDS: Final = (("device_id", "device_ids"), ("cad_revision", "cad_revisions"))
_SITE: Final = ("code_site", "code_sites")
#: The revision fields (`RevisionWhat`) in words, in the answer's order.
_REVISION_WORDS: Final[Mapping[str, str]] = {
    "firmware_build": "firmware build",
    "code_commit": "code commit",
    "working_copy": "working copy",
    "cad_revision": "CAD revision",
    "config_version": "config version",
}
#: The words a part field the snapshots could not tell is grouped under (and the above).
_ITEM_WORDS: Final = {"code_site": "code site", "device_id": "device id"}
_NAMES_SHOWN: Final = 4
_SIDES: Final = ("before", "after", "both", "neither")
#: The part fields `analysis.compare` has always listed under `config_changes`.
_COMPARED_FIELDS: Final = tuple(
    "position_min position_max position_unit code_site cad_revision".split()
)
#: The revisions `config_rows_changed` lists beside the part fields.
_CONFIG_ROWS: Final = frozenset({"config_version", "firmware_build", "code_commit", "cad_revision"})

type _Item = dict[str, Any]
type _Key = tuple[str, UUID | None]


class _ChangesTally(NamedTuple):
    """One comparison's outcome: what changed, how many compared equal, what could not be told."""

    changed: list[_Item]
    unchanged: int
    unknown: list[_Item]


class _Side(NamedTuple):
    """One run's revision row of a (what, subject); state `missing` when the run has none."""

    state: str
    value: str | None = None
    reason: str | None = None
    name: str | None = None


_MISSING: Final = _Side("missing")
_STALE: Final = _Side("unknown", reason=BEFORE_P4)


def _changes_capped(items: list[_Item]) -> dict[str, Any]:
    return {"items": items[:CHANGE_CAP], "more": max(0, len(items) - CHANGE_CAP)}


def _changes_ordered(items: Iterable[_Item]) -> list[_Item]:
    return sorted(items, key=lambda item: (str(item.get("name", "")), item.get("entity_id", "")))


def _changes_names(*runs: RunManifest) -> dict[UUID, str]:
    """Each entity's name as the runs recorded it: a part's evidence, else its own snapshot. The
    later run's name wins."""
    names: dict[UUID, str] = {}
    for run in runs:
        names.update((s.entity_id, s.name) for s in run.snapshots if s.kind != CONFIG_KIND)
        names.update((part.entity_id, part.name) for part in run.parts)
    return names


def _changes_snapshots(run: RunManifest, *, config: bool) -> dict[UUID, RevisionSnapshot]:
    """The run's configuration snapshots (`config`), or its entity snapshots, by entity."""
    return {s.entity_id: s for s in run.snapshots if (s.kind == CONFIG_KIND) == config}


def _changes_unknown(what: str, entity_id: UUID, name: str, **more: Any) -> _Item:
    return {"what": what, "entity_id": str(entity_id), "name": name, **more}


def _changes_held_in(was: object, now: object) -> str:
    """Which run holds a value the other lacks: `before`, `after`, or `neither`."""
    if was is not None and now is None:
        return "before"
    return "after" if now is not None and was is None else "neither"


def _changes_one_sided(
    before: Mapping[UUID, RevisionSnapshot],
    after: Mapping[UUID, RevisionSnapshot],
    what: str,
    names: Mapping[UUID, str],
) -> list[_Item]:
    """A snapshot only one run holds: what it was cannot be told against the other run."""
    sides = (("before", before.keys() - after.keys()), ("after", after.keys() - before.keys()))
    return [
        _changes_unknown(what, entity_id, names.get(entity_id, ""), recorded_in=side)
        for side, ids in sides
        for entity_id in sorted(ids, key=str)
    ]


def _changes_digests(run: RunManifest) -> dict[UUID, str]:
    """Each configured entity's payload digest the run recorded at Record (version 3)."""
    return {
        row.subject_id: row.value
        for row in run.revisions
        if row.what == "config_version" and row.subject_id is not None and row.value is not None
    }


def _changes_moved(
    entity_id: UUID, was: str | None, now: str | None, digests: Sequence[Mapping[UUID, str]]
) -> bool | None:
    """Whether a configuration moved: by payload digest when both runs recorded one, else by
    version; None when it cannot be told."""
    old, new = (held.get(entity_id) for held in digests)
    if old is not None and new is not None:
        return old != new
    if was is None or now is None:
        return None
    return was != now


def _changes_configs(
    before: RunManifest, after: RunManifest, names: Mapping[UUID, str]
) -> _ChangesTally:
    old, new = _changes_snapshots(before, config=True), _changes_snapshots(after, config=True)
    digests = (_changes_digests(before), _changes_digests(after))
    changed: list[_Item] = []
    unchanged = 0
    unknown = _changes_one_sided(old, new, "config version", names)
    for entity_id in old.keys() & new.keys():
        was, now = old[entity_id].revision, new[entity_id].revision
        name = names.get(entity_id, new[entity_id].name)
        moved = _changes_moved(entity_id, was, now, digests)
        if moved is None:
            held = _changes_held_in(was, now)
            unknown.append(_changes_unknown("config version", entity_id, name, recorded_in=held))
        elif moved:
            changed.append({"entity_id": str(entity_id), "name": name, "before": was, "after": now})
        else:
            unchanged += 1
    return _ChangesTally(_changes_ordered(changed), unchanged, unknown)


def _changes_data(data: str) -> dict[str, Any] | None:
    """A snapshot's data as an object; None when it is not one."""
    try:
        parsed = json.loads(data)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _changes_keys(was: str, now: str) -> tuple[list[str], bool]:
    """The data keys that differ (added, removed or another value), sorted, and whether the data
    differs at all. Data that is not an object on either side compares as a whole."""
    old, new = _changes_data(was), _changes_data(now)
    if old is None or new is None:
        return [], was != now
    keys = sorted(key for key in old.keys() | new.keys() if old.get(key, ...) != new.get(key, ...))
    return keys, bool(keys)


def _changes_entity(
    old: RevisionSnapshot, new: RevisionSnapshot, name: str
) -> _Item | Literal["same", "unknown"]:
    """One entity snapshot held by both runs, compared on what both recorded: the change, else
    `same`, else `unknown` when neither a digest nor a revision could be compared (a revision
    missing on one side is never `same`). Both digests held: they decide, not the revisions."""
    digests = old.digest is not None and new.digest is not None
    revisions = old.revision is not None and new.revision is not None
    data = old.data is not None and new.data is not None
    keys, data_changed = _changes_keys(old.data or "", new.data or "") if data else ([], False)
    digest_changed = digests and old.digest != new.digest
    revised = not digests and revisions and old.revision != new.revision
    if not (data_changed or digest_changed or revised):
        return "same" if digests or revisions else "unknown"
    return {
        "entity_id": str(new.entity_id),
        "kind": new.kind,
        "name": name,
        "before": old.revision,
        "after": new.revision,
        "changed_keys": keys[:CHANGE_CAP],
        "keys_more": max(0, len(keys) - CHANGE_CAP),
        "data_changed": data_changed,
        "digest_changed": digest_changed,
    }


def _changes_entities(
    before: RunManifest, after: RunManifest, names: Mapping[UUID, str]
) -> _ChangesTally:
    old, new = _changes_snapshots(before, config=False), _changes_snapshots(after, config=False)
    changed: list[_Item] = []
    unchanged = 0
    unknown = _changes_one_sided(old, new, "entity revision", names)
    for entity_id in old.keys() & new.keys():
        name = names.get(entity_id, new[entity_id].name)
        item = _changes_entity(old[entity_id], new[entity_id], name)
        if item == "same":
            unchanged += 1
        elif item == "unknown":
            unknown.append(_changes_unknown("entity revision", entity_id, name, recorded_in="both"))
        else:
            changed.append(item)
    return _ChangesTally(_changes_ordered(changed), unchanged, unknown)


def _changes_membership(
    before: Mapping[UUID, PartEvidence], after: Mapping[UUID, PartEvidence]
) -> tuple[list[_Item], list[_Item]]:
    """The parts only the later run recorded, and those only the earlier one did."""

    def listed(parts: Mapping[UUID, PartEvidence], ids: set[UUID]) -> list[_Item]:
        rows = (
            {"entity_id": str(i), "name": parts[i].name, "device_id": parts[i].device_id}
            for i in ids
        )
        return _changes_ordered(rows)

    return (
        listed(after, set(after) - set(before)),
        listed(before, set(before) - set(after)),
    )


def _changes_field(
    before: Mapping[UUID, PartEvidence], after: Mapping[UUID, PartEvidence], field: str
) -> _ChangesTally:
    """One field of every part both runs recorded: changed, the same, or null on a side."""
    changed: list[_Item] = []
    unchanged = 0
    unknown: list[_Item] = []
    for entity_id in before.keys() & after.keys():
        was, now = getattr(before[entity_id], field), getattr(after[entity_id], field)
        name = after[entity_id].name
        if was is None or now is None:
            held = _changes_held_in(was, now)
            unknown.append(_changes_unknown(field, entity_id, name, recorded_in=held))
        elif was != now:
            changed.append({"entity_id": str(entity_id), "name": name, "before": was, "after": now})
        else:
            unchanged += 1
    return _ChangesTally(_changes_ordered(changed), unchanged, unknown)


def _changes_rows(run: RunManifest) -> dict[_Key, _Side] | None:
    """A run's revision rows by (what, subject); None for a run of version 1 or 2."""
    if run.schema_version < 3:
        return None
    return {
        (row.what, row.subject_id): _Side(row.state, row.value, row.reason, row.subject_name)
        for row in run.revisions
    }


def _changes_side(rows: Mapping[_Key, _Side] | None, key: _Key) -> _Side:
    return _STALE if rows is None else rows.get(key, _MISSING)


def _changes_same(what: str, was: str | None, now: str | None) -> bool:
    """Two recorded values compare equal; a code sha by prefix (a short head, a full sha)."""
    if what != "code_commit" or was is None or now is None:
        return was == now
    short, full = sorted((was.lower(), now.lower()), key=len)
    return full.startswith(short)


def _changes_recorded_in(was: _Side, now: _Side) -> str:
    if "recorded" in (was.state, now.state):
        return "before" if was.state == "recorded" else "after"
    return "neither" if "missing" in (was.state, now.state) else "both"


def _changes_reason(was: _Side, now: _Side) -> str | None:
    """Why a row is not recorded: `BEFORE_P4` first, else the first side's own reason."""
    reasons = [side.reason for side in (was, now) if side.state != "recorded" and side.reason]
    return BEFORE_P4 if BEFORE_P4 in reasons else next(iter(reasons), None)


def _changes_revision(key: _Key, was: _Side, now: _Side) -> tuple[str, _Item]:
    """One (what, subject) of the two runs: `changed`, `unchanged`, `not_applicable` (to both
    runs) or `not_recorded`, with its row."""
    what, subject = key
    named = now.name or was.name
    row: _Item = {"what": what, "subject_id": subject and str(subject), "name": named}
    if was.state == now.state == "recorded":
        if _changes_same(what, was.value, now.value):
            return "unchanged", row
        return "changed", {**row, "before": was.value, "after": now.value}
    if was.state == now.state == "not_applicable":
        return "not_applicable", row
    sides = {"recorded_in": _changes_recorded_in(was, now), "reason": _changes_reason(was, now)}
    return "not_recorded", {**row, **sides}


def _changes_key_order(key: _Key) -> tuple[int, str]:
    return list(_REVISION_WORDS).index(key[0]), str(key[1])


def _changes_untold(told: Mapping[str, list[_Item]], stale: bool) -> list[_Item]:
    """A `neither` row for each revision field no row of either run told anything of (a field
    that applies to neither run told that it does not apply)."""
    seen = {item["what"] for items in told.values() for item in items}
    reason = BEFORE_P4 if stale else None
    return [
        {"what": what, "subject_id": None, "name": None, "recorded_in": "neither", "reason": reason}
        for what in _REVISION_WORDS
        if what not in seen
    ]


def revision_changes(before: RunManifest, after: RunManifest) -> dict[str, Any]:
    """Two runs' revision rows by (what, subject): both recorded is `changed` (values differ, a
    code sha by prefix) or counted `unchanged`; both not applicable is counted; anything else is
    `not_recorded` with `recorded_in` and its reason (a run of version 1 or 2: `BEFORE_P4`). A
    field no row told anything of is one `neither` row with no subject."""
    old, new = _changes_rows(before), _changes_rows(after)
    told: dict[str, list[_Item]] = {
        verdict: [] for verdict in ("changed", "unchanged", "not_applicable", "not_recorded")
    }
    for key in sorted({*(old or {}), *(new or {})}, key=_changes_key_order):
        verdict, row = _changes_revision(key, _changes_side(old, key), _changes_side(new, key))
        told[verdict].append(row)
    untold = _changes_untold(told, old is None or new is None)
    return {
        "changed": told["changed"],
        "unchanged": len(told["unchanged"]),
        "not_applicable": len(told["not_applicable"]),
        "not_recorded": [*told["not_recorded"], *untold],
    }


def config_rows_changed(baseline: RunManifest, candidate: RunManifest) -> list[_Item]:
    """`compare`'s config rows (moved from `analysis._config_changes`): each of the five part
    fields that differs on a part both runs hold, then each firmware build, code commit, CAD
    revision or config version revision that changed (`revision_changes`), so `compare_runs`
    and `what_changed` agree on a pair."""
    before = {part.entity_id: part for part in baseline.parts}
    keys = ("entity_id", "field", "before", "after")
    rows = [
        dict(
            zip(
                keys, (str(part.entity_id), key, getattr(old, key), getattr(part, key)), strict=True
            )
        )
        for part in candidate.parts
        if (old := before.get(part.entity_id)) is not None
        for key in _COMPARED_FIELDS
        if getattr(old, key) != getattr(part, key)
    ]
    revisions = revision_changes(baseline, candidate)["changed"]
    told = (item for item in revisions if item["what"] in _CONFIG_ROWS)
    rows.extend(
        dict(zip(keys, (r["subject_id"], r["what"], r["before"], r["after"]), strict=True))
        for r in told
    )
    return rows


def _changes_group(word: str, items: Sequence[_Item]) -> _Item:
    """One field's group: its subjects counted once each, at most four names, the runs it was
    recorded in and why not."""
    members: dict[str, _Item] = {}
    for item in items:
        subject = item.get("entity_id") or item.get("subject_id")
        if subject is not None:
            members.setdefault(subject, item)
    names = sorted(str(item.get("name") or "") for item in members.values())
    held = [side for side in _SIDES if any(item.get("recorded_in") == side for item in items)]
    return {
        "what": word,
        "count": len(members),
        "names": [name for name in names if name][:_NAMES_SHOWN],
        "recorded_in": held or ["neither"],
        "reasons": sorted({str(item["reason"]) for item in items if item.get("reason")}),
    }


def _changes_not_recorded(unknown: Iterable[_Item], shared: Sequence[PartEvidence]) -> _Item:
    """Every field the two runs did not both record, one group a field: the revision fields
    with an item, in their order (one neither run told of has its `neither` row), then
    `UNIT_IDENTITY` (of every part both runs hold) always, then any other field with an item,
    by its words. A field both runs recorded, or that applies to neither, has no group."""
    groups: dict[str, list[_Item]] = {word: [] for word in _REVISION_WORDS.values()}
    for item in unknown:
        what = str(item["what"])
        groups.setdefault(_REVISION_WORDS.get(what) or _ITEM_WORDS.get(what, what), []).append(item)
    told = [(word, groups.pop(word)) for word in _REVISION_WORDS.values()]
    fixed = [_changes_group(word, items) for word, items in told if items]
    swapped = [_changes_unknown(UNIT_IDENTITY, p.entity_id, p.name) for p in shared]
    others = [_changes_group(word, groups[word]) for word in sorted(groups)]
    return _changes_capped([*fixed, _changes_group(UNIT_IDENTITY, swapped), *others])


def snapshot_changes(before: RunManifest, after: RunManifest) -> dict[str, Any]:
    """What changed from `before` to `after`, as both runs recorded it (the module docstring)."""
    names = _changes_names(before, after)
    old = {part.entity_id: part for part in before.parts}
    new = {part.entity_id: part for part in after.parts}
    added, removed = _changes_membership(old, new)
    tallies: dict[str, _ChangesTally] = {
        "config_versions": _changes_configs(before, after, names),
        "entity_revisions": _changes_entities(before, after, names),
        **{key: _changes_field(old, new, field) for field, key in (*_PART_FIELDS, _SITE)},
    }
    revisions = revision_changes(before, after)
    unknown = [*(item for tally in tallies.values() for item in tally.unknown)]
    shared = [new[entity_id] for entity_id in old.keys() & new.keys()]
    return {
        "config_versions": _changes_capped(tallies["config_versions"].changed),
        "entity_revisions": _changes_capped(tallies["entity_revisions"].changed),
        "parts_added": _changes_capped(added),
        "parts_removed": _changes_capped(removed),
        **{key: _changes_capped(tallies[key].changed) for _, key in (*_PART_FIELDS, _SITE)},
        "revisions": _changes_capped(revisions["changed"]),
        "unchanged": {
            **{key: tally.unchanged for key, tally in tallies.items()},
            "revisions": revisions["unchanged"],
        },
        "not_recorded": _changes_not_recorded([*unknown, *revisions["not_recorded"]], shared),
    }
