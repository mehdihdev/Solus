"""The streamer's wire: datagrams, SSH records, HKDF, the cipher loader, the replay window.

The laptop's wire (P10-02, spec 1.3 and 1.4) again, in Python 3.8's standard library; the golden
vectors hold the two equal. Every parser reads untrusted bytes: sizes first, then the vectors'
order (size, magic, version, type, counter, link, replay, tag, inner header, payload); the one
exception raised is `StreamRefusalError`, whose text is one fixed word. Keys never reach a repr.
The cipher is the computer's own ChaCha20-Poly1305, only from a root-owned system directory no
one else may write and only after RFC 8439's test vector passes; else there is none (`None`).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import stat
import struct
import sys
from typing import Any, Callable, NamedTuple, Sequence

MAGIC, WIRE_VERSION = b"SL", 1
DATAGRAM_MAX = 1200  # never fragmented on an IPv6 path
RECV_BUFFER = 2048  # larger than a datagram, so an oversize one is seen whole and refused
OUTER_BYTES, INNER_BYTES, TAG_BYTES = 20, 20, 16
PAYLOAD_MAX = DATAGRAM_MAX - OUTER_BYTES - INNER_BYTES - TAG_BYTES  # 1144
UNIT_MAX_BYTES, FRAG_MAX = 1024 * 1024, 917
COUNTER_MAX = 2**48  # a sender stops before it
REPLAY_WINDOW, CHANNEL_MAX, CONTROL_CHANNEL = 2048, 1023, 0xFFFF
CONTROL_LINE_MAX = 1024 * 1024
# the most a channel's agreed units and bytes a second in `open` may say (the laptop's own bounds)
CHANNEL_UNITS_MAX, CHANNEL_BYTES_MAX = 10_000, 6 * 1024 * 1024
KEY_BYTES, LINK_ID_BYTES, SALT_BYTES = 32, 8, 32
R2L, L2R = 1, 2  # robot to laptop, laptop to robot: the nonce's first byte
DATA, HELLO, ACK, ECHO, ECHO_REPLY, BYE = 1, 2, 3, 4, 5, 6
KIND_JSON, KIND_DATAGRAM, KIND_PLAIN = 0x4A, 0x44, 0x50
FLAG_KEY_UNIT, FLAG_ZLIB = 0x01, 0x02
RECORD_HEAD = 5
SEALED_MIN = OUTER_BYTES + INNER_BYTES + TAG_BYTES  # 56
PLAIN_MIN, PLAIN_MAX = OUTER_BYTES + INNER_BYTES, DATAGRAM_MAX - TAG_BYTES  # 40, 1184
KDF_LABEL = b"solus-link/1"

_WR_OUTER, _WR_INNER = struct.Struct(">2sBB8sQ"), struct.Struct(">HIqHHBB")
_WR_RECORD, _WR_NONCE = struct.Struct(">BI"), struct.Struct(">B3xQ")
_WR_HELLO, _WR_ECHO, _WR_ECHO_REPLY = (
    struct.Struct(">qH"),
    struct.Struct(">q16x"),
    struct.Struct(">qqq"),
)
_WR_SENDS = {R2L: frozenset((DATA, ACK, ECHO_REPLY, BYE)), L2R: frozenset((HELLO, ECHO, BYE))}
_WR_CONTROL_PAYLOAD = {HELLO: _WR_HELLO.size, ACK: 0, ECHO: _WR_ECHO.size, ECHO_REPLY: 24, BYE: 0}
_WR_RECORD_BOUNDS = {
    KIND_JSON: (1, CONTROL_LINE_MAX),
    KIND_DATAGRAM: (SEALED_MIN, DATAGRAM_MAX),
    KIND_PLAIN: (PLAIN_MIN, PLAIN_MAX),
}
_WR_FLAGS, _WR_WINDOW_MASK = FLAG_KEY_UNIT | FLAG_ZLIB, (1 << REPLAY_WINDOW) - 1
# RFC 8439 section 2.8.2, the AEAD's published test vector: key, nonce, associated data, text
_WR_TEST = (bytes(range(0x80, 0xA0)), bytes.fromhex("070000004041424344454647"))
_WR_TEST_AAD = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
_WR_TEST_PLAIN = (
    b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the"
    b" future, sunscreen would be it."
)
_WR_TEST_SEALED = bytes.fromhex(
    "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d63dbea45e8ca9671282fafb69"
    "da92728b1a71de0a9e060b2905d6a5b67ecd3b3692ddbd7f2d778b8c9803aee328091b58fab324e4fad67594"
    "5585808b4831d7bc3ff4def08e4b7a9de576d26586cec64b61161ae10b594f09e26a7e902ecbd0600691"
)


class StreamRefusalError(Exception):
    """A refused datagram, record, payload or key use. Its text is one fixed word, never input."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class StreamInner(NamedTuple):
    channel: int
    channel_seq: int = 0
    producer_us: int = 0
    frag_index: int = 0
    frag_count: int = 1
    flags: int = 0


class StreamDatagram(NamedTuple):
    dtype: int
    counter: int
    inner: StreamInner
    payload: bytes


def hkdf_extract(salt: bytes, ikm: bytes | bytearray) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    """RFC 5869's expand with SHA-256."""
    if not 0 < length <= 255 * 32:
        raise StreamRefusalError("key")
    out, block, index = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes((index,)), hashlib.sha256).digest()
        out, index = out + block, index + 1
    return out[:length]


def _wr_wipe(secret: bytes | bytearray) -> None:
    if isinstance(secret, bytearray):
        secret[:] = bytes(len(secret))


def derive_robot_keys(
    session_key: bytes | bytearray, link_id: bytes, laptop_salt: bytes | bytearray
) -> tuple[bytearray, bytearray]:
    """`(k_r2l, k_l2r)` (1.4); a session key or salt given as a bytearray is zeroed after."""
    if (len(session_key), len(link_id), len(laptop_salt)) != (KEY_BYTES, LINK_ID_BYTES, SALT_BYTES):
        raise StreamRefusalError("key")
    prk = hkdf_extract(KDF_LABEL + bytes(link_id) + bytes(laptop_salt), session_key)
    r2l = bytearray(hkdf_expand(prk, KDF_LABEL + b" r2l", KEY_BYTES))
    l2r = bytearray(hkdf_expand(prk, KDF_LABEL + b" l2r", KEY_BYTES))
    _wr_wipe(session_key)
    _wr_wipe(laptop_salt)
    return r2l, l2r


def _wr_nonce(direction: int, counter: int) -> bytes:
    if not 1 <= counter < COUNTER_MAX:
        raise StreamRefusalError("counter")
    return _WR_NONCE.pack(direction, counter)


class StreamCipher:
    """One link's two directions' keys (bytearrays it owns) and their ciphers. Nothing else."""

    __slots__ = ("_aeads", "_keys")

    def __init__(self, aead_cls: Any, r2l: bytearray, l2r: bytearray) -> None:
        if len(r2l) != KEY_BYTES or len(l2r) != KEY_BYTES:
            raise StreamRefusalError("key")
        self._keys = (r2l, l2r)
        self._aeads: dict[int, Any] | None = {R2L: aead_cls(bytes(r2l)), L2R: aead_cls(bytes(l2r))}

    def _aead(self, direction: int) -> Any:
        if self._aeads is None:
            raise StreamRefusalError("forgotten")
        return self._aeads[direction]

    def seal(self, direction: int, counter: int, header: bytes, plain: bytes) -> bytes:
        return bytes(self._aead(direction).encrypt(_wr_nonce(direction, counter), plain, header))

    def unseal(self, direction: int, counter: int, header: bytes, sealed: bytes) -> bytes:
        aead, nonce = self._aead(direction), _wr_nonce(direction, counter)
        try:
            return bytes(aead.decrypt(nonce, sealed, header))
        except Exception:  # the library's own tag error, or a length it refuses
            raise StreamRefusalError("tag") from None

    def forget(self) -> None:
        """Zero both keys and drop the ciphers; every later use is refused (`forgotten`)."""
        for key in self._keys:
            _wr_wipe(key)
        self._aeads = None

    def __repr__(self) -> str:
        return f"StreamCipher(forgotten={self._aeads is None})"

    def __reduce__(self) -> Any:
        raise TypeError("link keys are never pickled or copied")


class StreamWindow:
    """The highest counter accepted and a bitmap of the `REPLAY_WINDOW` counters below it."""

    __slots__ = ("_highest", "_seen")

    def __init__(self) -> None:
        self._highest, self._seen = 0, 0  # bit i of `_seen`: counter `highest - i` was accepted

    def fresh(self, counter: int) -> bool:
        if not 1 <= counter < COUNTER_MAX:
            return False
        age = self._highest - counter
        return age < 0 or (age < REPLAY_WINDOW and not (self._seen >> age) & 1)

    def commit(self, counter: int) -> None:
        """Mark `counter` seen; only after its tag verified."""
        if not self.fresh(counter):
            raise StreamRefusalError("replay")
        if counter > self._highest:
            shift = counter - self._highest
            moved = self._seen << shift if shift < REPLAY_WINDOW else 0
            self._seen, self._highest = (moved | 1) & _WR_WINDOW_MASK, counter
        else:
            self._seen |= 1 << (self._highest - counter)


def _wr_check_payload(dtype: int, payload: bytes) -> None:
    size = _WR_CONTROL_PAYLOAD.get(dtype)
    if size is not None and len(payload) != size:
        raise StreamRefusalError("payload")
    if dtype == DATA and len(payload) > PAYLOAD_MAX:
        raise StreamRefusalError("size")
    if dtype == HELLO:
        wire_unhello(payload)
    elif dtype == ECHO:
        wire_unecho(payload)


def _wr_check_inner(dtype: int, inner: StreamInner, payload: bytes, reserved: int = 0) -> None:
    control = dtype != DATA
    if inner.channel != CONTROL_CHANNEL if control else not 0 <= inner.channel <= CHANNEL_MAX:
        raise StreamRefusalError("channel")
    if not 0 <= inner.frag_index < inner.frag_count <= (1 if control else FRAG_MAX):
        raise StreamRefusalError("frag")
    if inner.flags & ~_WR_FLAGS or (control and inner.flags):
        raise StreamRefusalError("flags")
    if reserved:
        raise StreamRefusalError("reserved")
    _wr_check_payload(dtype, payload)


def _wr_body(dtype: int, inner: StreamInner, payload: bytes) -> bytes:
    _wr_check_inner(dtype, inner, payload)
    try:
        return _WR_INNER.pack(*inner, 0) + payload
    except struct.error:  # a sequence or time that does not fit its field
        raise StreamRefusalError("size") from None


def _wr_header(direction: int, dtype: int, link_id: bytes, counter: int) -> bytes:
    if dtype not in _WR_SENDS[direction]:
        raise StreamRefusalError("type")
    if len(link_id) != LINK_ID_BYTES or not 1 <= counter < COUNTER_MAX:
        raise StreamRefusalError("counter")
    return _WR_OUTER.pack(MAGIC, WIRE_VERSION, dtype, link_id, counter)


def wire_seal(
    cipher: StreamCipher, direction: int, dtype: int, link_id: bytes, counter: int,
    inner: StreamInner, payload: bytes,
) -> bytes:  # fmt: skip
    """One sealed datagram; refuses any header or size it would refuse to read."""
    header = _wr_header(direction, dtype, link_id, counter)
    return header + cipher.seal(direction, counter, header, _wr_body(dtype, inner, payload))


def wire_plain(
    direction: int, dtype: int, link_id: bytes, counter: int, inner: StreamInner, payload: bytes
) -> bytes:
    """One plain datagram, for a `P` record inside the SSH channel only."""
    return _wr_header(direction, dtype, link_id, counter) + _wr_body(dtype, inner, payload)


def _wr_screen(
    data: bytes, sizes: tuple[int, int], direction: int, link_id: bytes, window: StreamWindow
) -> tuple[int, int]:
    if not sizes[0] <= len(data) <= sizes[1]:
        raise StreamRefusalError("size")
    magic, version, dtype, got_link, counter = _WR_OUTER.unpack_from(data)
    if magic != MAGIC or version != WIRE_VERSION:
        raise StreamRefusalError("magic" if magic != MAGIC else "version")
    if dtype not in _WR_SENDS[direction]:
        raise StreamRefusalError("type")
    if not 1 <= counter < COUNTER_MAX:
        raise StreamRefusalError("counter")
    if got_link != link_id:
        raise StreamRefusalError("link")
    if not window.fresh(counter):
        raise StreamRefusalError("replay")
    return dtype, counter


def _wr_parse(dtype: int, counter: int, body: bytes) -> StreamDatagram:
    fields = _WR_INNER.unpack_from(body)
    inner, payload = StreamInner(*fields[:6]), body[INNER_BYTES:]
    _wr_check_inner(dtype, inner, payload, fields[6])
    return StreamDatagram(dtype, counter, inner, payload)


def wire_open(
    cipher: StreamCipher, direction: int, link_id: bytes, window: StreamWindow, data: bytes,
    commit: bool = True,
) -> StreamDatagram:  # fmt: skip
    """Check, open and parse one sealed datagram travelling `direction`.

    The window is checked before the tag and, with `commit`, moved only after it verified (a
    forgery moves nothing). Without `commit` the caller commits once its own checks pass.
    """
    dtype, counter = _wr_screen(data, (SEALED_MIN, DATAGRAM_MAX), direction, link_id, window)
    body = cipher.unseal(direction, counter, data[:OUTER_BYTES], data[OUTER_BYTES:])
    if commit:
        window.commit(counter)
    return _wr_parse(dtype, counter, body)


def wire_open_plain(
    direction: int, link_id: bytes, window: StreamWindow, data: bytes
) -> StreamDatagram:
    dtype, counter = _wr_screen(data, (PLAIN_MIN, PLAIN_MAX), direction, link_id, window)
    window.commit(counter)
    return _wr_parse(dtype, counter, data[OUTER_BYTES:])


def wire_fragments(unit: bytes) -> list[bytes]:
    """A unit cut into payloads of at most `PAYLOAD_MAX` (an empty unit is one empty payload)."""
    if len(unit) > UNIT_MAX_BYTES:
        raise StreamRefusalError("unit")
    return [unit[i : i + PAYLOAD_MAX] for i in range(0, len(unit), PAYLOAD_MAX)] or [b""]


def wire_hello(laptop_mono_ns: int, laptop_port: int) -> bytes:
    if not 1 <= laptop_port <= 65535 or not -(2**63) <= laptop_mono_ns < 2**63:
        raise StreamRefusalError("payload")
    return _WR_HELLO.pack(laptop_mono_ns, laptop_port)


def wire_unhello(payload: bytes) -> tuple[int, int]:
    """`(laptop_mono_ns, laptop_port)` of a hello's payload."""
    if len(payload) != _WR_HELLO.size or payload[-2:] == b"\0\0":
        raise StreamRefusalError("payload")
    mono_ns, port = _WR_HELLO.unpack(payload)
    return mono_ns, port


def wire_echo(t1_ns: int) -> bytes:
    return _WR_ECHO.pack(t1_ns)


def wire_unecho(payload: bytes) -> int:
    if len(payload) != _WR_ECHO.size or any(payload[8:]):
        raise StreamRefusalError("payload")
    t1_ns: int = _WR_ECHO.unpack(payload)[0]
    return t1_ns


def wire_echo_reply(t1_ns: int, t2_ns: int, t3_ns: int) -> bytes:
    return _WR_ECHO_REPLY.pack(t1_ns, t2_ns, t3_ns)


def wire_record_head(head: bytes | bytearray) -> tuple[int, int]:
    """The kind and length of one SSH record, both checked before its body is read."""
    if len(head) < RECORD_HEAD:
        raise StreamRefusalError("short")
    kind, length = _WR_RECORD.unpack_from(head)
    bounds = _WR_RECORD_BOUNDS.get(kind)
    if bounds is None:
        raise StreamRefusalError("kind")
    if not bounds[0] <= length <= bounds[1]:
        raise StreamRefusalError("length")
    return kind, length


def wire_record(kind: int, body: bytes) -> bytes:
    low, high = _WR_RECORD_BOUNDS[kind]
    if not low <= len(body) <= high:
        raise StreamRefusalError("length")
    return _WR_RECORD.pack(kind, len(body)) + body


def wire_unpack_record(data: bytes) -> tuple[int, bytes]:
    """Exactly one whole record: a short one is `short`, trailing bytes are `length`."""
    kind, length = wire_record_head(data)
    end = RECORD_HEAD + length
    if len(data) != end:
        raise StreamRefusalError("short" if len(data) < end else "length")
    return kind, data[RECORD_HEAD:end]


def system_dirs() -> list[str]:
    """The system package directories of this Python, in the order they are tried."""
    minor = sys.version_info[1]
    lib = f"python3.{minor}/site-packages"
    return ["/usr/lib/python3/dist-packages", f"/usr/lib/{lib}", f"/usr/lib64/{lib}"]


def trusted_dir(path: str) -> bool:
    """A directory owned by root that neither its group nor others may write."""
    try:
        info = os.stat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


_WR_STOPS = (KeyboardInterrupt, SystemExit)  # what the cipher's loader never swallows


def _wr_import_aead() -> tuple[Any, str]:
    import cryptography
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    return ChaCha20Poly1305, os.path.dirname(str(cryptography.__file__))


def aead_self_test(aead_cls: Any) -> bool:
    """RFC 8439 section 2.8.2: seals to the published bytes, opens them, refuses a forgery."""
    key, nonce = _WR_TEST
    try:
        aead = aead_cls(key)
        sealed = bytes(aead.encrypt(nonce, _WR_TEST_PLAIN, _WR_TEST_AAD))
        opened = bytes(aead.decrypt(nonce, sealed, _WR_TEST_AAD))
    except _WR_STOPS:
        raise
    except BaseException:  # a library's panic (pyo3's is a BaseException) is a failed test
        return False
    if sealed != _WR_TEST_SEALED or opened != _WR_TEST_PLAIN:
        return False
    try:
        aead.decrypt(nonce, sealed[:-1] + bytes((sealed[-1] ^ 1,)), _WR_TEST_AAD)
    except Exception:
        return True
    return False


def load_aead(
    dirs: Sequence[str] | None = None, importer: Callable[[], tuple[Any, str]] | None = None
) -> Any | None:
    """ChaCha20-Poly1305 from a trusted system directory, or None (the link is then SSH only)."""
    accepted = [d for d in (system_dirs() if dirs is None else dirs) if trusted_dir(d)]
    sys.path.extend(d for d in accepted if d not in sys.path)
    try:
        aead, package = (importer or _wr_import_aead)()
    except _WR_STOPS:
        raise
    except BaseException:  # absent, broken, refusing or panicking: no cipher, never an exit
        return None
    real = os.path.realpath(package)
    parents = {os.path.realpath(d) for d in accepted}
    if os.path.dirname(real) not in parents or not trusted_dir(real):
        return None
    return aead if aead_self_test(aead) else None
