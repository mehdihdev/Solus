"""What a brain reached over SSH records beside its config item (SOLUSDEV-326 P6-T6).

A robot computer is identified by its pinned host key (`ssh:<fp>`), never its name: `host` is a
label, and `address`, `user` and `port` are connection facts that change. Frozen, bounded models;
every one re-validates what the graph hands back, since DB text is never trusted.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, AwareDatetime, Field

from solus_api.connectors.contracts import FrozenModel
from solus_api.connectors.local_folder import normalize_remote

MAX_HOST_CODE: Final = 64
MAX_APPROVED_FOLDERS: Final = 32
MAX_PATH: Final = 512
#: ssh-keygen's `SHA256:<unpadded base64>` of a key blob.
FINGERPRINT_PATTERN: Final = r"^SHA256:[A-Za-z0-9+/]{43}$"
_DNS_LABEL: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
USER_PATTERN: Final = r"^[a-z_][a-z0-9_.-]{0,31}$"


def host_label(text: str) -> str:
    """`text` as a host: an RFC 1123 name of at most 253 characters, lower-cased, or an IPv4/IPv6
    literal (no zone id) in its canonical form. Nothing may start with `-`, hold a space or any
    other character ssh could read as an option. Raises ValueError."""
    if not isinstance(text, str) or not text or text.startswith("-"):
        raise ValueError("not a host name or address")
    try:
        if "%" not in text:  # a zone id is no part of an address ssh is given
            ip = ipaddress.ip_address(text)
            mapped = getattr(ip, "ipv4_mapped", None)
            return str(mapped or ip).lower()
    except ValueError:
        pass
    name = text.lower()
    last = name.rsplit(".", 1)[-1]
    # the C resolver reads `2130706433`, `127.1` and `0x7f.1` as IPv4: a name never ends so
    if (
        len(name) > 253
        or not all(_DNS_LABEL.fullmatch(part) for part in name.split("."))
        or last.isdigit()
        or last.startswith("0x")
    ):
        raise ValueError("not a host name or address")
    return name


def _absolute(path: str) -> str:
    if not path.startswith("/") or ".." in path.split("/") or not path.isprintable():
        raise ValueError("an absolute path without '..' is required")
    return path


def _remote(url: str) -> str:
    """The remote with its userinfo, query and fragment cut, and only if it is printable,
    unpadded and `normalize_remote` reads it."""
    if not url.isprintable() or url != url.strip():
        raise ValueError("not a git remote")
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    if normalize_remote(url, gitlab_host=None) is None:
        raise ValueError("not a git remote")
    if "://" not in url:
        return url.split("@", 1)[-1] if "@" in url.split(":", 1)[0] else url
    parts = urlsplit(url)
    return parts._replace(netloc=parts.netloc.rpartition("@")[2]).geturl()


def _branch(name: str) -> str:
    if name.startswith("-") or ".." in name:
        raise ValueError("not a branch name")
    return name


Host = Annotated[str, Field(max_length=253), AfterValidator(host_label)]
AbsolutePath = Annotated[str, Field(min_length=1, max_length=MAX_PATH), AfterValidator(_absolute)]


class SshFacts(FrozenModel):
    """`by` is the member these facts, and the folders approved beside them, belong to: another
    member's connect replaces them, and a runner is only ever handed its caller's own."""

    by: uuid.UUID | None = None
    host: Host  # the label: as found or named
    address: Host  # where it last answered
    user: str = Field(pattern=USER_PATTERN, max_length=32)
    port: int = Field(ge=1, le=65535)


class HostKeyFacts(FrozenModel):
    key_type: Literal[
        "ssh-ed25519",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
        "ssh-rsa",
    ]
    fingerprint: str = Field(pattern=FINGERPRINT_PATTERN)
    pinned_at: AwareDatetime


class HostCode(FrozenModel):
    path: AbsolutePath
    kind: Literal["repo", "ros_workspace", "unit", "process"]
    remote: Annotated[str, Field(max_length=256), AfterValidator(_remote)] | None = None
    branch: (
        Annotated[str, Field(pattern=r"^[A-Za-z0-9._/-]{1,128}$"), AfterValidator(_branch)] | None
    ) = None
    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{7,64}$")] | None = None
    dirty: bool | None = None


HostCodeList = Annotated[list[HostCode], Field(max_length=MAX_HOST_CODE)]
ApprovedFolders = Annotated[list[AbsolutePath], Field(max_length=MAX_APPROVED_FOLDERS)]
