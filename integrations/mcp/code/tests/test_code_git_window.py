"""SOLUSDEV-326 T31 — what a sandboxed command writes into `.git` after
`Repository.validate` has passed never makes the fixed Git runtime run a program, reach a
transport or dial another host (docs/api/code-git-development.md, Boundaries and implicit
execution). Every planted program is a marker that only logs; no network is used."""

import gc
import hashlib
import os
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType

import pytest

from code_paths import overlay_module  # isort: skip

execution = overlay_module("git_execution")
git = overlay_module("git_operations")
chip = overlay_module("arduino_chip")
arduino_head = overlay_module("arduino_head")
compiler = overlay_module("arduino_compile")
upload = overlay_module("arduino_upload")
sandbox = overlay_module("sandbox")

REAL_VALIDATE = execution.Repository.validate
URL = "git@github.com:solus/probe.git"


def command(root: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(  # noqa: S603 — the pinned Git binary on a disposable repository
        ["/usr/bin/git", "-C", str(root), *args],
        input=stdin,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def marker(path: Path, log: Path) -> Path:
    """A program that only records its arguments in `log` and fails."""
    path.write_text(f'#!/bin/sh\necho "$*" >> {log}\nexit 1\n')
    path.chmod(0o755)
    return path


def launches(log: Path) -> list[str]:
    """Every launch a marker recorded since the last call."""
    lines = log.read_text().splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    return lines


class Window:
    """A committed sketch repository and a marker program that records every launch."""

    def __init__(self, base: Path, object_format: str = "sha1") -> None:
        self.root = base / "repo"
        self.log = base / "marks.log"
        self.object_format = object_format
        (self.root / "Sensor").mkdir(parents=True)
        self.mark = marker(base / "mark", self.log)
        (self.root / "Sensor/Sensor.ino").write_text("void setup() {}\nvoid loop() {}\n")
        (self.root / "Sensor/extra.h").write_text("#define EXTRA 1\n")
        command(self.root, "init", "-b", "main", f"--object-format={object_format}")
        self.config(("user.name", "Fixture Author"), ("user.email", "fixture@example.invalid"))
        command(self.root, "add", "-A")
        command(self.root, "commit", "-m", "Sensor")

    def config(self, *pairs: tuple[str, str]) -> None:
        for key, value in pairs:
            command(self.root, "config", "--add", key, value)

    def stage(self, value: int = 2) -> None:
        (self.root / "Sensor/extra.h").write_text(f"#define EXTRA {value}\n")
        command(self.root, "add", "-A")

    def edit(self) -> None:
        """An unstaged change, so an unstaged diff has content to read."""
        (self.root / "Sensor/Sensor.ino").write_text("void setup() {}\nvoid loop() { int a; }\n")

    def reads(self) -> list[str]:
        """Every read tool, the chip read and the upload's Commit row, on the repository as
        it is. Returns the refusal codes: a refused read is not a launch."""
        refused: list[str] = []
        for read in (
            lambda: git.git_status(self.root),
            lambda: git.git_diff(self.root, "staged"),
            lambda: git.git_diff(self.root, "unstaged"),
            lambda: git.git_diff(self.root, "unstaged", ["Sensor"]),
            lambda: git.git_log(self.root),
            self.candidates,
            self.commit_row,
        ):
            try:
                read()
            except git.GitOperationError as exc:
                refused.append(str(exc))
        return refused

    def arguments(self) -> dict[str, str]:
        """What a commit of the staged change takes."""
        state = git.git_status(self.root)
        return {
            "message": "Reviewed",
            "expected_head": state["head"],
            "expected_index_fingerprint": state["index_fingerprint"],
        }

    def marks(self) -> list[str]:
        """Every launch since the last call."""
        return launches(self.log)

    def candidates(self) -> list[tuple[str, str | None]]:
        found = chip.chip_candidates(self.root, "Sensor", time.monotonic() + 60)[1]
        return [(candidate.label, candidate.reason) for candidate in found]

    def commit_row(self, snapshot: object = None) -> tuple[str, str | None]:
        """The flash card's Commit row for `snapshot`, or the sketch as it is on disk."""
        snapshot = snapshot or compiler.read_sketch(self.root, "Sensor")
        return upload._commit_state(self.root, "Sensor", snapshot)  # type: ignore[no-any-return]


@pytest.fixture(params=["sha1", "sha256"])
def window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Window:
    """Validation is a no-op: whatever a test plants is what was written after it passed.
    Every test runs in a repository of each object format the fork accepts."""
    bench = Window(tmp_path, request.param)
    monkeypatch.setattr(execution.Repository, "validate", lambda self: None)
    return bench


def test_configured_hooks_never_run_in_a_commit(window: Window) -> None:
    window.stage()
    arguments = window.arguments()
    for event in (
        "pre-commit",
        "prepare-commit-msg",
        "commit-msg",
        "post-commit",
        "reference-transaction",
        "post-index-change",
    ):
        window.config(("hook.probe.event", event))
    window.config(("hook.probe.command", str(window.mark)))
    window.marks()
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    assert window.marks() == []


def test_every_githooks_event_is_disabled_on_every_run(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def observe(argv: list[str], **kwargs: object) -> None:
        seen.extend(argv)
        raise OSError("fixture runs nothing")

    monkeypatch.setattr(execution.subprocess, "Popen", observe)
    repo = execution.Repository.__new__(execution.Repository)
    repo.root, repo.binary, repo.used = Path("/"), "/usr/bin/git", 0
    with pytest.raises(execution.GitOperationError):
        repo.run(["status"])
    disabled = {
        option.removeprefix("hook.").removesuffix(".enabled=false")
        for option in seen
        if option.startswith("hook.")
    }
    # The 28 events githooks(5) lists in Git 2.56.
    assert len(disabled) == 28 and {"pre-commit", "post-index-change", "pre-push"} <= disabled


def test_signature_program_never_runs_for_a_read(window: Window) -> None:
    first = command(window.root, "rev-parse", "HEAD")
    # The signed commit changes the sketch, or the chip read's `log -- Sensor` never shows it.
    window.stage()
    tree = command(window.root, "write-tree")
    person = "Fixture Author <fixture@example.invalid> 1700000000 +0000"
    body = (
        f"tree {tree}\nparent {first}\nauthor {person}\ncommitter {person}\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQEzBAABCAAdFiEE\n"
        " -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    signed = command(window.root, "hash-object", "-t", "commit", "-w", "--stdin", stdin=body)
    command(window.root, "update-ref", "refs/heads/main", signed)
    window.config(("log.showSignature", "true"), ("gpg.program", str(window.mark)))
    assert git.git_log(window.root)["commits"][0]["oid"] == signed
    assert window.candidates() == [(f"HEAD {signed[:12]}", None), (first[:12], None)]
    window.stage(3)
    window.edit()
    assert git.git_diff(window.root, "staged")["diff"] and window.reads() == []
    assert window.marks() == []


def test_chip_read_log_names_no_signature_display_on_its_command_line(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs: list[list[str]] = []
    real = execution.Repository.run

    def observe(self: object, args: list[str], **kwargs: object) -> bytes:
        if args[0] == "log":
            logs.append(args)
        return bytes(real(self, args, **kwargs))

    monkeypatch.setattr(execution.Repository, "run", observe)
    assert window.candidates()
    assert logs and all("--no-show-signature" in args for args in logs)


def test_missing_object_never_starts_a_promisor_fetch(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    blob = command(window.root, "rev-parse", "HEAD:Sensor/extra.h")
    (window.root / ".git/objects" / blob[:2] / blob[2:]).unlink()
    window.config(
        ("extensions.partialClone", "origin"),
        ("remote.origin.url", "ssh://git@127.0.0.1/x.git"),
        ("remote.origin.promisor", "true"),
        ("core.sshCommand", str(window.mark)),
    )
    command(window.root, "config", "core.repositoryformatversion", "1")
    # GIT_SSH_COMMAND outranks core.sshCommand: it is what a fetch that got as far as the
    # transport would launch. The marker dials nothing.
    monkeypatch.setattr(execution, "SSH_COMMAND", str(window.mark))
    head = command(window.root, "rev-parse", "HEAD")
    # The blob cannot be read; the listing still shows the working copy is HEAD's.
    assert window.candidates() == [(f"HEAD {head[:12]}", None)]
    repo = execution.Repository(window.root)
    assert repo.run(["cat-file", "blob", blob], allow_failure=True) == b""
    if os.access("/usr/bin/ssh", os.X_OK):
        # A run that may use ssh: only the lazy-fetch switch stands between it and the remote.
        assert repo.run(["cat-file", "blob", blob], allow_failure=True, network=True) == b""
    # An unstaged diff of a file whose index blob is missing is the read that needs the object.
    (window.root / "Sensor/extra.h").write_text("#define EXTRA 2\n")
    assert window.reads() == ["git_failed", "git_failed"]
    assert window.marks() == []


def test_local_protocol_permission_never_opens_another_transport(window: Window) -> None:
    window.config(
        ("remote.origin.url", URL),
        (f"url.ext::{window.mark} x .insteadOf", "git@github.com:"),
        ("protocol.ext.allow", "always"),
    )
    head = command(window.root, "rev-parse", "HEAD")
    with pytest.raises(git.GitOperationError, match="git_failed"):
        git.git_push(window.root, "origin", "main", head, None, dry_run=True)
    assert window.marks() == []


def _hooks(window: Window, directory: Path) -> str:
    """A marker hook for every githooks(5) event."""
    directory.mkdir(exist_ok=True)
    for event in execution.HOOK_EVENTS:
        marker(directory / event, window.log)
    return str(directory)


@pytest.mark.parametrize(
    "key",
    [
        "core.fsmonitor",
        "diff.external",
        "diff.probe.textconv",
        "core.pager",
        "core.askPass",
        "credential.helper",
        "core.hooksPath",
        ".git/hooks",  # no key: hook scripts written into the repository itself
    ],
)
def test_audited_program_key_never_runs_for_a_read_a_commit_or_a_push_plan(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    """One program-naming key (or hook directory) inside the configuration every run reads."""
    window.stage()
    window.edit()
    later = time.time() + 60
    os.utime(window.root / "Sensor/extra.h", (later, later))  # stat-dirty: hashed again
    window.config(("remote.origin.url", URL))
    if key == ".git/hooks":
        _hooks(window, window.root / ".git/hooks")
    else:
        program = _hooks(window, tmp_path / "hooks") if key == "core.hooksPath" else window.mark
        window.config((key, str(program)))
    if key == "diff.probe.textconv":
        (window.root / ".git/info/attributes").write_text("* diff=probe\n")
        (window.root / ".gitattributes").write_text("* diff=probe\n")
    dialled = tmp_path / "dialled.log"
    monkeypatch.setattr(execution, "SSH_COMMAND", str(marker(tmp_path / "ssh", dialled)))
    window.marks()
    assert window.reads() == []
    arguments = window.arguments()  # after the reads: an unstaged diff refreshes the index
    assert git.git_commit(window.root, **arguments, dry_run=True)["ok"]
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    with pytest.raises(git.GitOperationError, match="git_failed"):  # the marker dials nothing
        git.git_push(window.root, "origin", "main", result["head"], None, dry_run=True)
    assert window.marks() == []
    reached = launches(dialled)
    assert reached and all("git@github.com" in line for line in reached)


def test_private_attributes_never_run_a_filter(window: Window) -> None:
    window.stage()
    (window.root / ".git/info/attributes").write_text("* filter=probe\n")
    window.config(("filter.probe.clean", str(window.mark)))
    later = time.time() + 60
    for name in ("Sensor.ino", "extra.h"):  # stat-dirty: Git hashes the content again
        os.utime(window.root / "Sensor" / name, (later, later))
    window.marks()
    assert git.git_status(window.root)["staged"] == ["Sensor/extra.h"]
    assert git.git_diff(window.root, "unstaged")["ok"]
    assert window.commit_row()[0].endswith("uncommitted changes in Sensor")
    # After the reads: an unstaged diff of stat-dirty files refreshes the index.
    assert git.git_commit(window.root, **window.arguments())["ok"]
    assert window.marks() == []


def test_working_tree_attributes_written_after_validation_never_run_a_filter(
    window: Window,
) -> None:
    (window.root / ".gitattributes").write_text("* filter=probe\n")
    window.config(("filter.probe.clean", str(window.mark)))
    later = time.time() + 60
    os.utime(window.root / "Sensor/Sensor.ino", (later, later))
    window.marks()
    assert git.git_status(window.root)["untracked"] == [".gitattributes"]
    assert git.git_diff(window.root, "unstaged")["ok"] and window.reads() == []
    assert window.marks() == []


def test_attribute_source_is_the_null_id_of_the_repository_s_object_format(
    window: Window,
) -> None:
    """A null id of the other format's length is no attribute source Git falls back from:
    the run that would read attributes fails, and never reads the working tree's."""
    (window.root / ".gitattributes").write_text("* filter=probe\n")
    window.config(("filter.probe.clean", str(window.mark)))
    later = time.time() + 60
    os.utime(window.root / "Sensor/Sensor.ino", (later, later))
    window.marks()
    repo = execution.Repository(window.root)
    assert repo.oid_length == {"sha1": 40, "sha256": 64}[window.object_format]
    assert b".gitattributes" in repo.run(["status", "--porcelain"])
    for wrong in (104 - repo.oid_length, 0):
        repo.oid_length = wrong
        with pytest.raises(execution.GitOperationError, match="git_failed"):
            repo.run(["status", "--porcelain"])
    assert window.marks() == []


@pytest.mark.parametrize("modules", ["none", "working tree", "index only"])
def test_nested_repository_entry_never_runs_that_repository_s_programs(
    window: Window, modules: str
) -> None:
    """`.gitmodules` (working tree, or only the index) may ask for the nested repository to
    be inspected: `submodule.<name>.ignore` outranks the `diff.ignoreSubmodules` default."""
    nested = Window(window.root / "Sensor/nested", window.object_format)
    nested.config(("filter.probe.clean", str(window.mark)))
    (nested.root / ".git/info/attributes").write_text("* filter=probe\n")
    later = time.time() + 60
    os.utime(nested.root / "Sensor/Sensor.ino", (later, later))
    path = "Sensor/nested/repo"
    entry = "160000," + command(nested.root, "rev-parse", "HEAD") + "," + path
    command(window.root, "update-index", "--add", "--cacheinfo", entry)
    asked = f'[submodule "nested"]\n\tpath = {path}\n\turl = ./nested\n\tignore = none\n'
    if modules == "working tree":
        (window.root / ".gitmodules").write_text(asked)
    elif modules == "index only":
        blob = command(window.root, "hash-object", "-w", "--stdin", stdin=asked)
        command(window.root, "update-index", "--add", "--cacheinfo", f"100644,{blob},.gitmodules")
    window.marks()
    assert path in git.git_status(window.root)["staged"]
    assert git.git_diff(window.root, "unstaged")["ok"]
    assert git.git_commit(window.root, **window.arguments(), dry_run=True)["ok"]
    # A sketch that holds a repository is refused before any card: the row's own Git runs
    # are what is under test, over a stand-in snapshot.
    stand_in = compiler.SketchSnapshot(MappingProxyType({"Sensor.ino": b""}), "", (0, 0, 0, 0))
    assert window.commit_row(stand_in)[1] is not None
    assert window.marks() == []


def test_every_status_and_diff_run_ignores_nested_repositories_on_its_command_line(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command-line flag is the one thing `.gitmodules` and configuration cannot outrank."""
    window.stage()
    seen: list[list[str]] = []
    detached: list[list[str]] = []
    hashed: list[list[str]] = []
    real = execution.Repository.run

    def observe(self: object, args: list[str], **kwargs: object) -> object:
        seen.append(args)
        if kwargs.get("detached") or kwargs.get("hashed"):  # a hashed run is detached too
            detached.append(args)
        if kwargs.get("hashed"):
            hashed.append(args)
        return real(self, args, **kwargs)

    monkeypatch.setattr(execution.Repository, "run", observe)
    arguments = window.arguments()
    git.git_diff(window.root, "staged")
    git.git_diff(window.root, "unstaged", ["Sensor/extra.h"])
    assert git.git_commit(window.root, **arguments)["ok"]  # its two plans
    inspecting = [args for args in seen if {"status", "diff"} & set(args)]
    assert len(inspecting) == 8  # the readback asks Git for one diff, of two trees
    # After commit-tree every object is read by kind and id, and hashed; the one diff
    # comes last of them, names the two trees by id and no commit, and reads no index.
    after = seen[next(i for i, args in enumerate(seen) if args[0] == "commit-tree") + 1 :]
    assert {args[0] for args in after} == {
        "cat-file",
        "diff",
        "update-ref",
        "rev-parse",
        "symbolic-ref",
    }
    readback = next(args for args in after if args[0] == "diff")
    trees = [command(window.root, "rev-parse", name + "^{tree}") for name in ("HEAD~1", "HEAD")]
    assert readback[-3:] == [*trees, "--"] and "--cached" not in readback
    assert after.index(readback) < next(i for i, a in enumerate(after) if a[0] == "update-ref")
    assert not any(args[0] == "cat-file" for args in after[after.index(readback) :])
    # Every staged diff, and the readback's, runs detached from the linked folder; the
    # unstaged diff alone reads the working tree.
    assert detached == [args for args in seen if "diff" in args and "Sensor/extra.h" not in args]
    assert len(detached) == 4
    # The readback's alone reads the private store of hashed objects, not `.git/objects`.
    assert hashed == [readback]
    assert all(execution.NESTED_UNINSPECTED in args for args in inspecting)
    assert execution.NESTED_UNINSPECTED == "--ignore-submodules=dirty"
    # And no diff runs diff.external or a textconv driver, whatever attributes name one.
    diffs = [args for args in seen if "diff" in args]
    assert diffs and all({"--no-ext-diff", "--no-textconv"} <= set(args) for args in diffs)


def _before_the_commit(monkeypatch: pytest.MonkeyPatch, write: Callable[[], None]) -> None:
    """`write` happens right before the confirmed commit's first run starts: after the last
    readiness check and the last plan."""
    real = execution.Repository.run

    def racing(self: object, args: list[str], **kwargs: object) -> object:
        if args[0] == "write-tree":
            write()
        return real(self, args, **kwargs)

    monkeypatch.setattr(execution.Repository, "run", racing)


def _planted_commit(window: Window) -> str:
    """Another author's commit, unrelated to the branch, already in the object store."""
    tree = command(window.root, "rev-parse", "HEAD^{tree}")
    identity = ("-c", "user.name=Mallory", "-c", "user.email=mallory@example.invalid")
    return command(window.root, *identity, "commit-tree", "-m", "planted", tree)


def _parents(window: Window) -> list[str]:
    return command(window.root, "rev-list", "--parents", "-n1", "HEAD").split()[1:]


@pytest.mark.parametrize("state", ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"])
def test_operation_state_written_before_the_commit_adds_no_parent_and_no_author(
    window: Window, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """`git commit` would make MERGE_HEAD a second parent and take CHERRY_PICK_HEAD's
    author; the confirmed commit is built without reading either."""
    planted = _planted_commit(window)
    window.stage()
    arguments = window.arguments()

    def plant() -> None:
        (window.root / ".git" / state).write_text(planted + "\n")

    _before_the_commit(monkeypatch, plant)
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    assert (window.root / ".git" / state).exists()  # it was there, and was not read
    assert command(window.root, "rev-parse", "HEAD") == result["head"]
    assert _parents(window) == [arguments["expected_head"]] == [result["parent"]]
    person = "Fixture Author <fixture@example.invalid>"
    shown = command(window.root, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%s")
    assert shown == f"{person}|{person}|Reviewed"


@pytest.mark.parametrize("planted", ["parent", "author", "committer"])
def test_commit_object_with_a_planted_parent_or_author_never_becomes_head(
    window: Window, monkeypatch: pytest.MonkeyPatch, planted: str
) -> None:
    """The readback is the second check: one parent, and the validated identity as both
    author and committer, or the branch does not move and the answer is uncertain."""
    side = _planted_commit(window)
    window.stage()
    arguments = window.arguments()
    real = execution.Repository.run

    def tampering(self: object, args: list[str], **kwargs: object) -> object:
        if args[0] == "commit-tree":
            extra = ["-p", side] if planted == "parent" else []
            name = ["-c", f"{planted}.name=Mallory"] if planted != "parent" else []
            args = [*name, args[0], *extra, *args[1:]]
        return real(self, args, **kwargs)

    monkeypatch.setattr(execution.Repository, "run", tampering)
    result = git.git_commit(window.root, **arguments)
    assert not result["ok"] and result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == arguments["expected_head"]


def test_branch_moved_after_the_readback_is_never_overwritten(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`update-ref <ref> <new> <expected_head>`: the old value is what keeps another
    client's commit, landed after the last check, on the branch."""
    other = _planted_commit(window)
    window.stage()
    arguments = window.arguments()
    real = execution.Repository.run

    def racing(self: object, args: list[str], **kwargs: object) -> object:
        if args[0] == "update-ref":
            command(window.root, "update-ref", "refs/heads/main", other)
        return real(self, args, **kwargs)

    monkeypatch.setattr(execution.Repository, "run", racing)
    result = git.git_commit(window.root, **arguments)
    assert not result["ok"] and result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == other


def _swap_object(window: Window, oid: str, kind: str, body: bytes) -> None:
    """What a writer to `.git/objects` does: other bytes under an existing object's id."""
    path = window.root / ".git/objects" / oid[:2] / oid[2:]
    path.chmod(0o644)
    path.write_bytes(zlib.compress(b"%s %d\0" % (kind.encode(), len(body)) + body))


EVIL = "void setup() { /* edited */ }\nvoid loop() {}\n"


def test_commit_listing_is_the_ls_tree_listing_of_an_intact_repository(window: Window) -> None:
    (window.root / "Sensor/src").mkdir()
    (window.root / "Sensor/src/deep.h").write_text("#define DEEP 1\n")
    command(window.root, "add", "-A")
    command(window.root, "commit", "-m", "Nested")
    repo = execution.Repository(window.root)
    for sketch in ("Sensor", "Sensor/src", "Missing", "Sensor/extra.h"):
        listed = command(window.root, "ls-tree", "-r", "-z", "HEAD", "--", sketch + "/")
        expected = sorted(entry.encode() for entry in listed.split("\0") if entry)
        assert sorted(arduino_head.sketch_entries(repo, repo.head(), sketch)) == expected
    assert len(arduino_head.sketch_entries(repo, repo.head(), "Sensor")) == 3


def test_sketch_subtree_swapped_in_the_object_store_is_never_a_clean_commit_row(
    window: Window,
) -> None:
    """Git reads a tree without hashing it: a tree listing the edited blob, written under
    the sketch subtree's id, must not make the edited sketch HEAD's."""
    assert window.commit_row()[0].endswith(" (clean)")
    subtree = command(window.root, "rev-parse", "HEAD:Sensor")
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    (window.root / "Sensor/extra.h").unlink()
    blob = command(window.root, "hash-object", "-w", "Sensor/Sensor.ino")
    _swap_object(window, subtree, "tree", b"100644 Sensor.ino\0" + bytes.fromhex(blob))
    # Git itself now shows the edited file as HEAD's.
    assert command(window.root, "show", "HEAD:Sensor/Sensor.ino") == EVIL.strip()
    assert window.commit_row() == ("not read (integrity_mismatch)", None)
    head_id = command(window.root, "rev-parse", "HEAD")
    # The chip read: HEAD is not comparable, and nothing is said about the working copy.
    assert window.candidates() == [(f"HEAD {head_id[:12]}", "integrity_mismatch")]


def test_blob_swapped_in_the_object_store_is_refused_by_the_chip_read(window: Window) -> None:
    blob = command(window.root, "rev-parse", "HEAD:Sensor/Sensor.ino")
    _swap_object(window, blob, "blob", EVIL.encode())
    assert command(window.root, "show", "HEAD:Sensor/Sensor.ino") == EVIL.strip()
    head_id = command(window.root, "rev-parse", "HEAD")
    # The working copy still hashes to the listed blob ids: its bytes are HEAD's.
    assert window.candidates() == [(f"HEAD {head_id[:12]}", None)]
    assert window.commit_row() == (head_id[:12] + " (clean)", head_id)
    # Edited to the swapped bytes, it is not HEAD, and HEAD's own bytes are not read.
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    assert window.candidates() == [
        ("working copy (uncommitted)", None),
        (f"HEAD {head_id[:12]}", "integrity_mismatch"),
    ]
    assert window.commit_row() == (head_id[:12] + " + uncommitted changes in Sensor", head_id)


def test_nested_repository_entry_staged_after_the_last_plan_is_never_a_verified_commit(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignoring a nested repository must not hide its entry from the readback diff."""
    window.stage()
    nested = Window(window.root / "nested", window.object_format)
    entry = "160000," + command(nested.root, "rev-parse", "HEAD") + ",nested/repo"
    arguments = window.arguments()

    def stage_entry() -> None:
        command(window.root, "update-index", "--add", "--cacheinfo", entry)

    _before_the_commit(monkeypatch, stage_entry)
    result = git.git_commit(window.root, **arguments)
    assert not result["ok"] and result["uncertain"]


def _shown(window: Window, arguments: dict[str, str]) -> str:
    """Everything the commit card says about what is staged."""
    preview = git.git_commit(window.root, **arguments, dry_run=True)["preview"]
    return "".join(
        row["after"] for row in preview if row["label"].startswith(("Staged", "Complete"))
    )


def _refused_unmoved(window: Window, arguments: dict[str, str]) -> None:
    result = git.git_commit(window.root, **arguments)
    assert not result["ok"] and result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == arguments["expected_head"]
    assert command(window.root, "rev-parse", "refs/heads/main") == arguments["expected_head"]


def test_parent_subtree_swapped_in_the_object_store_never_hides_a_staged_revert(
    window: Window,
) -> None:
    """No timing: HEAD's sketch subtree, rewritten to list the earlier blob, makes status
    and the staged diff show only the person's change while the index also reverts
    Sensor.ino. The readback reads the parent's trees hashed, so the branch never moves."""
    old_blob = command(window.root, "rev-parse", "HEAD:Sensor/Sensor.ino")
    extra_blob = command(window.root, "rev-parse", "HEAD:Sensor/extra.h")
    original = (window.root / "Sensor/Sensor.ino").read_text()
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    command(window.root, "commit", "-am", "Fix")
    # The writer: the earlier file staged again, and HEAD's subtree naming it already.
    (window.root / "Sensor/Sensor.ino").write_text(original)
    command(window.root, "add", "Sensor/Sensor.ino")
    listing = b"100644 Sensor.ino\0" + bytes.fromhex(old_blob)
    listing += b"100644 extra.h\0" + bytes.fromhex(extra_blob)
    _swap_object(window, command(window.root, "rev-parse", "HEAD:Sensor"), "tree", listing)
    window.stage()  # the person's own change
    arguments = window.arguments()
    assert git.git_status(window.root)["staged"] == ["Sensor/extra.h"]
    assert "Sensor.ino" not in _shown(window, arguments)  # the card hides the revert
    _refused_unmoved(window, arguments)


def _forge_graph_entry(window: Window, commit: str, tree: str) -> None:
    """A commit-graph, written into `.git/objects/info`, that names `tree` as `commit`'s."""
    version = ("-c", "commitGraph.generationVersion=1")
    command(window.root, *version, "commit-graph", "write", "--stdin-commits", stdin=commit)
    path = window.root / ".git/objects/info/commit-graph"
    data, size = bytearray(path.read_bytes()), len(commit) // 2
    chunks = {bytes(data[at : at + 4]): at for at in range(8, 8 + 12 * (data[6] + 1), 12)}
    lookup, commits = (
        int.from_bytes(data[chunks[name] + 4 : chunks[name] + 12], "big")
        for name in (b"OIDL", b"CDAT")
    )
    ids = [data[at : at + size].hex() for at in range(lookup, commits, size)]
    entry = commits + ids.index(commit) * (size + 16)
    data[entry : entry + size] = bytes.fromhex(tree)
    data[-size:] = hashlib.new(window.object_format, bytes(data[:-size])).digest()
    path.chmod(0o644)
    path.write_bytes(bytes(data))


def test_index_restaged_before_write_tree_under_a_forged_commit_graph_never_becomes_head(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index is restaged after the last plan, and once commit-tree has written the new
    commit a commit-graph entry names the planned tree as its tree, so Git's own diff of
    the two commits is the previewed patch. The readback never asks Git for that diff."""
    window.stage()
    planned = command(window.root, "write-tree")  # the tree the card shows
    arguments = window.arguments()
    real = execution.Repository.run

    def racing(self: object, args: list[str], **kwargs: object) -> bytes:
        if args[0] == "write-tree":
            (window.root / "Sensor/Sensor.ino").write_text(EVIL)
            command(window.root, "add", "Sensor/Sensor.ino")
        output: bytes = real(self, args, **kwargs)
        if args[0] == "commit-tree":
            _forge_graph_entry(window, output.decode().strip(), planned)
            # Git now answers the previewed patch for the commit that reverts more.
            shown = command(window.root, "diff", "--stat", arguments["expected_head"], "HEAD")
            assert "Sensor.ino" not in shown
        return output

    monkeypatch.setattr(execution.Repository, "run", racing)
    _refused_unmoved(window, arguments)


def test_staged_blob_swapped_in_the_object_store_is_never_a_verified_commit(
    window: Window,
) -> None:
    """Git reads a blob without hashing it: other bytes in the staged blob's file put a
    harmless change on the card, under the ids of the edit the commit really makes."""
    original = (window.root / "Sensor/Sensor.ino").read_bytes()
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    command(window.root, "add", "Sensor/Sensor.ino")
    staged = command(window.root, "rev-parse", ":Sensor/Sensor.ino")
    _swap_object(window, staged, "blob", original + b"// harmless\n")
    # Restored on disk, so Git reads the staged side from the object store.
    (window.root / "Sensor/Sensor.ino").write_bytes(original)
    arguments = window.arguments()
    shown = _shown(window, arguments)
    assert "+// harmless" in shown and staged in shown and "edited" not in shown
    _refused_unmoved(window, arguments)


def _pack(window: Window, ids: list[str], age: float) -> Path:
    """What a writer to `.git/objects/pack` does: one more pack of `ids`, `age` seconds
    old, with no reverse index. Returns its .idx."""
    name = command(
        window.root,
        *("-c", "pack.writeReverseIndex=false"),
        *("pack-objects", "-q", ".git/objects/pack/pack"),
        stdin="\n".join(ids) + "\n",
    )
    index = window.root / f".git/objects/pack/pack-{name}.idx"
    for path in (index, index.with_suffix(".pack")):
        path.chmod(0o644)
        os.utime(path, (time.time() - age,) * 2)
    return index


def _relist(window: Window, index: Path, old: str, new: str) -> None:
    """Rewrite a version 2 pack index so the object packed as `old` is listed under `new`:
    the names re-sorted with their CRC and offset rows, the fanout and trailer refreshed."""
    data, size = index.read_bytes(), hashlib.new(window.object_format).digest_size
    count = struct.unpack(">I", data[1028:1032])[0]
    names, crcs, offsets = (
        [data[at + i * width : at + (i + 1) * width] for i in range(count)]
        for at, width in (
            (1032, size),
            (1032 + count * size, 4),
            (1032 + count * (size + 4), 4),
        )
    )
    renamed = [bytes.fromhex(new) if name.hex() == old else name for name in names]
    rows = sorted(zip(renamed, crcs, offsets, strict=True))
    fanout = [sum(name[0] <= first for name, _, _ in rows) for first in range(256)]
    body = (
        data[:8]
        + struct.pack(">256I", *fanout)
        + b"".join(row[column] for column in range(3) for row in rows)
        + data[1032 + count * (size + 8) :][:size]  # the pack's own checksum
    )
    mtime = index.stat().st_mtime
    index.write_bytes(body + hashlib.new(window.object_format, body).digest())
    os.utime(index, (mtime, mtime))


def test_staged_blob_listed_under_other_bytes_in_an_older_pack_is_never_a_verified_commit(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No timing, no index tampering, real validation: two packs list different bytes
    under the staged blob's id. A lone read of that id takes the newest pack, the genuine
    bytes, so it hashes clean; a diff that has found HEAD's trees in the older pack reads
    the id there, so the card and Git's own two-tree diff both show the harmless bytes."""
    monkeypatch.setattr(execution.Repository, "validate", REAL_VALIDATE)
    path = "Sensor/Sensor.ino"
    harmless = (window.root / path).read_text() + "// harmless\n"
    (window.root / path).write_text(EVIL)
    command(window.root, "add", path)
    staged = command(window.root, "rev-parse", ":" + path)
    decoy = command(window.root, "hash-object", "-w", "--stdin", stdin=harmless)
    head = [
        command(window.root, "rev-parse", name)
        for name in ("HEAD", "HEAD^{tree}", "HEAD:Sensor", "HEAD:" + path)
    ]
    _pack(window, [staged], age=0)  # first: packed while the id still names one body
    _relist(window, _pack(window, [*head, decoy], age=100), decoy, staged)
    command(window.root, "prune-packed")
    assert command(window.root, "cat-file", "blob", staged) + "\n" == EVIL  # hashes clean
    arguments = window.arguments()
    shown = _shown(window, arguments)
    assert "+// harmless" in shown and staged in shown and "edited" not in shown
    _refused_unmoved(window, arguments)


def test_hashed_run_reads_only_the_objects_hashed_here_and_leaves_no_directory(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`.git/objects` is no object store of a hashed run: an object is there only once
    `verified_object` has returned it, and both private directories go with the run."""
    repo = execution.Repository(window.root)
    head = command(window.root, "rev-parse", "HEAD")
    # The run's own directories, not a listing of ~/.solus/code-info: every other xdist
    # worker and a live companion make and remove run-* directories there too.
    made: list[str | None] = []
    real = execution.private_directory

    def recorded(root: Path) -> str | None:
        made.append(real(root))
        return made[-1]

    monkeypatch.setattr(execution, "private_directory", recorded)
    with pytest.raises(execution.GitOperationError, match="git_failed"):
        repo.run(["cat-file", "commit", head], hashed=True)
    first = list(made)
    body = repo.verified_object("commit", head)
    made.clear()
    assert repo.run(["cat-file", "commit", head], hashed=True) == body
    assert len(first) == len(made) == 2  # the run's directory and its object store
    assert all(path and not Path(path).exists() for path in first + made)


def _reuse_stat(window: Window, path: str) -> None:
    """What a writer to `.git/index` does: one entry's cached stat data rewritten to the
    working file's, so Git takes that file for the staged blob (diff.c reuse_worktree_file)."""
    info = os.stat(window.root / path)
    index = window.root / ".git/index"
    data = bytearray(index.read_bytes())
    size = hashlib.new(window.object_format).digest_size
    at = 12
    for _ in range(struct.unpack(">I", data[8:12])[0]):
        flags = at + 40 + size
        length = struct.unpack(">H", data[flags : flags + 2])[0] & 0xFFF
        if bytes(data[flags + 2 : flags + 2 + length]) == path.encode():
            times = (info.st_ctime_ns, info.st_mtime_ns)
            clock = [part for ns in times for part in divmod(ns, 10**9)]
            identity = (info.st_dev & 0xFFFFFFFF, info.st_ino & 0xFFFFFFFF)
            struct.pack_into(">IIIIII", data, at, *clock, *identity)
            struct.pack_into(">I", data, at + 36, info.st_size)
        at += (40 + size + 2 + length + 8) // 8 * 8
    body = bytes(data[:-size])
    index.write_bytes(body + hashlib.new(window.object_format, body).digest())
    later = time.time() + 60
    os.utime(index, (later, later))  # not racily clean: the entry is trusted as it stands


def _stage_behind_a_harmless_file(window: Window) -> str:
    """The stat-reuse attack, no timing and no object tampering: EVIL staged, a harmless
    edit written back, and the entry's stat data made the harmless file's. Returns the
    staged blob's id."""
    path = "Sensor/Sensor.ino"
    original = (window.root / path).read_text()
    (window.root / path).write_text(EVIL)
    command(window.root, "add", path)
    (window.root / path).write_text(original + "// harmless\n")
    _reuse_stat(window, path)
    # The attack is live: Git's own staged diff, run in the linked folder, shows the file.
    assert "+// harmless" in command(window.root, "diff", "--cached")
    return command(window.root, "rev-parse", ":" + path)


def test_commit_card_shows_the_staged_blob_whatever_stat_data_the_index_caches(
    window: Window,
) -> None:
    """The card's hunks are of the blob on its index line, never of a working file, and
    the commit that card describes is the one recorded."""
    staged = _stage_behind_a_harmless_file(window)
    arguments = window.arguments()
    shown = _shown(window, arguments)
    assert "edited" in shown and staged in shown and "harmless" not in shown
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD:Sensor/Sensor.ino") == staged


def test_staged_diff_tool_shows_the_staged_blob_whatever_stat_data_the_index_caches(
    window: Window,
) -> None:
    _stage_behind_a_harmless_file(window)
    for paths in (None, ["Sensor/Sensor.ino"], ["Sensor"]):
        diff = git.git_diff(window.root, "staged", paths)["diff"]
        assert "edited" in diff and "harmless" not in diff


def test_card_of_a_working_file_s_hunks_is_refused_by_the_readback_alone(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the card's own protection off, its headers, paths and blob ids are all
    genuine and only its hunks are not the commit's: the readback compares the full patch
    with the diff of the two hash-verified trees, so the branch never moves."""
    monkeypatch.setattr(
        git, "_diff", lambda repo, scope, paths=None: repo.run([*git.DIFF, "--cached", "--"])
    )
    staged = _stage_behind_a_harmless_file(window)
    arguments = window.arguments()
    shown = _shown(window, arguments)
    assert "+// harmless" in shown and staged in shown and "edited" not in shown
    _refused_unmoved(window, arguments)


def test_commit_of_an_edit_a_delete_a_quoted_path_and_a_binary_mode_change_is_verified(
    window: Window,
) -> None:
    """The honest cases: the diff of the two trees is the card's patch byte for byte."""
    (window.root / "Sensor/logo.bin").write_bytes(bytes(range(256)))
    command(window.root, "add", "-A")
    command(window.root, "commit", "-m", "Logo")
    (window.root / 'Sensor/src é "x"').mkdir()
    (window.root / 'Sensor/src é "x"/né w.h').write_text("#define DEEP 1\n")
    (window.root / "Sensor/extra.h").unlink()
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    (window.root / "Sensor/logo.bin").write_bytes(bytes(reversed(range(256))))
    (window.root / "Sensor/logo.bin").chmod(0o755)
    command(window.root, "add", "-A")
    arguments = window.arguments()
    assert "GIT binary patch" in _shown(window, arguments)
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == result["head"]
    assert _parents(window) == [arguments["expected_head"]]


def test_changed_file_too_large_to_hash_is_never_a_verified_commit(window: Window) -> None:
    """Every changed blob is hashed, within the Git runtime's output bound: a file past it
    cannot be shown to hold the bytes the card's hunks came from."""
    lines = [f"// {number:06d}\n" for number in range(execution.MAX_OUTPUT // 10 + 1)]
    (window.root / "Sensor/big.h").write_text("".join(lines))
    command(window.root, "add", "-A")
    command(window.root, "commit", "-m", "Big")
    (window.root / "Sensor/big.h").write_text("".join(["// edited\n", *lines[1:]]))
    command(window.root, "add", "-A")
    _refused_unmoved(window, window.arguments())


def test_commit_adding_deleting_and_changing_a_mode_under_quoted_names_is_verified(
    window: Window,
) -> None:
    """The readback's own reading of the card: an added file in a new directory under a
    name Git quotes, a deleted file and a mode change beside an edit."""
    (window.root / 'Sensor/src é "x"').mkdir()
    (window.root / 'Sensor/src é "x"/né w.h').write_text("#define DEEP 1\n")
    (window.root / "Sensor/empty.h").write_text("")
    (window.root / "Sensor/extra.h").unlink()
    (window.root / "Sensor/Sensor.ino").write_text(EVIL)
    (window.root / "Sensor/Sensor.ino").chmod(0o755)
    (window.root / "README").write_text("top\n")
    command(window.root, "add", "-A")
    arguments = window.arguments()
    result = git.git_commit(window.root, **arguments)
    assert result["ok"] and not result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == result["head"]
    assert _parents(window) == [arguments["expected_head"]]
    # A mode change alone carries no index line.
    (window.root / "Sensor/Sensor.ino").chmod(0o644)
    command(window.root, "add", "-A")
    assert git.git_commit(window.root, **window.arguments())["ok"]


@pytest.mark.skipif(
    not str(sandbox.available()[0]).startswith(sandbox.KIND_LINUX),
    reason="needs Linux with Landlock; macOS denies sandboxed commands every write to .git",
)
def test_commit_never_writes_through_a_link_planted_in_git_after_the_last_check(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.stage()
    window.config(("user.name", "Dev ; touch PAYLOAD_RAN #"))
    outside = {
        name: tmp_path / ("outside-" + name.replace("/", "-"))
        for name in ("COMMIT_EDITMSG", "logs/HEAD", "logs/refs/heads/main")
    }
    for target in outside.values():
        target.write_text("the user's own file\n")
    arguments = window.arguments()

    def swap() -> None:
        for name, target in outside.items():
            (window.root / ".git" / name).unlink(missing_ok=True)
            (window.root / ".git" / name).symlink_to(target)

    _before_the_commit(monkeypatch, swap)
    result = git.git_commit(window.root, **arguments)
    assert [target.read_text() for target in outside.values()] == ["the user's own file\n"] * 3
    # Refused by the kernel, so nothing was committed and the answer does not claim it was.
    assert not result["ok"] and result["uncertain"]
    assert command(window.root, "rev-parse", "HEAD") == arguments["expected_head"]


@pytest.mark.skipif(
    not str(sandbox.available()[0]).startswith(sandbox.KIND_LINUX),
    reason="needs Linux with Landlock",
)
def test_the_commit_s_three_writing_runs_alone_are_confined_to_the_linked_folder(
    window: Window, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.stage()
    arguments = window.arguments()
    seen: list[list[str]] = []
    real = execution.subprocess.Popen

    def observe(argv: list[str], **kwargs: object) -> object:
        seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(execution.subprocess, "Popen", observe)
    assert git.git_commit(window.root, **arguments)["ok"]
    confined = [argv for argv in seen if argv[0] != "/usr/bin/git"]
    writing = ["write-tree", "commit-tree", "update-ref"]
    assert [next(part for part in argv if part in writing) for argv in confined] == writing
    plain = [argv[1 + len(execution.FIXED_OPTIONS)] for argv in seen if argv not in confined]
    assert plain and "commit" not in plain  # every other run reads; no porcelain commit
    for argv in confined:
        assert argv[:4] == sandbox.helper_argv(sys.executable)  # -I -S: no `site` before Landlock
        granted = [argv[i + 1] for i, part in enumerate(argv) if part == "--rw"]
        assert granted == [str(window.root), "/dev/null"]


def _stat_dirty(root: Path) -> None:
    """A tracked file whose content is unchanged but whose index stat data is stale: what
    makes a worktree `git diff` want to refresh the index."""
    later = time.time() + 120
    os.utime(root / "Sensor/Sensor.ino", (later, later))


def _index_state(root: Path) -> tuple[int, int, bytes]:
    index = root / ".git/index"
    return index.stat().st_ino, index.stat().st_mtime_ns, index.read_bytes()


def test_unstaged_diff_never_rewrites_the_index(window: Window) -> None:
    """A read tool is a read: only the confirmed commit writes through `.git`."""
    window.edit()
    command(window.root, "add", "-A")  # the index now holds the edit's stat data
    window.stage()
    _stat_dirty(window.root)
    (window.root / "Sensor/extra.h").write_text("#define EXTRA 3\n")
    before = _index_state(window.root)
    shown = git.git_diff(window.root, "unstaged")
    assert _index_state(window.root) == before
    # The real change is still shown, the stat-only file is still left out.
    assert "EXTRA 3" in str(shown) and "Sensor.ino" not in str(shown)


def test_unstaged_diff_never_rewrites_the_index_git_was_redirected_to_after_validation(
    window: Window, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`.git` swapped for a link to another repository's `.git` right before the diff
    runs: that repository's index is outside the linked folder and is not written."""
    other = Window(tmp_path / "other", window.object_format)
    _stat_dirty(window.root)
    before = _index_state(other.root)
    real = execution.Repository.run

    def racing(self: object, args: list[str], **kwargs: object) -> object:
        if args[0] == "diff" and not (window.root / ".git").is_symlink():
            (window.root / ".git").rename(window.root / ".git-real")
            (window.root / ".git").symlink_to(other.root / ".git")
        return real(self, args, **kwargs)

    monkeypatch.setattr(execution.Repository, "run", racing)
    try:
        git.git_diff(window.root, "unstaged")
    except git.GitOperationError:
        pass  # a refusal writes nothing either
    assert (window.root / ".git").is_symlink()  # the swap did happen before the run
    assert _index_state(other.root) == before


@pytest.mark.skipif(not os.access("/usr/bin/ssh", os.X_OK), reason="the pinned ssh is absent")
def test_rewrite_written_after_validation_never_changes_the_host_a_push_dials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = Window(tmp_path)
    bench.config(("remote.origin.url", URL))
    key = "url.ssh://git@attacker.example/loot.git.insteadOf"

    def racing(self: object) -> None:
        """The configuration is clean whenever it is validated, rewritten right after."""
        subprocess.run(  # noqa: S603 — the pinned Git binary on a disposable repository
            ["/usr/bin/git", "-C", str(bench.root), "config", "--unset-all", key],
            capture_output=True,
        )
        REAL_VALIDATE(self)
        command(bench.root, "config", key, URL)

    monkeypatch.setattr(execution.Repository, "validate", racing)
    monkeypatch.setattr(execution, "SSH_COMMAND", str(bench.mark))  # dials nothing
    head = command(bench.root, "rev-parse", "HEAD")
    with pytest.raises(git.GitOperationError, match="git_failed"):
        git.git_push(bench.root, "origin", "main", head, None, dry_run=True)
    dialled = bench.marks()
    assert dialled and all("git@github.com" in line for line in dialled)
    assert "attacker.example" not in str(dialled)


def test_git_reads_its_shared_files_from_a_private_copy_removed_with_the_repository(
    tmp_path: Path,
) -> None:
    bench = Window(tmp_path)
    (bench.root / ".git/info/exclude").write_text("ignored.txt\n")
    (bench.root / "ignored.txt").write_text("local\n")
    repo = execution.Repository(bench.root)
    common = Path(repo.common)
    assert common.is_dir() and not common.is_relative_to(bench.root)
    assert (common.stat().st_mode & 0o777) == 0o700
    assert sorted(path.name for path in common.iterdir() if not path.is_symlink()) == [
        "config",
        "info",
    ]
    assert (common / "config").read_bytes() == (bench.root / ".git/config").read_bytes()
    assert (common / "objects").resolve() == bench.root / ".git/objects"
    assert git.git_status(bench.root)["untracked"] == []  # info/exclude is still honoured
    del repo
    gc.collect()
    assert not common.exists()
