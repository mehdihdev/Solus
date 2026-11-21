"""Pinned, bounded Git subprocesses and ordinary-repository safety checks."""

import hashlib
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
import weakref
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import sandbox
from .execute import private_directory

MAX_OUTPUT = 256 * 1024
COMMAND_TIMEOUT = 10.0
SSH_COMMAND = (
    "/usr/bin/ssh -F /dev/null -oBatchMode=yes -oStrictHostKeyChecking=yes "
    "-oProxyCommand=none -oClearAllForwardings=yes -oPermitLocalCommand=no "
    "-oIdentityAgent=none -oIdentitiesOnly=yes"
)


class GitOperationError(ValueError):
    """Stable refusal; never contains Git stderr, configuration or credentials."""


TREE = "40000"  # a directory entry's mode, as a tree object spells it

MAX_TREES = 512  # directories one walk reads, each its own Git run


def object_id(oid_length: int, kind: bytes, body: bytes) -> str:
    """The id Git gives an object, in the repository's own format (so SHA-1 where that is
    the format; `usedforsecurity` only keeps a FIPS build from refusing it)."""
    algorithm = "sha256" if oid_length == 64 else "sha1"
    return hashlib.new(
        algorithm, b"%s %d\0" % (kind, len(body)) + body, usedforsecurity=False
    ).hexdigest()


def fingerprint(raw: bytes) -> str:
    digest = hashlib.sha256(raw).hexdigest()
    return ":".join(digest[i : i + 16] for i in range(0, 64, 16))


# Every githooks(5) event: a hook can also be named in configuration (hook.<name>.command),
# which neither core.hooksPath nor --no-verify covers.
HOOK_EVENTS = (
    "applypatch-msg pre-applypatch post-applypatch pre-commit pre-merge-commit "
    "prepare-commit-msg commit-msg post-commit pre-rebase post-checkout post-merge pre-push "
    "pre-receive update proc-receive post-receive post-update reference-transaction "
    "push-to-checkout pre-auto-gc post-rewrite sendemail-validate fsmonitor-watchman "
    "p4-changelist p4-prepare-changelist p4-post-changelist p4-pre-submit post-index-change"
).split()
# What every run is given ahead of its own arguments. These outrank the repository's
# configuration, so they hold for whatever is written into it after it was validated.
FIXED_OPTIONS = tuple(
    part
    for option in (
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "commit.gpgsign=false",
        "gc.auto=0",
        "maintenance.auto=false",
        "tag.gpgsign=false",
        "core.attributesFile=/dev/null",
        "core.pager=cat",
        "core.editor=false",
        "log.showSignature=false",  # or every log runs gpg.program
        # A nested repository entry is never inspected: status and diff would run Git
        # inside it, under that repository's own configuration.
        "diff.ignoreSubmodules=all",
        # A worktree diff over a stat-dirty file would otherwise rewrite .git/index: a read
        # stays a read, so only the confined commit writes through .git.
        "diff.autoRefreshIndex=false",
        *(f"hook.{event}.enabled=false" for event in HOOK_EVENTS),
    )
    for part in ("-c", option)
)
# On the command line of every status and diff. `diff.ignoreSubmodules` above is only a
# default: `submodule.<name>.ignore` in a `.gitmodules` (working tree, index or HEAD) replaces
# it, and Git then runs inside the nested repository. A command-line value is the one thing
# that file cannot outrank. `dirty`, not `all`: no nested working tree is ever inspected,
# and an entry that names a nested repository still shows on the card and in the readback.
NESTED_UNINSPECTED = "--ignore-submodules=dirty"


def git_environment(*, network: bool = False) -> dict[str, str]:
    return {
        # No missing object is fetched from a promisor remote.
        "GIT_NO_LAZY_FETCH": "1",
        # The allow-list outranks every protocol.* key; "none" names no transport.
        "GIT_ALLOW_PROTOCOL": "ssh" if network else "none",
        # On every run, so core.sshCommand is never what a transport launches.
        "GIT_SSH_COMMAND": SSH_COMMAND,
        "PATH": "/usr/bin:/bin",
        "HOME": str(Path.home()),
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_LITERAL_PATHSPECS": "1",
    }


def pinned_binary(name: str) -> str:
    for base in (Path("/usr/bin"), Path("/bin")):
        candidate = base / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            actual = candidate.resolve()
            if actual.parent in (Path("/usr/bin"), Path("/bin")):
                return str(actual)
    raise GitOperationError("runtime_unavailable")


def bounded_read(path: Path, maximum: int) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise GitOperationError("unsupported_repository")
            data = handle.read(maximum + 1)
            if len(data) > maximum:
                raise GitOperationError("repository_too_large")
            return data
    except FileNotFoundError:
        return b""
    except OSError as exc:
        raise GitOperationError("unsupported_repository") from exc


class Repository:
    common: str | None = None  # the private common directory every run reads
    config = b""  # the configuration copied into it
    # Until the object format is read. Validation's own runs read no attributes, and in a
    # SHA-256 repository this length fails any run that would (see `run`).
    oid_length = 40

    def __init__(self, root: Path):
        self.root = Path(root)
        self.directory = self.root / ".git"
        self.used = 0
        # Every object body `verified_object` has returned, by id, with its kind.
        self.verified: dict[str, tuple[str, bytes]] = {}
        self.identity = self._identity()
        self.binary = pinned_binary("git")
        self._private_copy()
        self.validate()
        self.oid_length = (
            64 if self.run(["rev-parse", "--show-object-format"]).strip() == b"sha256" else 40
        )

    def _identity(self) -> tuple[int, ...]:
        if self.root.is_symlink() or self.root.resolve() != self.root.absolute():
            raise GitOperationError("unsupported_repository")
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise GitOperationError("unsupported_repository")
        a, b = self.root.stat(), self.directory.stat()
        return a.st_dev, a.st_ino, b.st_dev, b.st_ino

    def _private_copy(self) -> None:
        """Copy the configuration and info/exclude, as they are now, into a common directory
        no sandboxed command can write, beside links to the object and ref stores. Every
        run reads that directory and `validate` checks that copy, so nothing written into
        .git afterwards is configuration, a private attribute or a hook to any run."""
        self.config = bounded_read(self.directory / "config", 65536)
        exclude = bounded_read(self.directory / "info/exclude", 65536)
        self.common = private_directory(self.root)
        if self.common is None:
            raise GitOperationError("runtime_unavailable")
        weakref.finalize(self, shutil.rmtree, self.common, True)
        common = Path(self.common)
        (common / "config").write_bytes(self.config)
        (common / "info").mkdir()
        (common / "info/exclude").write_bytes(exclude)
        for name in ("objects", "refs", "logs", "packed-refs"):
            # packed-refs may be written later by another client; a store that is absent
            # is not linked, so Git never creates one through a dangling link.
            if name == "packed-refs" or (self.directory / name).is_dir():
                (common / name).symlink_to(self.directory / name)

    def validate(self) -> None:
        if self._identity() != self.identity:
            raise GitOperationError("repository_changed")
        for name in (
            "commondir",
            "objects/info/alternates",
            "objects/info/http-alternates",
            "modules",
            "info/grafts",
            "info/attributes",
            "shallow",
        ):
            if (self.directory / name).exists():
                raise GitOperationError("unsupported_repository")
        self._validate_layout()
        if re.search(rb"(?im)^\s*\[\s*include(?:if)?(?:\s|\])", self.config):
            raise GitOperationError("unsafe_config")
        config = self.run(["config", "--local", "--no-includes", "--null", "--list"])
        for item in config.split(b"\0"):
            if not item:
                continue
            raw_key, _, value = item.partition(b"\n")
            key = raw_key.decode("utf-8", errors="strict").lower()
            permitted = (
                key
                in {
                    "core.repositoryformatversion",
                    "core.filemode",
                    "core.bare",
                    "core.logallrefupdates",
                    "core.ignorecase",
                    "core.precomposeunicode",
                    "core.symlinks",
                    "user.name",
                    "user.email",
                    "extensions.objectformat",
                }
                or re.fullmatch(r"remote\.[a-z0-9_-]+\.(url|fetch)", key)
                or re.fullmatch(r"branch\..+\.(remote|merge|vscode-merge-base)", key)
                or (
                    key == "pull.rebase" and value in (b"false", b"true", b"merges", b"interactive")
                )
            )
            if not permitted or (key == "core.bare" and value != b"false"):
                raise GitOperationError("unsafe_config")
        if self.run(["rev-parse", "--show-toplevel"]).strip() != os.fsencode(self.root):
            raise GitOperationError("unsupported_repository")

        self._validate_inventory()

    def _validate_layout(self) -> None:
        # Never follow planted symlinks, including refs/objects/config; bounded walk.
        count = 0
        for current, dirs, files in os.walk(self.directory, followlinks=False):
            for name in dirs + files:
                count += 1
                path = Path(current) / name
                if count > 20000:
                    raise GitOperationError("repository_too_large")
                if (
                    path.is_symlink()
                    or (path.is_file() is False and path.is_dir() is False)
                    or name.startswith("sharedindex.")
                ):
                    raise GitOperationError("unsupported_repository")

    def _validate_inventory(self) -> None:
        if (self.root / ".gitmodules").exists():
            raise GitOperationError("unsupported_repository")
        raw = self.run(["ls-files", "--stage", "-z"])
        for entry in raw.split(b"\0"):
            if not entry:
                continue
            metadata, separator, encoded_path = entry.partition(b"\t")
            if not separator or metadata.split(b" ")[0] in (b"120000", b"160000", b"040000"):
                raise GitOperationError("unsupported_repository")
            try:
                path = encoded_path.decode("utf-8")
            except UnicodeError as exc:
                raise GitOperationError("unsupported_repository") from exc
            parts = path.split("/")
            if any(
                part in ("", ".", "..", ".git", ".gitattributes", ".gitmodules") for part in parts
            ):
                raise GitOperationError("unsupported_repository")
            current = self.root
            for part in parts:
                if (current / ".gitattributes").exists() or (
                    current / ".gitattributes"
                ).is_symlink():
                    raise GitOperationError("unsupported_repository")
                current /= part
                if current.is_symlink():
                    raise GitOperationError("unsupported_repository")

    def symbolic_ref(self) -> str:
        ref = self.run(["symbolic-ref", "--quiet", "HEAD"]).strip().decode("utf-8")
        if not ref.startswith("refs/heads/"):
            raise GitOperationError("detached_head")
        return ref

    def state_identity(self) -> dict[str, object]:
        return {
            "repository": self.identity,
            "branch": self.symbolic_ref(),
            "config": fingerprint(self.config),
        }

    def run(
        self,
        args: list[str],
        *,
        allow_failure: bool = False,
        network: bool = False,
        confined: bool = False,
        detached: bool = False,
        hashed: bool = False,
    ) -> bytes:
        """`confined`: the run that writes through `.git` may write the linked folder only.
        `detached`: the run's directory and work tree are a fresh, empty private directory.
        Git reads a staged blob from the working file when the index's cached stat data
        matches it, and a sandboxed command can write both; here there is no such file.
        `hashed`: detached, and the run's only object store is a second private directory
        holding the objects `verified_object` has returned and nothing else. Git reads an
        object unhashed from whichever pack it last used, so in `.git/objects` a diff can
        read other bytes under an id than the lone read that was hashed; here every object
        is one hashed in this process, and one that is missing fails the run."""
        # Not `common`: that holds links into .git, which a relative lstat would follow.
        made = [private_directory(self.root) for _ in range(2 if hashed else int(detached))]
        try:
            if None in made:
                raise GitOperationError("runtime_unavailable")
            places = [Path(path) for path in made if path]
            for store in places[1:]:
                self._write_verified(store)
            return self._run(args, places, allow_failure, network, confined)
        finally:
            for path in made:
                if path:
                    shutil.rmtree(path, ignore_errors=True)

    def _write_verified(self, store: Path) -> None:
        """Every verified object as a loose object of `store`."""
        try:
            for oid, (kind, body) in self.verified.items():
                (store / oid[:2]).mkdir(exist_ok=True)
                loose = zlib.compress(b"%s %d\0" % (kind.encode(), len(body)) + body)
                (store / oid[:2] / oid[2:]).write_bytes(loose)
        except OSError as exc:
            raise GitOperationError("runtime_unavailable") from exc

    def _run(
        self,
        args: list[str],
        places: list[Path],
        allow_failure: bool,
        network: bool,
        confined: bool,
    ) -> bytes:
        """`places`: nothing, or a private work tree, or that and a private object store."""
        env = git_environment(network=network)
        work_tree = places[0] if places else None
        # No info/alternates there and no alternates variable in this closed environment:
        # with the second, `.git/objects` is not an object store of the run at all.
        for name, place in zip(("GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY"), places, strict=False):
            env[name] = str(place)
        # Attributes come from the null tree, which holds none: no .gitattributes of the
        # working tree is read, so no filter or diff driver is ever named. The id has the
        # repository's own length: `-c attr.tree=` with any other is silently dropped and
        # the working tree is read after all, while this variable fails the run instead.
        env["GIT_ATTR_SOURCE"] = "0" * self.oid_length
        if network and pinned_binary("ssh") != "/usr/bin/ssh":
            raise GitOperationError("unsupported_transport")
        if self.common is not None:
            env["GIT_DIR"], env["GIT_COMMON_DIR"] = str(self.directory), self.common
        argv = [self.binary, *FIXED_OPTIONS, *args]
        descriptors: tuple[int, ...] = ()
        output = bytearray()
        try:
            if confined and str(sandbox.available()[0]).startswith(sandbox.KIND_LINUX):
                # Git follows a symlink at .git/COMMIT_EDITMSG or a reflog, and on Linux a
                # sandboxed command can plant one after the last check. Under the same
                # Landlock helper such a link reaches only what that command could already
                # write. macOS denies sandboxed commands every write to .git; where no
                # sandbox exists no command runs at all.
                descriptors = (sandbox.env_descriptor(env),)
                argv = [
                    *sandbox.helper_argv(sys.executable),
                    *("--env-fd", str(descriptors[0])),
                    *("--home", os.path.realpath(sandbox.default_home())),
                    *("--rw", str(self.root)),
                    *("--rw", os.devnull),  # Git opens it read-write as it starts
                    "--",
                    *argv,
                ]
                env = sandbox.helper_env(env)
            with subprocess.Popen(  # noqa: S603 — pinned Git binary, closed environment, owned argv
                argv,
                cwd=work_tree or self.root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                pass_fds=descriptors,
            ) as process:
                output = self._capture(process)
                if process.returncode and not allow_failure:
                    raise GitOperationError("git_failed")
        except GitOperationError:
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:  # ValueError: env fd
            raise GitOperationError("git_failed") from exc
        finally:
            for descriptor in descriptors:
                os.close(descriptor)
        return bytes(output)

    def _capture(self, process: subprocess.Popen[bytes]) -> bytearray:
        output = bytearray()
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + COMMAND_TIMEOUT
            try:
                while selector.get_map():
                    if time.monotonic() >= deadline:
                        raise GitOperationError("command_timeout")
                    for key, _ in selector.select(0.1):
                        data = os.read(key.fd, 8192)
                        if not data:
                            selector.unregister(key.fileobj)
                            continue
                        self.used += len(data)
                        if self.used > MAX_OUTPUT:
                            raise GitOperationError("output_too_large")
                        output.extend(data)
                process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except BaseException:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise
        return output

    def head(self) -> str:
        value = self.run(["rev-parse", "--verify", "HEAD"]).strip().decode()
        self.check_oid(value)
        return value

    def check_oid(self, value: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{" + str(self.oid_length) + "}", value):
            raise GitOperationError("invalid_object_id")

    def verified_object(self, kind: str, oid: str) -> bytes:
        """One object's body, only when it hashes to its id. Git reads an object without
        hashing it, and on Linux a sandboxed command can write `.git/objects`: other bytes
        under a tree's or blob's id would otherwise be read as the commit's own."""
        self.check_oid(oid)
        self.used = 0  # the Git runtime's own output bound, per object
        body = self.run(["cat-file", kind, oid])
        if object_id(self.oid_length, kind.encode(), body) != oid:
            raise GitOperationError("integrity_mismatch")
        self.verified[oid] = (kind, body)
        return body

    def tree_items(self, oid: str) -> list[tuple[str, bytes, str]]:
        """A verified tree's entries as (mode, name, id), or a refusal of a malformed one."""
        body, size = self.verified_object("tree", oid), self.oid_length // 2
        items: list[tuple[str, bytes, str]] = []
        while body:
            header, nul, rest = body.partition(b"\0")
            mode, space, name = header.partition(b" ")
            if not (nul and space and name and mode.isdigit() and len(rest) >= size):
                raise GitOperationError("git_failed")
            items.append((mode.decode("ascii"), name, rest[:size].hex()))
            body = rest[size:]
        return items

    def index_fingerprint(self) -> str:
        return fingerprint(bounded_read(self.directory / "index", 32 * 1024 * 1024))

    def mutation_ready(self) -> None:
        self.validate()
        if any(path.name != "solus-operation.lock" for path in self.directory.rglob("*.lock")):
            raise GitOperationError("repository_busy")
        for name in (
            "index.lock",
            "HEAD.lock",
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-merge",
            "rebase-apply",
            "sequencer",
            "info/sparse-checkout",
        ):
            if (self.directory / name).exists():
                raise GitOperationError("repository_busy")
        if not self.run(["symbolic-ref", "--quiet", "--short", "HEAD"], allow_failure=True).strip():
            raise GitOperationError("detached_head")
        if self.run(["ls-files", "--unmerged"]):
            raise GitOperationError("unmerged_index")

    @contextmanager
    def locked(self) -> Iterator[None]:
        if os.name != "posix":
            raise GitOperationError("platform_unavailable")
        import fcntl

        fd = os.open(
            self.directory / "solus-operation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise GitOperationError("repository_busy")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise GitOperationError("repository_busy") from exc
            self.mutation_ready()
            yield
        finally:
            os.close(fd)
