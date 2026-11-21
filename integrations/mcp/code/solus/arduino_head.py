"""Whether a sketch snapshot is a commit's sketch, decided by content: the snapshot's Git
blob ids against the commit's tree listing, read from objects hashed here. Never by the
index, whose flags and cached stat data a sandboxed command can rewrite, nor by an object
Git read unhashed. Shared by the chip read and the flash card."""

from __future__ import annotations

from pathlib import Path

from . import arduino_compile as compiler
from .arduino_toolchain import ArduinoError
from .git_execution import (
    MAX_OUTPUT,
    MAX_TREES,
    TREE,
    GitOperationError,
    Repository,
    object_id,
)


def sketch_entries(repo: Repository, commit: str, sketch: str) -> list[bytes]:
    """One commit's sketch directory as `ls-tree -r -z` entries, or a Git refusal. Built
    from the commit and tree objects themselves, each hashed here against its id, in one
    pass: a check beside `ls-tree` would leave a writer the time between the two."""
    header = repo.verified_object("commit", commit).split(b"\n", 1)[0]
    tree = header.removeprefix(b"tree ").decode("ascii", "replace")
    for part in sketch.encode().split(b"/"):
        below = [oid for mode, name, oid in repo.tree_items(tree) if (mode, name) == (TREE, part)]
        if not below:
            return []
        tree = below[0]
    entries: list[bytes] = []
    pending = [(sketch.encode(), tree)]
    trees = listed = 0
    while pending:
        base, oid = pending.pop()
        trees += 1
        for mode, name, child in repo.tree_items(oid):
            path = base + b"/" + name
            listed += len(path) + len(child) + 14  # what `ls-tree -z` prints for it
            # A tree of trees prints nothing and still costs a run each: both are bounded.
            if listed > MAX_OUTPUT or trees + len(pending) >= MAX_TREES:
                raise GitOperationError("output_too_large")
            if mode == TREE:
                pending.append((path, child))
                continue
            kind = b"commit" if mode == "160000" else b"blob"
            entries.append(b"%s %s %s\t%s" % (mode.zfill(6).encode(), kind, child.encode(), path))
    return entries


def tree_entry(entry: bytes, sketch: str) -> tuple[str, str]:
    """One `ls-tree -z` entry as (path inside the sketch, blob id), or a refusal."""
    metadata, _, raw_path = entry.partition(b"\t")
    try:
        mode, kind, blob = metadata.decode("ascii").split(" ")
        path = raw_path.decode("utf-8")
    except ValueError:
        raise ArduinoError("invalid_sketch") from None
    # Mode 100644 alone: no symlink, no executable, no submodule.
    if (mode, kind) != ("100644", "blob") or not path.startswith(sketch + "/"):
        raise ArduinoError("invalid_sketch")
    relative = path[len(sketch) + 1 :]
    for part in relative.split("/"):
        if part in {"", ".", ".."}:
            raise ArduinoError("invalid_sketch")
        compiler.check_source_name(part)
    if Path(relative).suffix.lower() in compiler.SCRIPT_SUFFIXES:
        raise ArduinoError("invalid_sketch")
    if len(relative) > 512:
        raise ArduinoError("resource_limit")
    return relative, blob


def holds_snapshot(
    entries: list[bytes], oid_length: int, sketch: str, working: compiler.SketchSnapshot
) -> bool | None:
    """Whether a sketch tree listing holds exactly the snapshot's files, by Git blob id.
    None when it holds the snapshot's blobs under an entry the snapshot rules refuse."""
    blobs = {path: object_id(oid_length, b"blob", body) for path, body in working.files.items()}
    try:
        tree = dict(tree_entry(entry, sketch) for entry in entries)
    except ArduinoError:
        # The tree records a mode, the working copy has the mode on disk: with
        # core.fileMode or core.symlinks off a clean file can be refused here alone.
        return None if _raw_tree(entries, sketch) == blobs else False
    return len(tree) == len(entries) and tree == blobs


def same_as_head(
    repo: Repository, head: str, sketch: str, working: compiler.SketchSnapshot
) -> bool | None:
    """Whether HEAD's sketch tree holds exactly the working copy's files, decided from Git
    blob ids alone, for a HEAD whose snapshot was refused. None when the listing cannot
    be read either, or holds the working copy's blobs under an entry the snapshot rules
    refuse: HEAD stays not comparable, and nothing shows the working copy differs."""
    try:
        entries = sketch_entries(repo, head, sketch)
    except GitOperationError:
        return None
    return holds_snapshot(entries, repo.oid_length, sketch, working)


def _raw_tree(entries: list[bytes], sketch: str) -> dict[str, str]:
    """The listing's path-to-blob-id map without the snapshot's mode and name rules."""
    tree: dict[str, str] = {}
    for entry in entries:
        metadata, _, raw_path = entry.partition(b"\t")
        fields = metadata.decode("ascii", "replace").split(" ")
        path = raw_path.decode("utf-8", "replace")
        if len(fields) == 3 and fields[1] == "blob" and path.startswith(sketch + "/"):
            tree[path[len(sketch) + 1 :]] = fields[2]
    return tree
