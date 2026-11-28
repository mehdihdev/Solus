"""The robot link's key schedule, cipher, nonces and replay window (P10-02, spec 1.4).

Decision 41 (10.4): authenticated encryption under a key derived from the session key the
streamer issues over SSH; a per-packet nonce from the sequence number; replays refused; a new
key for every session. These tests hold `link_keys` to that, and to the golden vectors the
robot's own implementation is tested against.
"""

from __future__ import annotations

import gc
import json
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from solus_api.livebench.robot_link.link_keys import (
    LinkDirection,
    LinkKeys,
    ReplayWindow,
    SendCounter,
    derive_link_keys,
    hkdf_sha256,
    link_nonce,
)
from solus_api.livebench.robot_link.link_types import (
    COUNTER_MAX,
    REPLAY_WINDOW,
    LinkRefusalError,
)

VECTORS = Path(__file__).parent / "fixtures" / "robot_link" / "wire_vectors.json"
R2L = LinkDirection.R2L
L2R = LinkDirection.L2R
HEADER = bytes(range(20))
PLAIN = b"joint_states 0.25 rad"


def _tlk_vectors() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(VECTORS.read_text(encoding="utf-8"))
    return data


def _tlk_derivation() -> dict[str, bytes]:
    return {k: bytes.fromhex(v) for k, v in _tlk_vectors()["derivation"].items()}


def _tlk_keys() -> LinkKeys:
    d = _tlk_derivation()
    return derive_link_keys(d["session_key"], d["link_id"], d["laptop_salt"])


def _tlk_flip(data: bytes, index: int, bit: int = 0) -> bytes:
    out = bytearray(data)
    out[index] ^= 1 << bit
    return bytes(out)


# --- HKDF ---------------------------------------------------------------------------------


def test_rfc5869_case_1_through_this_module() -> None:
    okm = hkdf_sha256(
        bytes.fromhex("0b" * 22),
        salt=bytes.fromhex("000102030405060708090a0b0c"),
        info=bytes.fromhex("f0f1f2f3f4f5f6f7f8f9"),
        length=42,
    )
    assert okm.hex() == (
        "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865"
    )


def test_the_derivation_equals_the_golden_vectors() -> None:
    d = _tlk_derivation()
    keys = _tlk_keys()
    for direction, key in ((R2L, d["k_r2l"]), (L2R, d["k_l2r"])):
        nonce = link_nonce(direction, 7)
        expected = ChaCha20Poly1305(key).encrypt(nonce, PLAIN, HEADER)
        assert keys.seal(direction, 7, HEADER, PLAIN) == expected


def test_the_derivation_is_hkdf_over_the_session_key_salted_by_link_id_and_laptop_salt() -> None:
    d = _tlk_derivation()
    salt = b"solus-link/1" + d["link_id"] + d["laptop_salt"]
    assert (
        hkdf_sha256(d["session_key"], salt=salt, info=b"solus-link/1 r2l", length=32)
        == (d["k_r2l"])
    )
    assert (
        hkdf_sha256(d["session_key"], salt=salt, info=b"solus-link/1 l2r", length=32)
        == (d["k_l2r"])
    )


@pytest.mark.parametrize("changed", ["link_id", "laptop_salt", "session_key"])
def test_a_different_salt_link_id_or_session_key_gives_different_keys(changed: str) -> None:
    d = _tlk_derivation()
    base = _tlk_keys()
    args = {k: d[k] for k in ("session_key", "link_id", "laptop_salt")}
    args[changed] = _tlk_flip(args[changed], 0)
    other = derive_link_keys(args["session_key"], args["link_id"], args["laptop_salt"])
    for direction in (R2L, L2R):
        assert other.seal(direction, 1, HEADER, PLAIN) != base.seal(direction, 1, HEADER, PLAIN)


def test_the_two_directions_have_different_keys() -> None:
    d = _tlk_derivation()
    assert d["k_r2l"] != d["k_l2r"]
    keys = _tlk_keys()
    sealed = keys.seal(R2L, 9, HEADER, PLAIN)
    nonce = link_nonce(R2L, 9)
    with pytest.raises(Exception):  # noqa: B017 - any refusal of the library: the key differs
        ChaCha20Poly1305(d["k_l2r"]).decrypt(nonce, sealed, HEADER)


@pytest.mark.parametrize(
    ("session_key", "link_id", "salt"),
    [(31, 8, 32), (33, 8, 32), (32, 7, 32), (32, 9, 32), (32, 8, 31), (32, 8, 0)],
)
def test_derive_refuses_wrong_lengths(session_key: int, link_id: int, salt: int) -> None:
    with pytest.raises(LinkRefusalError) as caught:
        derive_link_keys(bytes(session_key), bytes(link_id), bytes(salt))
    assert caught.value.reason == "key"


def test_the_session_key_and_the_salt_are_not_held_after_derive() -> None:
    d = _tlk_derivation()
    session_key = bytearray(d["session_key"])
    salt = bytearray(d["laptop_salt"])
    keys = derive_link_keys(session_key, d["link_id"], salt)
    # a bytearray handed in is wiped; nothing reachable from the keys holds either secret
    assert session_key == bytearray(32)
    assert salt == bytearray(32)
    seen: list[object] = []
    frontier: list[object] = [keys]
    for _ in range(3):
        frontier = [r for obj in frontier for r in gc.get_referents(obj)]
        seen.extend(frontier)
    blobs = [bytes(o) for o in seen if isinstance(o, bytes | bytearray)]
    assert all(d["session_key"] not in b and d["laptop_salt"] not in b for b in blobs)
    assert sorted(bytes(b) for b in blobs if len(b) == 32) == sorted([d["k_r2l"], d["k_l2r"]])


# --- the cipher ---------------------------------------------------------------------------


@pytest.mark.parametrize("direction", [R2L, L2R])
def test_seal_then_unseal_round_trips(direction: LinkDirection) -> None:
    keys = _tlk_keys()
    sealed = keys.seal(direction, 42, HEADER, PLAIN)
    assert len(sealed) == len(PLAIN) + 16
    assert PLAIN not in sealed
    assert keys.unseal(direction, 42, HEADER, sealed) == PLAIN


def _tlk_refused(
    keys: LinkKeys, direction: LinkDirection, counter: int, header: bytes, sealed: bytes
) -> str:
    with pytest.raises(LinkRefusalError) as caught:
        keys.unseal(direction, counter, header, sealed)
    return caught.value.reason


def test_a_flipped_bit_anywhere_is_refused() -> None:
    keys = _tlk_keys()
    sealed = keys.seal(R2L, 5, HEADER, PLAIN)
    for index in range(len(HEADER)):
        assert _tlk_refused(keys, R2L, 5, _tlk_flip(HEADER, index, index % 8), sealed) == "tag"
    for index in range(len(sealed)):  # the ciphertext and the 16-byte tag
        assert _tlk_refused(keys, R2L, 5, HEADER, _tlk_flip(sealed, index, 7)) == "tag"


def test_the_other_direction_another_counter_or_another_link_is_refused() -> None:
    keys = _tlk_keys()
    sealed = keys.seal(R2L, 5, HEADER, PLAIN)
    assert _tlk_refused(keys, L2R, 5, HEADER, sealed) == "tag"
    assert _tlk_refused(keys, R2L, 6, HEADER, sealed) == "tag"
    d = _tlk_derivation()
    old = derive_link_keys(d["session_key"], _tlk_flip(d["link_id"], 7), d["laptop_salt"])
    assert _tlk_refused(old, R2L, 5, HEADER, sealed) == "tag"


def test_the_other_directions_nonce_byte_is_refused() -> None:
    d = _tlk_derivation()
    keys = _tlk_keys()
    wrong_nonce = link_nonce(L2R, 5)  # the r2l key under the l2r nonce
    sealed = ChaCha20Poly1305(d["k_r2l"]).encrypt(wrong_nonce, PLAIN, HEADER)
    assert _tlk_refused(keys, R2L, 5, HEADER, sealed) == "tag"


def test_a_sealed_value_shorter_than_the_tag_is_refused() -> None:
    keys = _tlk_keys()
    for size in range(16):
        assert _tlk_refused(keys, R2L, 5, HEADER, bytes(size)) == "tag"


# --- nonces -------------------------------------------------------------------------------

_TLK_COUNTERS = sorted(
    {1, 2, 255, 256, COUNTER_MAX - 1}
    | {2**k for k in range(48)}
    | {2**k - 1 for k in range(1, 49)}
    | {2**k + 1 for k in range(1, 48)}
)


def test_the_nonce_is_direction_three_zero_bytes_and_the_counter() -> None:
    assert link_nonce(R2L, 1) == bytes.fromhex("01000000" + "0000000000000001")
    assert link_nonce(L2R, 0x0102030405) == bytes.fromhex("02000000" + "0000000102030405")
    assert link_nonce(R2L, COUNTER_MAX - 1) == bytes.fromhex("01000000" + "0000ffffffffffff")


def test_no_nonce_repeats_over_both_directions_and_the_counters_whole_range() -> None:
    """The nonce is injective: it decodes back to its (direction, counter) at every bit."""
    nonces = {link_nonce(d, c): (d, c) for d in (R2L, L2R) for c in _TLK_COUNTERS}
    assert len(nonces) == 2 * len(_TLK_COUNTERS)
    for nonce, (direction, counter) in nonces.items():
        assert len(nonce) == 12
        assert struct.unpack(">B3xQ", nonce) == (direction, counter)
        assert nonce[1:4] == b"\x00\x00\x00"


@pytest.mark.parametrize("counter", [0, -1, COUNTER_MAX, COUNTER_MAX + 1, 2**64])
def test_a_counter_outside_the_range_has_no_nonce(counter: int) -> None:
    with pytest.raises(LinkRefusalError) as caught:
        link_nonce(R2L, counter)
    assert caught.value.reason == "counter"
    keys = _tlk_keys()
    with pytest.raises(LinkRefusalError):
        keys.seal(R2L, counter, HEADER, PLAIN)


def test_the_send_counter_counts_from_one_and_never_repeats() -> None:
    counter = SendCounter()
    taken = [counter.take() for _ in range(1000)]
    assert taken == list(range(1, 1001))


def test_the_sender_refuses_at_counter_max() -> None:
    counter = SendCounter(first=COUNTER_MAX - 2)
    assert [counter.take(), counter.take()] == [COUNTER_MAX - 2, COUNTER_MAX - 1]
    for _ in range(2):
        with pytest.raises(LinkRefusalError) as caught:
            counter.take()
        assert caught.value.reason == "exhausted"


@pytest.mark.parametrize("first", [0, -5, COUNTER_MAX + 1])
def test_a_send_counter_cannot_start_outside_the_range(first: int) -> None:
    with pytest.raises(LinkRefusalError):
        SendCounter(first=first)


# --- the replay window --------------------------------------------------------------------


def test_the_same_counter_twice_is_refused() -> None:
    window = ReplayWindow()
    assert window.fresh(10)
    window.commit(10)
    assert not window.fresh(10)
    with pytest.raises(LinkRefusalError) as caught:
        window.commit(10)
    assert caught.value.reason == "replay"


def test_older_unseen_counters_inside_the_window_are_fresh_once() -> None:
    window = ReplayWindow()
    window.commit(5000)
    oldest_kept = 5000 - REPLAY_WINDOW + 1
    for counter in (oldest_kept, 4999, 4000):
        assert window.fresh(counter)
        window.commit(counter)
        assert not window.fresh(counter)


def test_a_counter_replay_window_below_the_highest_is_refused() -> None:
    window = ReplayWindow()
    window.commit(5000)
    assert not window.fresh(5000 - REPLAY_WINDOW)
    assert not window.fresh(1)


def test_a_counter_after_the_window_moved_is_refused() -> None:
    window = ReplayWindow()
    window.commit(100)
    assert window.fresh(99)
    window.commit(100 + REPLAY_WINDOW)  # 99 has fallen out of the window
    assert not window.fresh(99)
    assert not window.fresh(100)
    window.commit(100 + 5 * REPLAY_WINDOW)  # a jump past the whole window clears it
    assert not window.fresh(100 + REPLAY_WINDOW)
    assert window.fresh(100 + 5 * REPLAY_WINDOW - 1)


def test_a_counter_whose_open_failed_does_not_move_the_window() -> None:
    """Checked before the tag, committed only after it verifies: a forgery moves nothing."""
    keys = _tlk_keys()
    window = ReplayWindow()
    window.commit(1)
    forged_counter = 1 + 10 * REPLAY_WINDOW
    forged = keys.seal(R2L, forged_counter, HEADER, PLAIN)
    assert window.fresh(forged_counter)
    with pytest.raises(LinkRefusalError):
        keys.unseal(R2L, forged_counter, HEADER, _tlk_flip(forged, 0))
    # the forgery was never committed: the real traffic just above 1 is still fresh
    assert window.fresh(2)
    assert window.fresh(forged_counter)


@pytest.mark.parametrize("counter", [0, -1, COUNTER_MAX])
def test_the_window_refuses_counters_outside_the_range(counter: int) -> None:
    window = ReplayWindow()
    assert not window.fresh(counter)
    with pytest.raises(LinkRefusalError):
        window.commit(counter)


def test_the_window_accepts_the_largest_counter() -> None:
    window = ReplayWindow()
    window.commit(COUNTER_MAX - 1)
    assert not window.fresh(COUNTER_MAX - 1)
    assert window.fresh(COUNTER_MAX - 2)


# --- forgetting, repr ---------------------------------------------------------------------


def test_forget_zeroes_the_keys_bytearrays_and_refuses_after() -> None:
    d = _tlk_derivation()
    r2l, l2r = bytearray(d["k_r2l"]), bytearray(d["k_l2r"])
    keys = LinkKeys(r2l, l2r)
    sealed = keys.seal(R2L, 3, HEADER, PLAIN)
    keys.forget()
    assert r2l == bytearray(32)
    assert l2r == bytearray(32)
    calls: list[Callable[[], bytes]] = [
        lambda: keys.seal(R2L, 4, HEADER, PLAIN),
        lambda: keys.unseal(R2L, 3, HEADER, sealed),
    ]
    for call in calls:
        with pytest.raises(LinkRefusalError) as caught:
            call()
        assert caught.value.reason == "forgotten"
    keys.forget()  # twice is harmless


@pytest.mark.parametrize(("r2l", "l2r"), [(31, 32), (32, 33), (0, 32)])
def test_link_keys_refuse_wrong_key_lengths(r2l: int, l2r: int) -> None:
    with pytest.raises(LinkRefusalError) as caught:
        LinkKeys(bytearray(r2l), bytearray(l2r))
    assert caught.value.reason == "key"


def test_repr_and_refusals_show_no_key_byte() -> None:
    d = _tlk_derivation()
    keys = _tlk_keys()
    texts = [repr(keys), str(keys), repr(SendCounter()), repr(ReplayWindow())]
    sealed = keys.seal(R2L, 3, HEADER, PLAIN)
    try:
        keys.unseal(R2L, 3, HEADER, _tlk_flip(sealed, 0))
    except LinkRefusalError as refusal:
        texts += [str(refusal), repr(refusal), repr(refusal.args)]
    for secret in (d["k_r2l"], d["k_l2r"], d["session_key"], d["laptop_salt"]):
        for text in texts:
            assert secret.hex() not in text
            assert secret.hex()[:16] not in text
    assert texts[-3] == "tag"


def test_link_keys_cannot_be_pickled_or_copied() -> None:
    import copy
    import pickle

    keys = _tlk_keys()
    with pytest.raises(TypeError):
        pickle.dumps(keys)
    with pytest.raises(TypeError):
        copy.copy(keys)
