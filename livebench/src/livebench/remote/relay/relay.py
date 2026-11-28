"""Solus relay agent: runs on a robot computer as the user, over the SSH channel's stdio.

Standard library only, Python 3.8+ (no match, no runtime generics, no removeprefix, no
zip(strict=), no functools.cache, no parenthesised with). It is shipped as
~/.solus/agent/<sha256>.pyz (see build.py / install.py) and started as
`python3 -I -S -B <that file> <32-hex nonce>`.

Protocol: one hello line `SOLUS-RELAY/1 <nonce> <json>`, then JSON request lines answered
strictly in order, one reply each: `{id, ok, ...}` or `{id, ok: false, error: <code>}`.
Error codes never carry paths. The relay starts no subprocess, opens no socket, and writes
nothing but through fs_write. It exits on stdin EOF, a broken pipe, 60 s idle or any
protocol violation.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import select
import stat
import struct
import sys
import termios
import time
import unicodedata
from typing import Any, Callable, Iterator

PROTO = "SOLUS-RELAY/1"
MAX_LINE = 1 << 20
MAX_IO = 65536
MAX_HANDLES = 8
MAX_WAIT = 5.0
IDLE_SECONDS = 60.0
EXIT_OK, EXIT_NONCE, EXIT_HASH, EXIT_PROTOCOL, EXIT_ROOT = 0, 2, 3, 4, 5
NAME_MAX, DEPTH_MAX = 255, 32
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
# A reply (base64) must fit the host's one-line cap, as a write's data does.
READ_MAX = (MAX_LINE - 1024) // 4 * 3
# Never reachable through fs_*: kernel views of other processes, devices, key material.
BLOCKED_ROOTS = ("proc", "sys", "dev")
# ponytail: a second layer only. A denylist is never complete; the gate is the folder the user
# approved on a card (the API sends only paths inside it) and, for a write, the card's diff.
BLOCKED_DIRS = frozenset(
    (".ssh", ".gnupg", ".solus", ".aws", ".azure", ".kube", ".docker", ".password-store")
    + (".netrc", ".git-credentials", ".pgpass", ".npmrc", ".pypirc", ".vault-token")
    + (".cargo", ".terraform.d", ".mozilla", ".thunderbird")
    + (".bash_history", ".zsh_history", ".python_history", ".psql_history", ".mysql_history")
    + (".node_repl_history",)
)
# Runs of consecutive components, refused for any fs_* op; the write-only ones would persist code.
BLOCKED_RUNS = (
    (".config", "gcloud"),
    (".config", "gh"),
    (".config", "git"),
    (".config", "rclone"),
    (".config", "google-chrome"),
    (".config", "chromium"),
    (".config", "bravesoftware"),
    (".local", "share", "keyrings"),
    (".local", "share", "fish"),
)
#: A write there runs code later: a shell, a login, git, direnv or Python start.
WRITE_BLOCKED_NAMES = frozenset(
    (".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile")
    + (".zshrc", ".zprofile", ".zshenv", ".zlogin", ".zlogout")
    + (".xprofile", ".xsessionrc", ".pam_environment", ".gitconfig", ".envrc")
    + ("activate", "activate.csh", "activate.fish", "activate.nu", "activate.ps1")
    + ("sitecustomize.py", "usercustomize.py")
)
#: Hooks and config run code at the next git command (`*.git` is a bare repository).
WRITE_BLOCKED_DIRS = frozenset((".git", ".githooks", ".husky"))
WRITE_BLOCKED_RUNS = (
    (".config", "autostart"),
    (".config", "systemd"),
    (".config", "fish"),
    (".config", "environment.d"),
    (".local", "share", "systemd"),
    (".local", "bin"),
)
SKIP_DIRS = ("node_modules",)
PORT_FLAGS = os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW
TTY_NAME = re.compile(r"tty(?:USB|ACM|XRUSB)\d+")
HEX64 = re.compile(r"[0-9a-f]{64}")
# Machines whose termios is the asm-generic layout (TCGETS2/TCSETS2/BOTHER as below).
ASM_GENERIC = ("x86_64", "aarch64", "armv7l", "armv6l", "riscv64")
TERMIOS2 = struct.Struct("=IIIIB19sII")
TCGETS2, TCSETS2, BOTHER, CBAUD = 0x802C542A, 0x402C542B, 0o010000, 0o010017
FIND_ROOTS_MAX, SCAN_DIRS_MAX, ROS_DEPTH = 16, 5000, 4
FIND_SECONDS, LSTAT_MAX = 10.0, 200000
INDEX_CAP, INDEX_ENTRIES_MAX = 8 << 20, 50000


class RequestError(Exception):
    """A request failed; `code` goes back to the host (never a path)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SessionEndError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class OpenPort:
    __slots__ = ("fd", "buf")

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.buf = b""


# --------------------------------------------------------------------------- arguments


def arg_int(req: dict[str, Any], key: str, lo: int, hi: int) -> int:
    val = req.get(key)
    if type(val) is not int or not lo <= val <= hi:
        raise RequestError("bad_args")
    return val


def arg_num(req: dict[str, Any], key: str, lo: float, hi: float) -> float:
    val = req.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not lo <= val <= hi:
        raise RequestError("bad_args")
    return float(val)


def arg_str(req: dict[str, Any], key: str) -> str:
    val = req.get(key)
    if not isinstance(val, str):
        raise RequestError("bad_args")
    return val


def arg_data(req: dict[str, Any], key: str, cap: int) -> bytes:
    text = arg_str(req, key)
    try:
        data = base64.b64decode(text, validate=True)
    except ValueError:
        raise RequestError("bad_args") from None
    if len(data) > cap:
        raise RequestError("bad_args")
    return data


def arg_sha(req: dict[str, Any], key: str) -> str:
    val = arg_str(req, key)
    if not HEX64.fullmatch(val):
        raise RequestError("bad_args")
    return val


def arg_abs_list(req: dict[str, Any], key: str, cap: int) -> list[Any]:
    val = req.get(key)
    if not isinstance(val, list) or len(val) > cap:
        raise RequestError("bad_args")
    if not all(isinstance(p, str) and p.startswith("/") for p in val):
        raise RequestError("bad_args")
    return val


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def printable(text: str | None) -> str | None:
    """A USB/by-id string only if it is 1..128 printable ASCII; else dropped."""
    if text is None or not 0 < len(text) <= 128:
        return None
    return text if all(" " <= ch <= "~" for ch in text) else None


def open_regular(path: str, dir_fd: int | None = None) -> int:
    """Open a regular file, never following a final symlink. The type is checked BEFORE the
    open: opening a tty or FIFO has side effects (controlling terminal, DTR, a blocked
    writer released) even if it is refused afterwards."""
    pre = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if not stat.S_ISREG(pre.st_mode):
        raise RequestError("not_regular")
    fd = os.open(path, FILE_FLAGS, dir_fd=dir_fd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (pre.st_dev, pre.st_ino):
        os.close(fd)
        raise RequestError("not_regular")
    return fd


def read_small(path: str, cap: int = 1 << 16) -> bytes | None:
    """A small regular file's bytes, never following a final symlink; None on any problem."""
    try:
        fd = open_regular(path)
    except (OSError, RequestError):
        return None
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(cap + 1)
    return data if len(data) <= cap else None


def read_small_text(path: str, cap: int = 1 << 16) -> str | None:
    raw = read_small(path, cap)
    return None if raw is None else raw.decode("ascii", "replace").strip()


def sha_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- serial ports


def make_raw(fd: int) -> None:
    """Raw 8N1 by hand (termios.cfmakeraw is 3.12+), HUPCL cleared, reads non-blocking."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = termios.tcgetattr(fd)
    iflag &= ~(
        termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP
        | termios.INLCR | termios.IGNCR | termios.ICRNL
        | termios.IXON | termios.IXOFF | termios.IXANY
    )  # fmt: skip
    oflag &= ~termios.OPOST
    lflag &= ~(
        termios.ECHO | termios.ECHOE | termios.ECHOK | termios.ECHONL
        | termios.ICANON | termios.ISIG | termios.IEXTEN
    )  # fmt: skip
    cflag &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB | termios.HUPCL | termios.CRTSCTS)
    cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, ispeed, ospeed, cc])
    with contextlib.suppress(OSError):  # not every adapter has modem lines
        modem = struct.pack("I", termios.TIOCM_DTR | termios.TIOCM_RTS)
        fcntl.ioctl(fd, termios.TIOCMBIS, modem)
    termios.tcflush(fd, termios.TCIFLUSH)


def usb_device(real: str) -> tuple[Any, ...] | None:
    """(usb device dir, its interface dir) above a /sys tty device path."""
    cur = child = real
    for _ in range(5):
        if os.path.exists(os.path.join(cur, "idVendor")):
            return cur, child
        child, cur = cur, os.path.dirname(cur)
    return None


def connected_ms(usbdev: str) -> list[Any]:
    out = []
    cur = usbdev
    for _ in range(4):
        text = read_small_text(os.path.join(cur, "power", "connected_duration"), 64)
        if text is not None and text.isdigit():
            out.append(int(text))
        cur = os.path.dirname(cur)
    return out


def node_of(path: str) -> dict[str, Any]:
    st = os.stat(path)
    return {"rdev": st.st_rdev, "ino": st.st_ino, "ctime_ns": st.st_ctime_ns}


# --------------------------------------------------------------------------- file ops


def check_comp(comp: str) -> str:
    try:
        size = len(os.fsencode(comp))
    except ValueError:
        raise RequestError("bad_path") from None
    if comp in ("", ".", "..") or "\x00" in comp or size > NAME_MAX:
        raise RequestError("bad_path")
    return comp


def has_run(comps: list[str], run: tuple[str, ...]) -> bool:
    return any(tuple(comps[i : i + len(run)]) == run for i in range(len(comps)))


def fs_components(req: dict[str, Any], write: bool = False) -> list[Any]:
    """root's and rel's components, validated; root must be absolute and normalised."""
    root, rel = arg_str(req, "root"), arg_str(req, "rel")
    if not root.startswith("/") or os.path.normpath(root) != root or rel.startswith("/"):
        raise RequestError("bad_path")
    rel_parts = rel.split("/")
    if len(rel_parts) > DEPTH_MAX:
        raise RequestError("bad_path")
    root_parts = [] if root == "/" else root[1:].split("/")
    comps = [check_comp(c) for c in root_parts + rel_parts]
    if blocked_path(comps, write):
        raise RequestError("bad_path")
    return comps


def blocked_path(comps: list[str], write: bool = False) -> bool:
    """A path the relay never reads (credential stores) or writes (what would run code later).
    Judged case- and normalisation-folded: a case-insensitive volume opens `.SSH` as `.ssh`
    (over-refusing a distinct `.SSH` on a case-sensitive one is the safe side)."""
    low = [unicodedata.normalize("NFC", c).casefold() for c in comps]
    names = BLOCKED_DIRS | (WRITE_BLOCKED_DIRS if write else frozenset())
    runs = BLOCKED_RUNS + (WRITE_BLOCKED_RUNS if write else ())
    if low and low[0] in BLOCKED_ROOTS or any(c in names for c in low):
        return True
    if any(has_run(low, run) for run in runs):
        return True
    if write and any(c.endswith(".git") for c in low):
        return True
    last = low[-1] if low else ""
    return write and (last in WRITE_BLOCKED_NAMES or last.endswith(".pth"))


def open_dir(comps: list[Any]) -> int:
    """Walk from '/' one O_NOFOLLOW directory at a time: no symlink is ever followed."""
    fd = os.open("/", DIR_FLAGS)
    try:
        for comp in comps:
            nxt = os.open(comp, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_plain_file(dirfd: int, name: str, cap: int) -> tuple[Any, ...]:
    """(bytes, fstat) of a regular, singly-linked file under dirfd (a hard link would
    smuggle a file the name rules never saw)."""
    with os.fdopen(open_regular(name, dirfd), "rb") as fh:
        st = os.fstat(fh.fileno())
        if st.st_nlink != 1:
            raise RequestError("linked")
        data = fh.read(cap + 1)
    if len(data) > cap:
        raise RequestError("too_big")
    return data, st


def utc_stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def link_backup(dirfd: int, name: str) -> str:
    """Hard-link the old file as <name>.solus-backup-<stamp>[-n]; a taken name gets a suffix."""
    stamp = utc_stamp()
    for n in range(100):
        backup = f"{name}.solus-backup-{stamp}" + (f"-{n}" if n else "")
        try:
            os.link(name, backup, src_dir_fd=dirfd, dst_dir_fd=dirfd, follow_symlinks=False)
        except FileExistsError:
            continue
        return backup
    raise RequestError("eexist")


def replace_file(dirfd: int, name: str, data: bytes, expect: str) -> dict[str, Any]:
    """tmp sibling -> fsync -> hard-link backup of the old file -> rename over it."""
    old, st = read_plain_file(dirfd, name, MAX_LINE)
    if st.st_uid != os.getuid():
        raise RequestError("not_owner")
    if sha_hex(old) != expect:
        raise RequestError("stale")
    mode = stat.S_IMODE(st.st_mode)
    tmp = f".{name}.solus-{os.urandom(4).hex()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp, flags, mode, dir_fd=dirfd)
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            if os.fstat(fh.fileno()).st_gid != st.st_gid:  # refuse rather than widen access
                os.fchown(fh.fileno(), -1, st.st_gid)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        backup = link_backup(dirfd, name)
        os.replace(tmp, name, src_dir_fd=dirfd, dst_dir_fd=dirfd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dirfd)
        raise
    os.fsync(dirfd)
    return {"sha256": sha_hex(data), "backup": backup}


# --------------------------------------------------------------------------- code discovery


def remote_url(config: str | None) -> str | None:
    """The first [remote] url from .git/config, without any user:token@ part."""
    in_remote = False
    for raw in (config or "").splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_remote = line.startswith("[remote ")
        elif in_remote:
            hit = re.match(r"url\s*=\s*(.+)$", line)
            if hit:
                return clean_remote(hit.group(1).strip())
    return None


def clean_remote(url: str) -> str | None:
    """scheme://[user:secret@]host[:port]/path -> scheme://host[:port]/path, else None.

    The authority is everything up to the first "/" (a secret may hold # or ?); only what follows
    its LAST "@" is kept. scp-style user@host:path has no scheme and is kept as it is.
    """
    if re.search(r"[\s;]", url):
        return None
    scheme, sep, rest = url.partition("://")
    if sep and not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", scheme):
        return None  # `a:secret@host://x`: what precedes `://` is no scheme
    if not sep:
        # scp form `[user@]host:path`: an @ may sit in a password or in the path, and no split
        # tells which, so more than one @, or no `host:path` after it, gives no URL. Only the
        # conventional `git` user is kept.
        user, at, tail = url.rpartition("@")
        if url.count("@") > 1 or (at and ":" not in tail):
            return None
        return printable(re.split(r"[?#]", url if user == "git" or not at else tail)[0])
    authority, slash, path = rest.partition("/")
    tail = re.split(r"[?#]", authority.rpartition("@")[2] + slash + path)[0]
    host = tail.partition("/")[0]
    if "@" in path or not re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(:[0-9]+)?", host):
        return None
    return printable(scheme + sep + tail)


def resolve_ref(gitdir: str, ref: str) -> str | None:
    if not re.fullmatch(r"refs/[A-Za-z0-9._/+@-]+", ref) or ".." in ref.split("/"):
        return None
    loose = read_small_text(os.path.join(gitdir, ref), 256)
    if loose and re.fullmatch(r"[0-9a-f]{40,64}", loose):
        return loose
    packed = read_small_text(os.path.join(gitdir, "packed-refs"), INDEX_CAP) or ""
    for line in packed.splitlines():
        sha, _, name = line.partition(" ")
        if name == ref and re.fullmatch(r"[0-9a-f]{40,64}", sha):
            return sha
    return None


def index_entries(data: bytes) -> list[Any] | None:
    """(path, mode, size, mtime_s, mtime_ns) of a v2/v3 index; None for anything else."""
    if data[:4] != b"DIRC" or len(data) < 12:
        return None
    version, count = struct.unpack(">II", data[4:12])
    if version not in (2, 3) or count > INDEX_ENTRIES_MAX:
        return None
    out, pos = [], 12
    for _ in range(count):
        if pos + 62 > len(data):
            return None
        words = struct.unpack(">10I", data[pos : pos + 40])
        flags = struct.unpack(">H", data[pos + 60 : pos + 62])[0]
        start = pos + 62 + (2 if version == 3 and flags & 0x4000 else 0)
        end = data.find(b"\x00", start)
        if end < 0:
            return None
        path = data[start:end].decode("utf-8", "surrogateescape")
        out.append((path, words[6], words[9], words[2], words[3]))
        pos += (end - pos + 8) & ~7
    return out


class Budget:
    """Work limits of one find_code request: directories listed, files stat'ed, seconds."""

    def __init__(self) -> None:
        self.dirs, self.stats = SCAN_DIRS_MAX, LSTAT_MAX
        self.deadline = time.monotonic() + FIND_SECONDS
        self.truncated = False

    def spend_dir(self) -> bool:
        self.dirs -= 1
        if self.dirs < 0 or time.monotonic() >= self.deadline:
            self.truncated = True
        return not self.truncated


def entry_changed(repo: str, entry: tuple[Any, ...]) -> bool:
    path, mode, size, mtime_s, mtime_ns = entry
    if mode >> 12 == 0o16 or path.startswith("/") or ".." in path.split("/"):
        return False  # a submodule, or a path we will not stat
    try:
        st = os.lstat(os.path.join(repo, path))
    except OSError:
        return True
    secs, nanos = divmod(st.st_mtime_ns, 10**9)
    return (st.st_size & 0xFFFFFFFF, secs & 0xFFFFFFFF, nanos) != (size, mtime_s, mtime_ns)


def is_dirty(repo: str, gitdir: str, budget: Budget) -> bool | None:
    # A just-written file git smudged as "racily clean" reads as dirty: a harmless false
    # positive. Unknown (None): index v4 (path-compressed), or the stat budget is spent.
    raw = read_small(os.path.join(gitdir, "index"), INDEX_CAP)
    entries = None if raw is None else index_entries(raw)
    if entries is None or len(entries) > budget.stats:
        return None
    budget.stats -= len(entries)
    return any(entry_changed(repo, e) for e in entries)


def git_facts(repo: str, budget: Budget) -> dict[str, Any]:
    """Facts read from .git FILES only: git itself is never run (its config can run programs).
    A `.git` file (worktree, submodule) is not a repo here: it points elsewhere, never followed."""
    gitdir = os.path.join(repo, ".git")
    head = read_small_text(os.path.join(gitdir, "HEAD"), 512) or ""
    branch = commit = None
    if head.startswith("ref: "):
        ref = head[5:].strip()
        branch = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else None
        commit = resolve_ref(gitdir, ref)
    elif re.fullmatch(r"[0-9a-f]{40,64}", head):
        commit = head
    return {
        "branch": printable(branch),
        "commit": commit,
        "remote": remote_url(read_small_text(os.path.join(gitdir, "config"))),
        "dirty": is_dirty(repo, gitdir, budget),
    }


def is_real_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def child_dirs(path: str, budget: Budget) -> list[Any]:
    if not budget.spend_dir():
        return []
    try:
        with os.scandir(path) as it:
            return sorted(e.name for e in it if e.is_dir(follow_symlinks=False))
    except OSError:
        return []


def has_package_xml(src: str, budget: Budget, depth: int = ROS_DEPTH) -> bool:
    if depth < 0 or not is_real_dir(src):
        return False
    if os.path.isfile(os.path.join(src, "package.xml")):
        return True
    names = [d for d in child_dirs(src, budget) if d not in SKIP_DIRS][:64]
    return any(has_package_xml(os.path.join(src, d), budget, depth - 1) for d in names)


def code_entry(path: str, budget: Budget) -> dict[str, Any] | None:
    """A repo or ROS workspace at `path`; facts are read later, only for kept entries."""
    git = is_real_dir(os.path.join(path, ".git"))
    ros = has_package_xml(os.path.join(path, "src"), budget)
    return {"path": path, "git": git, "ros": ros} if git or ros else None


def code_entry_up(path: str, budget: Budget) -> dict[str, Any] | None:
    for _ in range(7):
        found = code_entry(path, budget)
        parent = os.path.dirname(path)
        if found or parent == path or budget.truncated:
            return found
        path = parent
    return None


def scan_root(root: str, depth: int, budget: Budget) -> Iterator[Any]:
    stack = [(root, 0)]
    while stack and not budget.truncated:
        path, level = stack.pop()
        found = code_entry(path, budget)
        if found:
            yield found
        elif level < depth:
            names = [n for n in child_dirs(path, budget) if not n.startswith(".")]
            names = [n for n in names if n not in SKIP_DIRS]
            stack.extend((os.path.join(path, n), level + 1) for n in reversed(names))


# --------------------------------------------------------------------------- the relay


def same_file_up_the_tree(folder: str, home: str) -> bool:
    """True when `folder` is the home or one of its ancestors by file identity, which survives
    letter case, Unicode form and bind mounts that a path string does not."""
    try:
        target = os.stat(folder)
    except OSError:
        return False
    here = home
    while True:
        try:
            if os.path.samestat(target, os.stat(here)):
                return True
        except OSError:
            pass
        parent = os.path.dirname(here)
        if parent == here:
            return False
        here = parent


class Relay:
    def __init__(
        self,
        in_fd: int,
        out_fd: int,
        sys_root: str = "/sys",
        dev_root: str = "/dev",
        proc_root: str = "/proc",
        systemd_dirs: tuple[Any, ...] | None = None,
        idle: float = IDLE_SECONDS,
    ) -> None:
        home = os.path.expanduser("~")
        self.in_fd, self.out_fd, self.idle = in_fd, out_fd, idle
        self.sys_root, self.dev_root, self.proc_root = sys_root, dev_root, proc_root
        self.home = home
        self.systemd_dirs = (
            (os.path.join(home, ".config/systemd/user"), "/etc/systemd/system")
            if systemd_dirs is None
            else systemd_dirs
        )
        self.machine = os.uname().machine
        self.ports: dict[int, OpenPort] = {}
        self.next_handle = 1
        self.inbuf = b""

    # ---- the wire

    def write(self, data: bytes) -> None:
        try:
            while data:
                data = data[os.write(self.out_fd, data) :]
        except BrokenPipeError:
            raise SessionEndError(EXIT_OK) from None

    def reply(self, obj: dict[str, Any]) -> None:
        self.write(json.dumps(obj, separators=(",", ":")).encode("ascii") + b"\n")

    def read_line(self) -> bytes:
        deadline = time.monotonic() + self.idle
        while True:
            end = self.inbuf.find(b"\n")
            if end >= 0:
                line, self.inbuf = self.inbuf[:end], self.inbuf[end + 1 :]
                if len(line) > MAX_LINE:
                    raise SessionEndError(EXIT_PROTOCOL)
                return line
            if len(self.inbuf) > MAX_LINE:
                raise SessionEndError(EXIT_PROTOCOL)
            left = max(0.0, deadline - time.monotonic())
            if not select.select([self.in_fd], [], [], left)[0]:
                raise SessionEndError(EXIT_OK)
            chunk = os.read(self.in_fd, MAX_IO)
            if not chunk:
                raise SessionEndError(EXIT_OK)
            self.inbuf += chunk

    def serve(self, nonce: str, sha: str) -> int:
        info = {
            "v": 1,
            "py": list(sys.version_info[:3]),
            "sha": sha,
            "time_ns": time.time_ns(),
            "mono_ns": time.monotonic_ns(),
        }
        try:
            self.write((f"{PROTO} {nonce} {json.dumps(info)}\n").encode("ascii"))
            while True:
                req = self.parse(self.read_line())
                self.reply(self.handle(req))
                if req["op"] == "bye":
                    return EXIT_OK
        except SessionEndError as end:
            return end.code
        finally:
            for port in self.ports.values():
                os.close(port.fd)
            self.ports.clear()

    @staticmethod
    def parse(line: bytes) -> dict[str, Any]:
        try:
            req = json.loads(line)
        except (ValueError, RecursionError):
            raise SessionEndError(EXIT_PROTOCOL) from None
        if not isinstance(req, dict) or type(req.get("id")) is not int:
            raise SessionEndError(EXIT_PROTOCOL)
        if not isinstance(req.get("op"), str):
            raise SessionEndError(EXIT_PROTOCOL)
        return req

    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"id": req["id"]}
        try:
            fn = getattr(self, "op_" + req["op"], None)
            if fn is None:
                raise RequestError("unsupported")
            out.update(fn(req))
            out["ok"] = True
        except RequestError as exc:
            out.update(ok=False, error=exc.code)
        except OSError as exc:
            out.update(ok=False, error=errno.errorcode.get(exc.errno or 0, "eio").lower())
        except termios.error:  # not an OSError before Python 3.12
            out.update(ok=False, error="tty_error")
        except Exception:  # a bug here must not take the session down or leak a path
            out.update(ok=False, error="internal")
        return out

    # ---- simple ops

    def op_ping(self, req: dict[str, Any]) -> dict[str, Any]:
        return {"time_ns": time.time_ns(), "mono_ns": time.monotonic_ns()}

    def op_bye(self, req: dict[str, Any]) -> dict[str, Any]:
        return {}

    def op_fs_stat(self, req: dict[str, Any]) -> dict[str, Any]:
        path = arg_str(req, "path")
        real = os.path.realpath(path)
        if any(blocked_path([c for c in p.split("/") if c]) for p in (path, real)):
            raise RequestError("bad_path")
        home = os.path.realpath(self.home)
        holds = home == real or home.startswith(real.rstrip("/") + "/")  # the folder is or holds it
        holds = holds or same_file_up_the_tree(real, home)
        return {"realpath": real, "dir": os.path.isdir(real), "holds_home": holds}

    # ---- serial ports

    def port_info(self, name: str) -> dict[str, Any] | None:
        real = os.path.realpath(os.path.join(self.sys_root, "class/tty", name, "device"))
        path = os.path.join(self.dev_root, name)
        found = usb_device(real)
        try:
            node = node_of(path)
        except OSError:
            return None
        if found is None:
            return None
        usbdev, iface = found
        loc = os.path.basename(iface)
        info: dict[str, Any] = {
            "name": name,
            "path": path,
            "node": node,
            "connected_ms": connected_ms(usbdev),
        }
        info["location"] = printable(loc[:-4] if loc.endswith(":1.0") else loc)
        info["by_id"] = self.by_id(name)
        for key, attr in (
            ("vid", "idVendor"),
            ("pid", "idProduct"),
            ("serial", "serial"),
            ("manufacturer", "manufacturer"),
            ("product", "product"),
        ):
            info[key] = printable(read_small_text(os.path.join(usbdev, attr), 256))
        return {k: v for k, v in info.items() if v is not None}

    def by_id(self, name: str) -> str | None:
        base = os.path.join(self.dev_root, "serial/by-id")
        target = os.path.realpath(os.path.join(self.dev_root, name))
        try:
            entries = sorted(os.listdir(base))
        except OSError:
            return None
        for entry in entries:
            if os.path.realpath(os.path.join(base, entry)) == target:
                return printable(entry)
        return None

    def list_ports(self) -> list[Any]:
        try:
            names = sorted(os.listdir(os.path.join(self.sys_root, "class/tty")))
        except OSError:
            return []
        infos = [self.port_info(n) for n in names if TTY_NAME.fullmatch(n)]
        return [i for i in infos if i is not None]

    def op_list(self, req: dict[str, Any]) -> dict[str, Any]:
        return {"ports": self.list_ports()}

    def holder_elsewhere(self, rdev: int) -> bool:
        """Is this character device open in another process of ours (same uid)?"""
        try:
            pids = os.listdir(self.proc_root)
        except OSError:
            return False
        me, uid = str(os.getpid()), os.getuid()
        return any(self.holds(p, uid, rdev) for p in pids if p.isdigit() and p != me)

    def holds(self, pid: str, uid: int, rdev: int) -> bool:
        base = os.path.join(self.proc_root, pid)
        try:
            if os.stat(base).st_uid != uid:
                return False
            for fd in os.listdir(os.path.join(base, "fd")):
                st = os.stat(os.path.join(base, "fd", fd))
                if stat.S_ISCHR(st.st_mode) and st.st_rdev == rdev:
                    return True
        except OSError:
            return False
        return False

    def claim(self, fd: int, rdev: int) -> None:
        st = os.fstat(fd)
        if not stat.S_ISCHR(st.st_mode):
            raise RequestError("not_char")
        if st.st_rdev != rdev:
            raise RequestError("changed")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RequestError("busy") from None
        if self.holder_elsewhere(rdev):
            raise RequestError("busy")
        make_raw(fd)

    def op_open(self, req: dict[str, Any]) -> dict[str, Any]:
        info = {p["path"]: p for p in self.list_ports()}.get(arg_str(req, "path"))
        if info is None:
            raise RequestError("not_listed")
        if len(self.ports) >= MAX_HANDLES:
            raise RequestError("too_many")
        real = os.path.realpath(info["path"])
        if not real.startswith(("/dev/", os.path.realpath(self.dev_root) + "/")):
            raise RequestError("not_listed")
        if self.holder_elsewhere(info["node"]["rdev"]):  # before the open re-asserts DTR/RTS
            raise RequestError("busy")
        fd = os.open(real, PORT_FLAGS)
        try:
            self.claim(fd, info["node"]["rdev"])
        except BaseException:
            os.close(fd)
            raise
        handle = self.next_handle
        self.next_handle += 1
        self.ports[handle] = OpenPort(fd)
        return {"h": handle, "node": info["node"]}

    def port(self, req: dict[str, Any]) -> OpenPort:
        port = self.ports.get(arg_int(req, "h", 1, 1 << 31))
        if port is None:
            raise RequestError("bad_handle")
        return port

    def op_baud(self, req: dict[str, Any]) -> dict[str, Any]:
        port, rate = self.port(req), arg_int(req, "rate", 50, 4_000_000)
        const = getattr(termios, f"B{rate}", None)
        if isinstance(const, int):
            attrs = termios.tcgetattr(port.fd)
            attrs[4] = attrs[5] = const
            termios.tcsetattr(port.fd, termios.TCSANOW, attrs)
        elif self.machine in ASM_GENERIC:
            fields = list(TERMIOS2.unpack(fcntl.ioctl(port.fd, TCGETS2, bytes(TERMIOS2.size))))
            fields[2] = (fields[2] & ~CBAUD) | BOTHER
            fields[6] = fields[7] = rate
            fcntl.ioctl(port.fd, TCSETS2, TERMIOS2.pack(*fields))
        else:
            raise RequestError("unsupported")
        return {}

    @staticmethod
    def gather(port: OpenPort, enough: Callable[[bytes], bool], wait: float) -> None:
        """Read into port.buf until `enough(buf)` or `wait` seconds (pyserial semantics)."""
        end = time.monotonic() + wait
        while not enough(port.buf):
            left = max(0.0, end - time.monotonic())
            if not select.select([port.fd], [], [], left)[0]:
                return
            try:
                chunk = os.read(port.fd, 4096)
            except BlockingIOError:
                continue
            if not chunk:
                raise RequestError("eof")
            port.buf += chunk

    def op_read(self, req: dict[str, Any]) -> dict[str, Any]:
        port = self.port(req)
        n, wait = arg_int(req, "n", 0, MAX_IO), arg_num(req, "t", 0, MAX_WAIT)
        self.gather(port, lambda buf: len(buf) >= n, wait)
        data, port.buf = port.buf[:n], port.buf[n:]
        return {"data": b64(data)}

    def op_readline(self, req: dict[str, Any]) -> dict[str, Any]:
        port = self.port(req)
        most, wait = arg_int(req, "max", 1, MAX_IO), arg_num(req, "t", 0, MAX_WAIT)
        self.gather(port, lambda buf: b"\n" in buf[:most] or len(buf) >= most, wait)
        nl = port.buf.find(b"\n", 0, most)
        cut = nl + 1 if nl >= 0 else min(len(port.buf), most)
        data, port.buf = port.buf[:cut], port.buf[cut:]
        return {"data": b64(data)}

    def op_write(self, req: dict[str, Any]) -> dict[str, Any]:
        port, data = self.port(req), arg_data(req, "data", MAX_IO)
        if "until" in req and time.monotonic_ns() > arg_int(req, "until", 0, 1 << 62):
            raise RequestError("late")  # SOLUSDEV-330 P12: a write the link held up is dropped
        end, sent = time.monotonic() + MAX_WAIT, 0
        while sent < len(data):
            left = end - time.monotonic()
            if left <= 0:
                raise RequestError("timeout")
            if select.select([], [port.fd], [], left)[1]:
                try:
                    sent += os.write(port.fd, data[sent:])
                except BlockingIOError:
                    continue
        return {"n": sent}

    def op_flush(self, req: dict[str, Any]) -> dict[str, Any]:
        # ponytail: polls the tty output queue (tcdrain has no timeout and would wedge the
        # relay on a board that stops reading); bytes already in the adapter are not counted.
        fd, end = self.port(req).fd, time.monotonic() + MAX_WAIT
        while out_queue(fd):
            if time.monotonic() >= end:
                raise RequestError("timeout")
            time.sleep(0.005)
        return {}

    def op_close(self, req: dict[str, Any]) -> dict[str, Any]:
        port = self.port(req)
        del self.ports[req["h"]]
        os.close(port.fd)
        return {}

    # ---- files

    def op_fs_read(self, req: dict[str, Any]) -> dict[str, Any]:
        comps, cap = fs_components(req), arg_int(req, "max", 0, READ_MAX)
        dirfd = open_dir(comps[:-1])
        try:
            data = read_plain_file(dirfd, comps[-1], cap)[0]
        finally:
            os.close(dirfd)
        return {"data": b64(data), "sha256": sha_hex(data)}

    def op_fs_write(self, req: dict[str, Any]) -> dict[str, Any]:
        data, expect = arg_data(req, "data", MAX_LINE), arg_sha(req, "expect_sha256")
        comps = fs_components(req, write=True)
        dirfd = open_dir(comps[:-1])
        try:
            return replace_file(dirfd, comps[-1], data, expect)
        finally:
            os.close(dirfd)

    # ---- code discovery

    def service_dirs(self) -> list[Any]:
        out = []
        for base in self.systemd_dirs:
            try:
                units = sorted(n for n in os.listdir(base) if n.endswith(".service"))
            except OSError:
                continue
            for unit in units:
                for line in (read_small_text(os.path.join(base, unit)) or "").splitlines():
                    key, _, val = line.partition("=")
                    val = val.strip().lstrip("-!")
                    if key.strip() == "WorkingDirectory" and val.startswith(("~", "/")):
                        out.append(self.home + val[1:] if val.startswith("~") else val)
        return out

    def process_dirs(self) -> list[Any]:
        out: list[Any] = []
        uid = os.getuid()
        try:
            pids = sorted(p for p in os.listdir(self.proc_root) if p.isdigit())
        except OSError:
            return out
        for pid in pids:
            try:
                if os.stat(os.path.join(self.proc_root, pid)).st_uid == uid:
                    out.append(os.readlink(os.path.join(self.proc_root, pid, "cwd")))
            except OSError:
                continue
        return out

    def candidates(self, roots: list[Any], depth: int, budget: Budget) -> Iterator[Any]:
        """(via, entry) in priority order; each source is walked lazily so the cap stops it."""
        for root in roots:
            yield from (("root", e) for e in scan_root(root, depth, budget))
        for path in self.service_dirs():
            yield "systemd", code_entry_up(path, budget)
        for path in dict.fromkeys(self.process_dirs()):
            yield "proc", code_entry_up(path, budget)

    def op_find_code(self, req: dict[str, Any]) -> dict[str, Any]:
        # A root that is a link, or runs through one, would take the walk out of the folder the
        # person approved: it is skipped (the walk below never follows a link either).
        roots = [
            r
            for r in arg_abs_list(req, "roots", FIND_ROOTS_MAX)
            if os.path.realpath(r) == os.path.normpath(r)
        ]
        depth, cap = arg_int(req, "depth", 0, 3), arg_int(req, "max", 1, 64)
        budget = Budget()
        found: dict[str, Any] = {}
        for via, entry in self.candidates(roots, depth, budget):
            if entry is None or entry["path"] in found:
                continue
            if len(found) >= cap:
                budget.truncated = True
                break
            found[entry["path"]] = dict(entry, via=via)
        for entry in found.values():
            entry["git"] = git_facts(entry["path"], budget) if entry["git"] else None
        return {"found": list(found.values()), "truncated": budget.truncated}


# --------------------------------------------------------------------------- entry point


def detach_stdout() -> int:
    """Keep the real stdout as the private protocol fd; fd 1 then points at stderr."""
    proto = os.dup(1)
    os.dup2(2, 1)
    return proto


def own_sha(path: str) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        return sha_hex(fh.read())


def out_queue(fd: int) -> int:
    """Bytes still queued in the tty's output buffer (TIOCOUTQ)."""
    return int(struct.unpack("i", fcntl.ioctl(fd, termios.TIOCOUTQ, bytes(4)))[0])


def main(argv: list[Any]) -> int:
    if os.geteuid() == 0:  # ADR-034: runs as the user, never root
        return EXIT_ROOT
    if len(argv) != 2 or not re.fullmatch(r"[0-9a-f]{32}", argv[1]):
        return EXIT_NONCE
    sha = own_sha(argv[0])
    if sha is None or os.path.basename(argv[0]) != sha + ".pyz":
        return EXIT_HASH
    return Relay(0, detach_stdout()).serve(argv[1], sha)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
