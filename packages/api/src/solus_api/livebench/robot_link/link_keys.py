"""The robot link's key schedule, cipher, nonces and replay window (P10-02; spec 1.4).

Decision 41 (10.4) and ADR-044 item 5: the streamer issues a one-time 32-byte session key over
the pinned SSH channel; HKDF-SHA256 (RFC 5869), salted with `b"solus-link/1" + link_id +
laptop_salt`, derives one ChaCha20-Poly1305 key per direction. The 96-bit nonce is the
direction byte, three zero bytes and the 64-bit counter of the outer header, which a sender
takes from its `SendCounter` (from 1, never again, stopping before `COUNTER_MAX`), so no nonce
is used twice under one key. A `ReplayWindow` refuses a counter seen before or too old; it is
checked before the tag and committed only after it verifies. Key material lives only in this
module's objects: never logged, never in an exception's text or a `repr`.
"""

from __future__ import annotations

import struct
from enum import IntEnum
from typing import Final, NoReturn

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from solus_api.livebench.robot_link.link_types import (
    COUNTER_MAX,
    REPLAY_WINDOW,
    TAG_BYTES,
    LinkRefusalError,
)

KEY_BYTES: Final = 32
LINK_ID_BYTES: Final = 8
LAPTOP_SALT_BYTES: Final = 32
NONCE_BYTES: Final = 12
KDF_LABEL: Final = b"solus-link/1"
INFO_R2L: Final = b"solus-link/1 r2l"
INFO_L2R: Final = b"solus-link/1 l2r"
_LK_NONCE: Final = struct.Struct(">B3xQ")
_LK_WINDOW_MASK: Final = (1 << REPLAY_WINDOW) - 1


class LinkDirection(IntEnum):
    """Which way a datagram travels; its value is the nonce's first byte."""

    R2L = 1  # robot to laptop
    L2R = 2  # laptop to robot


def hkdf_sha256(ikm: bytes | bytearray, *, salt: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869 extract-then-expand with SHA-256."""
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def _lk_counter_ok(counter: int) -> bool:
    return 1 <= counter < COUNTER_MAX


def link_nonce(direction: LinkDirection, counter: int) -> bytes:
    """`direction ‖ 00 00 00 ‖ counter (u64 big-endian)`: one nonce per (direction, counter)."""
    if not _lk_counter_ok(counter):
        raise LinkRefusalError("counter")
    return _LK_NONCE.pack(direction, counter)


def _lk_wipe(secret: bytes | bytearray) -> None:
    if isinstance(secret, bytearray):
        secret[:] = bytes(len(secret))


class LinkKeys:
    """The two directions' keys of one link, and their ciphers. Holds nothing else.

    Takes ownership of the two bytearrays: `forget()` zeroes them and drops the ciphers.
    """

    __slots__ = ("_aead_l2r", "_aead_r2l", "_l2r", "_r2l")

    def __init__(self, r2l: bytearray, l2r: bytearray) -> None:
        if len(r2l) != KEY_BYTES or len(l2r) != KEY_BYTES:
            raise LinkRefusalError("key")
        self._r2l = r2l
        self._l2r = l2r
        self._aead_r2l: ChaCha20Poly1305 | None = ChaCha20Poly1305(r2l)
        self._aead_l2r: ChaCha20Poly1305 | None = ChaCha20Poly1305(l2r)

    def _aead(self, direction: LinkDirection) -> ChaCha20Poly1305:
        aead = self._aead_r2l if direction is LinkDirection.R2L else self._aead_l2r
        if aead is None:
            raise LinkRefusalError("forgotten")
        return aead

    def seal(self, direction: LinkDirection, counter: int, header: bytes, plain: bytes) -> bytes:
        """Ciphertext and tag of `plain`, `header` authenticated as associated data."""
        aead = self._aead(direction)
        return aead.encrypt(link_nonce(direction, counter), plain, header)

    def unseal(self, direction: LinkDirection, counter: int, header: bytes, sealed: bytes) -> bytes:
        """The plaintext, or `LinkRefusalError("tag")` when anything was changed."""
        aead = self._aead(direction)
        nonce = link_nonce(direction, counter)
        if len(sealed) < TAG_BYTES:
            raise LinkRefusalError("tag")
        try:
            return aead.decrypt(nonce, sealed, header)
        except InvalidTag:
            raise LinkRefusalError("tag") from None

    def forget(self) -> None:
        """Zero both keys and drop the ciphers; every later use is refused (`forgotten`)."""
        _lk_wipe(self._r2l)
        _lk_wipe(self._l2r)
        self._aead_r2l = None
        self._aead_l2r = None

    def __repr__(self) -> str:
        return f"LinkKeys(forgotten={self._aead_r2l is None})"

    def __reduce__(self) -> NoReturn:
        raise TypeError("link keys are never pickled or copied")

    def __copy__(self) -> NoReturn:
        raise TypeError("link keys are never pickled or copied")


def derive_link_keys(
    session_key: bytes | bytearray, link_id: bytes, laptop_salt: bytes | bytearray
) -> LinkKeys:
    """HKDF over the session key, salted by the link id and the laptop's salt (1.4).

    A session key or salt handed in as a bytearray is zeroed once the two keys exist.
    """
    sizes = (len(session_key), len(link_id), len(laptop_salt))
    if sizes != (KEY_BYTES, LINK_ID_BYTES, LAPTOP_SALT_BYTES):
        raise LinkRefusalError("key")
    salt = KDF_LABEL + bytes(link_id) + bytes(laptop_salt)
    r2l = bytearray(hkdf_sha256(session_key, salt=salt, info=INFO_R2L, length=KEY_BYTES))
    l2r = bytearray(hkdf_sha256(session_key, salt=salt, info=INFO_L2R, length=KEY_BYTES))
    _lk_wipe(session_key)
    _lk_wipe(laptop_salt)
    return LinkKeys(r2l, l2r)


class SendCounter:
    """A sender's counter, one space for UDP and SSH: from 1, never repeated, refused at the max."""

    __slots__ = ("_next",)

    def __init__(self, first: int = 1) -> None:
        if not 1 <= first <= COUNTER_MAX:
            raise LinkRefusalError("counter")
        self._next = first

    def take(self) -> int:
        """The next counter; `LinkRefusalError("exhausted")` once `COUNTER_MAX` is reached."""
        if self._next >= COUNTER_MAX:
            raise LinkRefusalError("exhausted")
        value = self._next
        self._next = value + 1
        return value

    def __repr__(self) -> str:
        return f"SendCounter(next={self._next})"


class ReplayWindow:
    """The highest counter seen and a bitmap of the `REPLAY_WINDOW` counters at and below it."""

    __slots__ = ("_highest", "_seen")

    def __init__(self) -> None:
        self._highest = 0
        self._seen = 0  # bit i: the counter `highest - i` was accepted

    def fresh(self, counter: int) -> bool:
        """True when `counter` is in range, inside the window and not seen. Changes nothing."""
        if not _lk_counter_ok(counter):
            return False
        if counter > self._highest:
            return True
        age = self._highest - counter
        return age < REPLAY_WINDOW and not (self._seen >> age) & 1

    def commit(self, counter: int) -> None:
        """Mark `counter` seen; call only after its tag verified."""
        if not self.fresh(counter):
            raise LinkRefusalError("replay")
        if counter > self._highest:
            shift = counter - self._highest
            moved = self._seen << shift if shift < REPLAY_WINDOW else 0
            self._seen = (moved | 1) & _LK_WINDOW_MASK
            self._highest = counter
        else:
            self._seen |= 1 << (self._highest - counter)

    def __repr__(self) -> str:
        return f"ReplayWindow(highest={self._highest})"
