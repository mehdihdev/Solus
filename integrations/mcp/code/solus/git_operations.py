"""State-bound Git observations and complete commit/push approval plans."""

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from .git_execution import (
    MAX_TREES,
    NESTED_UNINSPECTED,
    TREE,
    GitOperationError,
    Repository,
    fingerprint,
)


class GitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class GitLogArgs(GitArgs):
    limit: int = Field(default=10, ge=1, le=50)


class GitDiffArgs(GitArgs):
    scope: Literal["staged", "unstaged"]
    paths: list[str] | None = Field(default=None, max_length=32)


class GitCommitArgs(GitArgs):
    message: str = Field(min_length=1, max_length=1000)
    expected_head: str
    expected_index_fingerprint: str = Field(pattern=r"^[0-9a-f]{16}(?::[0-9a-f]{16}){3}$")
    dry_run: StrictBool = False


class GitPushArgs(GitArgs):
    remote: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    branch: str = Field(min_length=1, max_length=200)
    expected_head: str
    expected_remote_head: str | None
    dry_run: StrictBool = False


def _validate(model: type[GitArgs], values: dict[str, Any]) -> GitArgs:
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        raise GitOperationError("invalid_arguments") from exc


def _text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise GitOperationError("unsupported_encoding") from exc


def _paths(root: Path, paths: list[str] | None) -> list[str]:
    for value in paths or []:
        if not value or len(value) > 512 or "\\" in value or any(ord(c) < 32 for c in value):
            raise GitOperationError("invalid_path")
        parts = value.split("/")
        if (
            any(p in ("", ".", "..", ".git") or p.startswith("-") for p in parts)
            or PurePosixPath(value).is_absolute()
        ):
            raise GitOperationError("invalid_path")
        if (root / value).resolve().is_relative_to(root.resolve()) is False:
            raise GitOperationError("invalid_path")
        for i in range(1, len(parts) + 1):
            if root.joinpath(*parts[:i]).is_symlink():
                raise GitOperationError("invalid_path")
    return paths or []


DIFF = [
    "diff",
    NESTED_UNINSPECTED,
    "--submodule=short",  # a nested repository entry is two ids, never a run inside it
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--no-color",
    "--full-index",
    "--binary",
]


def _diff(repo: Repository, scope: str, paths: list[str] | None = None) -> bytes:
    """The staged diff runs detached from the linked folder, so no hunk is of a working
    file the index's stat data was made to match. Its blobs are still read unhashed: only
    the commit's readback binds a card's hunks to hashed bytes."""
    staged = scope == "staged"
    cached = ["--cached"] if staged else []
    return repo.run([*DIFF, *cached, "--", *_paths(repo.root, paths)], detached=staged)


def _status(repo: Repository) -> dict[str, Any]:
    staged, unstaged, untracked, conflicts = [], [], [], []
    data = repo.run(
        [
            *("-c", "status.renames=false"),
            *("status", NESTED_UNINSPECTED, "--porcelain=v1", "-z", "--untracked-files=all"),
        ]
    )
    for raw in data.split(b"\0"):
        if not raw:
            continue
        status, path = raw[:2], _text(raw[3:])
        if status == b"??":
            untracked.append(path)
        elif status in (b"DD", b"AU", b"UD", b"UA", b"DU", b"AA", b"UU"):
            conflicts.append(path)
        else:
            if status[:1] != b" ":
                staged.append(path)
            if status[1:] != b" ":
                unstaged.append(path)
    return dict(
        ok=True,
        branch=_text(
            repo.run(["symbolic-ref", "--quiet", "--short", "HEAD"], allow_failure=True)
        ).strip()
        or None,
        head=repo.head(),
        index_fingerprint=repo.index_fingerprint(),
        staged=staged,
        unstaged=unstaged,
        untracked=untracked,
        conflicts=conflicts,
        truncated=False,
    )


def git_status(root: Path) -> dict[str, Any]:
    result = _status(Repository(root))
    while len(json.dumps(result).encode()) > 16 * 1024:
        longest = max(
            ("staged", "unstaged", "untracked", "conflicts"), key=lambda key: len(result[key])
        )
        if not result[longest]:
            raise GitOperationError("output_too_large")
        result[longest].pop()
        result["truncated"] = True
    return result


def git_log(root: Path, limit: int = 10) -> dict[str, Any]:
    _validate(GitLogArgs, {"limit": limit})
    repo = Repository(root)
    rows = repo.run(["log", f"--max-count={limit}", "--format=%H%x00%s%x00%aI%x00"])
    commits = []
    parts = rows.split(b"\0")
    for i in range(0, len(parts) - 2, 3):
        commits.append(
            dict(
                oid=_text(parts[i]).strip(),
                subject=_text(parts[i + 1]),
                authored_at=_text(parts[i + 2]),
            )
        )
    result = dict(ok=True, commits=commits, truncated=False)
    while len(json.dumps(result).encode()) > 16 * 1024:
        commits.pop()
        result["truncated"] = True
    return result


def git_diff(root: Path, scope: str, paths: list[str] | None = None) -> dict[str, Any]:
    _validate(GitDiffArgs, {"scope": scope, "paths": paths})
    raw = _diff(Repository(root), scope, paths)
    return dict(
        ok=True, diff=raw[:15000].decode("utf-8", errors="replace"), truncated=len(raw) > 15000
    )


def _rows(label: str, text: str) -> list[dict[str, Any]]:
    # Fixed chunks preserve all whitespace and characters, including a full long line.
    return [
        dict(
            label=label if i == 0 else label + " (continued)", before=None, after=text[i : i + 400]
        )
        for i in range(0, len(text), 400)
    ]


def _plan(rows: list[dict[str, Any]], state: dict[str, Any]) -> dict[str, Any]:
    digest = fingerprint(json.dumps(state, sort_keys=True, ensure_ascii=False).encode())
    rows.append(dict(label="Plan fingerprint", before=None, after=digest))
    if len(rows) > 40 or any(
        len(value) > 400 for row in rows for value in row.values() if isinstance(value, str)
    ):
        raise GitOperationError("preview_too_large")
    return dict(ok=True, dry_run=True, preview=rows, fingerprint=digest)


def _commit_plan(
    repo: Repository, message: str, head: str, index: str
) -> tuple[dict[str, Any], tuple[bytes, list[str]]]:
    """The commit card, and what it shows as staged: the patch and the Staged paths."""
    repo.mutation_ready()
    repo.check_oid(head)
    state = _status(repo)
    if state["head"] != head or state["index_fingerprint"] != index:
        raise GitOperationError("stale_state")
    patch = _diff(repo, "staged")
    if not patch:
        raise GitOperationError("nothing_staged")
    rows = [
        dict(label="Branch", before=repo.symbolic_ref(), after=repo.symbolic_ref()),
        dict(label="HEAD", before=head, after="new commit"),
        dict(label="Index fingerprint", before=index, after=index),
    ]
    for path in state["staged"]:
        _paths(repo.root, [path])
        rows.extend(_rows("Staged path", path))
    rows.extend(_rows("Message", message))
    rows.extend(_rows("Complete staged diff", _text(patch)))
    return _plan(
        rows,
        dict(
            identity=repo.state_identity(),
            head=head,
            index=index,
            message=message,
            patch=_text(patch),
            staged=state["staged"],
        ),
    ), (patch, state["staged"])


def _written(repo: Repository, args: list[str]) -> str:
    """The id of the object one confined plumbing run wrote."""
    value = _text(repo.run(args, confined=True)).strip()
    repo.check_oid(value)
    return value


Side = tuple[str, str] | None  # one side of a changed path: (mode, blob id), or absent
Section = tuple[bytes, list[bytes]]  # one file of a patch: its `diff --git` line, its headers

LINK = "160000"  # a nested repository entry: it names a commit this store does not hold
CARD_HEADERS = (b"index ", b"old mode ", b"new mode ", b"new file mode ", b"deleted file mode ")


def _entries(repo: Repository, tree: str | None) -> dict[bytes, tuple[str, str]]:
    """One verified tree as name -> (mode, id); an absent tree holds nothing."""
    items = repo.tree_items(tree) if tree else []
    entries = {name: (mode, oid) for mode, name, oid in items}
    if len(entries) != len(items):
        raise GitOperationError("git_failed")
    return entries


def _changes(repo: Repository, old: str, new: str) -> dict[bytes, tuple[Side, Side]]:
    """Every path whose file differs between two trees, with both sides. Read from tree
    objects hashed here, descending only where the two sides differ, and every changed
    blob is hashed too: Git's own diff reads objects unhashed and finds a commit's tree
    through the commit-graph, and a sandboxed command can write both."""
    changed: dict[bytes, tuple[Side, Side]] = {}
    pending: list[tuple[bytes, str | None, str | None]] = [(b"", old, new)]
    trees = 0
    while pending:
        base, *pair = pending.pop()
        trees += 2
        if trees > MAX_TREES:
            raise GitOperationError("output_too_large")
        before, after = (_entries(repo, tree) for tree in pair)
        for name in before.keys() | after.keys():
            sides = (before.get(name), after.get(name))
            if sides[0] == sides[1]:
                continue
            below = [side[1] if side and side[0] == TREE else None for side in sides]
            if any(below):
                pending.append((base + name + b"/", below[0], below[1]))
            files = [side if side and side[0] != TREE else None for side in sides]
            if files[0] != files[1]:
                changed[base + name] = (files[0], files[1])
    for side in {side for sides in changed.values() for side in sides if side}:
        if side[0] != LINK:
            repo.verified_object("blob", side[1])
    return changed


def _file_line(path: bytes) -> bytes:
    """The `diff --git` line Git prints for one path, quoted the way Git quotes it."""
    if not any(byte in b'"\\' or byte < 0x20 or byte >= 0x7F for byte in path):
        return b"diff --git a/" + path + b" b/" + path
    quoted = b"".join(
        b"\\" + bytes([byte])
        if byte in b'"\\'
        else b"\\%03o" % byte
        if byte < 0x20 or byte >= 0x7F
        else bytes([byte])
        for byte in path
    )
    return b'diff --git "a/' + quoted + b'" "b/' + quoted + b'"'


def _sections(changed: dict[bytes, tuple[Side, Side]], zero: str) -> list[Section]:
    """What a `--full-index --no-renames` patch says of each change, hunks aside."""
    sections: list[tuple[bytes, list[str]]] = []
    for path, (old, new) in changed.items():
        line = _file_line(path)
        if old and new and old[0][:2] == new[0][:2]:  # both files, or both links
            if old[0] == new[0]:
                sections.append((line, [f"index {old[1]}..{new[1]} {new[0]}"]))
                continue
            content = [f"index {old[1]}..{new[1]}"] if old[1] != new[1] else []
            sections.append((line, [f"old mode {old[0]}", f"new mode {new[0]}", *content]))
            continue
        if old:
            sections.append((line, [f"deleted file mode {old[0]}", f"index {old[1]}..{zero}"]))
        if new:
            sections.append((line, [f"new file mode {new[0]}", f"index {zero}..{new[1]}"]))
    return [(line, [header.encode() for header in headers]) for line, headers in sections]


def _card_sections(patch: bytes) -> list[Section]:
    """The same reading of the patch the card showed. A hunk or binary line never starts
    with one of these words: each carries its own first character."""
    sections: list[Section] = []
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            sections.append((line, []))
        elif sections and line.startswith(CARD_HEADERS):
            sections[-1][1].append(line)
    return sections


def _is_planned_commit(
    repo: Repository,
    new: str,
    tree: str,
    parent: str,
    person: bytes,
    message: str,
    card: tuple[bytes, list[str]],
) -> bool:
    """Whether a commit object is the one the card showed: the tree just written, exactly
    one parent, the validated identity as author and committer, no other header, the
    message, and a change from the parent's tree that is the card's patch and Staged
    paths: every path with its modes and blob ids, decided from objects hashed here, and
    then the full patch, hunks included, as Git's diff of those two trees."""
    header, _, body = repo.verified_object("commit", new).partition(b"\n\n")
    fields = header.split(b"\n")
    if not (
        len(fields) == 4
        and fields[0] == b"tree " + tree.encode()
        and fields[1] == b"parent " + parent.encode()
        and fields[2].rsplit(b" ", 2)[0] == b"author " + person
        and fields[3].rsplit(b" ", 2)[0] == b"committer " + person
        and body == (message if message.endswith("\n") else message + "\n").encode()
    ):
        return False
    line = repo.verified_object("commit", parent).split(b"\n", 1)[0]
    base = line.removeprefix(b"tree ").decode("ascii", "replace")
    changed = _changes(repo, base, tree)
    patch, staged = card
    if sorted(_sections(changed, "0" * repo.oid_length)) != sorted(_card_sections(patch)) or sorted(
        _text(path) for path in changed
    ) != sorted(staged):
        return False
    # The hunks too. The ids above are genuine even when the card's hunks were of other
    # bytes, so the card's whole patch must be the diff of the two trees: tree ids, so no
    # commit-graph is consulted, and from an object store that holds only what was hashed
    # just above, so neither a working file nor another pack's bytes stand in for a blob.
    repo.check_oid(base)
    return repo.run([*DIFF, base, tree, "--"], hashed=True) == patch


def git_commit(
    root: Path,
    message: str,
    expected_head: str,
    expected_index_fingerprint: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    _validate(
        GitCommitArgs,
        dict(
            message=message,
            expected_head=expected_head,
            expected_index_fingerprint=expected_index_fingerprint,
            dry_run=dry_run,
        ),
    )
    if not message.strip() or "\0" in message:
        raise GitOperationError("invalid_arguments")
    repo = Repository(root)
    initial_branch = repo.symbolic_ref()
    plan, _ = _commit_plan(repo, message, expected_head, expected_index_fingerprint)
    if dry_run:
        return plan
    with repo.locked():
        current, card = _commit_plan(repo, message, expected_head, expected_index_fingerprint)
        if current != plan:
            raise GitOperationError("stale_state")
        if repo.symbolic_ref() != initial_branch:
            raise GitOperationError("stale_state")
        # Who the validated configuration names, without the date. Nothing is written yet.
        person = repo.run(["var", "GIT_COMMITTER_IDENT"]).strip().rsplit(b" ", 2)[0]
        try:
            # Plumbing, not `git commit`: it reads no MERGE_HEAD, CHERRY_PICK_HEAD,
            # REVERT_HEAD or sequencer state, so nothing planted in .git after the last
            # check adds a parent or names another author. It runs no commit hook either.
            tree = _written(repo, ["write-tree"])
            new = _written(repo, ["commit-tree", "-p", expected_head, "-m", message, tree])
            # The second check, before the branch moves, on objects hashed here: a commit
            # whose headers, message or changed files are not the card's never becomes HEAD.
            if not _is_planned_commit(repo, new, tree, expected_head, person, message, card):
                raise GitOperationError("readback_mismatch")
            subject = "commit: " + message.split("\n", 1)[0]
            repo.run(
                ["update-ref", "-m", subject, initial_branch, new, expected_head], confined=True
            )
            if repo.head() != new or repo.symbolic_ref() != initial_branch:
                raise GitOperationError("readback_mismatch")
        except GitOperationError:
            return dict(
                ok=False,
                changed=None,
                exit_code=None,
                output="Commit outcome could not be verified",
                uncertain=True,
            )
    return dict(
        ok=True,
        changed=True,
        exit_code=0,
        output="Commit verified",
        head=new,
        parent=expected_head,
        uncertain=False,
    )


def _remote(repo: Repository, remote: str) -> tuple[str, str]:
    raw = repo.run(["config", "--local", "--no-includes", "--get-all", "remote." + remote + ".url"])
    urls = _text(raw).splitlines()
    if len(urls) != 1:
        raise GitOperationError("unsupported_transport")
    url = urls[0]
    if url.startswith("https://"):
        raise GitOperationError("authentication_unavailable")
    if url.startswith("ssh://"):
        parsed = urlsplit(url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise GitOperationError("unsupported_transport") from exc
        if (
            parsed.username != "git"
            or parsed.password
            or port not in (None, 22)
            or parsed.query
            or parsed.fragment
        ):
            raise GitOperationError("unsupported_transport")
        host, path = parsed.hostname, parsed.path.lstrip("/")
    else:
        match = re.fullmatch(r"git@([^:]+):(.+)", url)
        if not match:
            raise GitOperationError("unsupported_transport")
        host, path = match.groups()
    if host not in ("github.com", "gitlab.com") or not re.fullmatch(
        r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+(?:\.git)?", path
    ):
        raise GitOperationError("unsupported_transport")
    return url, host + "/" + path


def _tip(repo: Repository, url: str, branch: str) -> str | None:
    raw = repo.run(["ls-remote", "--refs", "--", url, "refs/heads/" + branch], network=True)
    if not raw:
        return None
    rows = raw.splitlines()
    if len(rows) != 1:
        raise GitOperationError("invalid_remote_state")
    oid, ref = rows[0].split(b"\t", 1)
    value = _text(oid)
    repo.check_oid(value)
    if _text(ref) != "refs/heads/" + branch:
        raise GitOperationError("invalid_remote_state")
    return value


def _push_plan(
    repo: Repository, remote: str, branch: str, head: str, expected_tip: str | None
) -> tuple[dict[str, Any], str]:
    repo.mutation_ready()
    repo.check_oid(head)
    if expected_tip is not None:
        repo.check_oid(expected_tip)
    if repo.head() != head:
        raise GitOperationError("stale_state")
    if branch.startswith("-") or any(ord(c) < 32 for c in branch):
        raise GitOperationError("invalid_branch")
    repo.run(["check-ref-format", "refs/heads/" + branch])
    if _text(repo.run(["rev-parse", "refs/heads/" + branch])).strip() != head:
        raise GitOperationError("stale_state")
    url, destination = _remote(repo, remote)
    if _tip(repo, url, branch) != expected_tip:
        raise GitOperationError("stale_remote")
    if expected_tip:
        # A missing remote object cannot prove ancestry; never fetch implicitly.
        repo.run(["merge-base", "--is-ancestor", expected_tip, head])
    outgoing = repo.run(
        ["log", "--format=%H %s", head, *(["^" + expected_tip] if expected_tip else [])]
    )
    rows = [
        dict(label="Destination", before=None, after=destination),
        dict(label="Branch", before=None, after=branch),
        dict(label="Remote HEAD", before=expected_tip, after=head),
    ]
    rows.extend(_rows("Outgoing commits", _text(outgoing)))
    return _plan(
        rows,
        dict(
            identity=repo.state_identity(),
            head=head,
            remote_head=expected_tip,
            destination=destination,
            branch=branch,
            outgoing=_text(outgoing),
        ),
    ), url


def git_push(
    root: Path,
    remote: str,
    branch: str,
    expected_head: str,
    expected_remote_head: str | None,
    dry_run: bool = False,
) -> dict[str, Any]:
    _validate(
        GitPushArgs,
        dict(
            remote=remote,
            branch=branch,
            expected_head=expected_head,
            expected_remote_head=expected_remote_head,
            dry_run=dry_run,
        ),
    )
    repo = Repository(root)
    plan, _ = _push_plan(repo, remote, branch, expected_head, expected_remote_head)
    if dry_run:
        return plan
    with repo.locked():
        current, url = _push_plan(repo, remote, branch, expected_head, expected_remote_head)
        if current != plan:
            raise GitOperationError("stale_state")
        try:
            repo.run(
                [
                    "push",
                    "--no-verify",
                    "--porcelain",
                    "--",
                    url,
                    expected_head + ":refs/heads/" + branch,
                ],
                network=True,
            )
            if _tip(repo, url, branch) != expected_head:
                raise GitOperationError("readback_mismatch")
        except GitOperationError:
            return dict(
                ok=False,
                changed=None,
                exit_code=None,
                output="Push outcome could not be verified",
                uncertain=True,
            )
    return dict(
        ok=True,
        changed=expected_head != expected_remote_head,
        exit_code=0,
        output="Push verified",
        head=expected_head,
        remote_head=expected_head,
        uncertain=False,
    )
