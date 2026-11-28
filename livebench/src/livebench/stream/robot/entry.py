"""The streamer's entry point (P10-03; spec 1.5): its own checks before anything else.

Started as `/usr/bin/python3 -I -S -B ~/.solus/stream/<sha256>.pyz <nonce> <link|pull>`; the
zipapp's `__main__.py` calls `stream_main(sys.argv)`. It refuses root (exit 5), any argv but a
32-lowercase-hex nonce and a mode (exit 2), and a file whose SHA-256 is not its name or that is
reached through a symlink (exit 3). Only then does fd 1 move to stderr, the real stdout staying
the private protocol channel, and the streamer runs.
"""

from __future__ import annotations

import hashlib
import os
import re

from . import streamer

_EN_NONCE = re.compile(r"[0-9a-f]{32}")
_EN_MODES = ("link", "pull")
_EN_FILE_MAX = 64 * 1024 * 1024  # far above the streamer's size; a larger file is not it


def _en_own_sha(path: str) -> str | None:
    """The SHA-256 of the file at `path`, read without following a symlink; None if refused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    digest, size = hashlib.sha256(), 0
    with os.fdopen(fd, "rb") as handle:
        while size <= _EN_FILE_MAX and (chunk := handle.read(1 << 20)):
            digest.update(chunk)
            size += len(chunk)
    return None if size > _EN_FILE_MAX else digest.hexdigest()


def _en_detach() -> int:
    """Keep the real stdout as the protocol's descriptor; fd 1 then points at stderr."""
    proto = os.dup(1)
    os.dup2(2, 1)
    return proto


def stream_main(argv: list[str], in_fd: int = 0, out_fd: int | None = None) -> int:
    """`<file> <nonce> <mode>`: the root, argv and digest checks, then the streamer."""
    if os.geteuid() == 0:  # ADR-034: as the user, never root
        return streamer.STREAM_EXIT_ROOT
    if len(argv) != 3 or not _EN_NONCE.fullmatch(argv[1]) or argv[2] not in _EN_MODES:
        return streamer.STREAM_EXIT_ARGV
    sha = _en_own_sha(argv[0])
    if sha is None or os.path.basename(argv[0]) != sha + ".pyz":
        return streamer.STREAM_EXIT_DIGEST
    out = _en_detach() if out_fd is None else out_fd
    return streamer.serve_stream(argv[1], argv[2], sha, in_fd, out)
