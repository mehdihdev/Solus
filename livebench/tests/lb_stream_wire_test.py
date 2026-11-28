"""The robot's wire, key schedule and cipher loader (P10-03; spec 1.3, 1.4).

The robot implements the laptop's wire without importing it: every golden vector of
`packages/api/tests/fixtures/robot_link/wire_vectors.json` must pack and open identically with
the robot's code, its stdlib HKDF must equal RFC 5869, and its cipher may come only from a
root-owned system directory that is writable by nobody else, after the RFC 8439 self-test.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from livebench.stream.robot import wire
from solus_api.livebench.robot_link import link_keys

REPO = Path(__file__).resolve().parents[2]
VECTORS = REPO / "packages" / "api" / "tests" / "fixtures" / "robot_link" / "wire_vectors.json"
ROBOT_PARENT = REPO / "livebench" / "src" / "livebench" / "stream"
_V: dict[str, Any] = json.loads(VECTORS.read_text(encoding="utf-8"))
CASES = {c["name"]: c for c in _V["cases"]}
PLAIN = {c["name"]: c for c in _V["plain_cases"]}
REFUSALS = {c["name"]: c for c in _V["refusals"]}
RECORDS = {c["name"]: c for c in _V["records"]}
RECORD_REFUSALS = {c["name"]: c for c in _V["record_refusals"]}
DIRECTIONS = {"r2l": wire.R2L, "l2r": wire.L2R}
KINDS = {"J": wire.KIND_JSON, "D": wire.KIND_DATAGRAM, "P": wire.KIND_PLAIN}
DERIVED = {k: bytes.fromhex(v) for k, v in _V["derivation"].items()}


def _wt_cipher(case: dict[str, Any]) -> wire.StreamCipher:
    r2l, l2r = wire.derive_robot_keys(
        bytes.fromhex(case["session_key"]),
        bytes.fromhex(case["link_id"]),
        bytes.fromhex(case["laptop_salt"]),
    )
    return wire.StreamCipher(ChaCha20Poly1305, r2l, l2r)


def _wt_reason(call: Callable[[], object]) -> str:
    with pytest.raises(wire.StreamRefusalError) as caught:
        call()
    return caught.value.reason


# --- the key schedule ----------------------------------------------------------------------


def test_the_derivation_vector_is_derived_by_the_robot() -> None:
    r2l, l2r = wire.derive_robot_keys(
        DERIVED["session_key"], DERIVED["link_id"], DERIVED["laptop_salt"]
    )
    assert isinstance(r2l, bytearray) and isinstance(l2r, bytearray)
    assert (bytes(r2l), bytes(l2r)) == (DERIVED["k_r2l"], DERIVED["k_l2r"])


def test_the_derivation_zeroes_a_session_key_and_salt_handed_in_as_bytearrays() -> None:
    key, salt = bytearray(DERIVED["session_key"]), bytearray(DERIVED["laptop_salt"])
    wire.derive_robot_keys(key, DERIVED["link_id"], salt)
    assert key == bytearray(32) and salt == bytearray(32)


@pytest.mark.parametrize("sizes", [(31, 8, 32), (32, 7, 32), (32, 8, 33), (0, 0, 0)])
def test_the_derivation_refuses_wrong_sizes(sizes: tuple[int, int, int]) -> None:
    key, link, salt = (bytes(n) for n in sizes)
    assert _wt_reason(lambda: wire.derive_robot_keys(key, link, salt)) == "key"


def test_the_stdlib_hkdf_equals_rfc_5869_case_1() -> None:
    ikm, salt, info = b"\x0b" * 22, bytes(range(13)), bytes(range(0xF0, 0xFA))
    prk = wire.hkdf_extract(salt, ikm)
    assert prk.hex() == "077709362c2e32df0ddc3f0dc47bba6390b6c73bb50f9c3122ec844ad7c2b3e5"
    assert wire.hkdf_expand(prk, info, 42).hex() == (
        "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865"
    )


@pytest.mark.parametrize("length", [1, 32, 33, 64, 255])
def test_the_stdlib_hkdf_equals_the_laptop_library_at_other_lengths(length: int) -> None:
    ikm, salt, info = bytes(range(40)), b"solus-link/1" + bytes(40), b"info"
    expected = HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)
    assert wire.hkdf_expand(wire.hkdf_extract(salt, ikm), info, length) == expected


def test_the_robot_and_the_laptop_derive_the_same_keys_from_fresh_randoms() -> None:
    key, link, salt = os.urandom(32), os.urandom(8), os.urandom(32)
    r2l, l2r = wire.derive_robot_keys(key, link, salt)
    laptop = link_keys.derive_link_keys(key, link, salt)
    robot = wire.StreamCipher(ChaCha20Poly1305, r2l, l2r)
    for direction in (wire.R2L, wire.L2R):
        sealed = robot.seal(direction, 7, b"header", b"plain")
        assert laptop.seal(link_keys.LinkDirection(direction), 7, b"header", b"plain") == sealed


# --- the golden vectors --------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_vector_seals_to_its_hex_and_opens_to_its_fields(name: str) -> None:
    case = CASES[name]
    direction, link = DIRECTIONS[case["direction"]], bytes.fromhex(case["link_id"])
    inner, payload = wire.StreamInner(**case["inner"]), bytes.fromhex(case["payload"])
    cipher = _wt_cipher(case)
    packed = wire.wire_seal(cipher, direction, case["type"], link, case["counter"], inner, payload)
    assert packed.hex() == case["datagram_hex"]
    opened = wire.wire_open(cipher, direction, link, wire.StreamWindow(), packed)
    assert opened == wire.StreamDatagram(case["type"], case["counter"], inner, payload)


@pytest.mark.parametrize("name", sorted(PLAIN))
def test_every_plain_vector_packs_and_opens(name: str) -> None:
    case = PLAIN[name]
    direction, link = DIRECTIONS[case["direction"]], bytes.fromhex(case["link_id"])
    inner, payload = wire.StreamInner(**case["inner"]), bytes.fromhex(case["payload"])
    packed = wire.wire_plain(direction, case["type"], link, case["counter"], inner, payload)
    assert packed.hex() == case["plain_hex"]
    opened = wire.wire_open_plain(direction, link, wire.StreamWindow(), packed)
    assert opened == wire.StreamDatagram(case["type"], case["counter"], inner, payload)


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_every_refusal_vector_is_refused_with_its_reason(name: str) -> None:
    case = REFUSALS[name]
    direction, link = DIRECTIONS[case["direction"]], DERIVED["link_id"]
    cipher, window = _wt_cipher(_V["derivation"]), wire.StreamWindow()
    for before in case.get("opened_before", []):
        wire.wire_open(
            cipher, direction, link, window, bytes.fromhex(CASES[before]["datagram_hex"])
        )
    data = bytes.fromhex(case["datagram_hex"])
    assert (
        _wt_reason(lambda: wire.wire_open(cipher, direction, link, window, data))
        == (case["reason"])
    )


@pytest.mark.parametrize("name", sorted(RECORDS))
def test_every_record_vector_round_trips(name: str) -> None:
    case = RECORDS[name]
    kind, body = KINDS[case["kind"]], bytes.fromhex(case["body_hex"])
    assert wire.wire_record(kind, body).hex() == case["record_hex"]
    assert wire.wire_unpack_record(bytes.fromhex(case["record_hex"])) == (kind, body)


@pytest.mark.parametrize("name", sorted(RECORD_REFUSALS))
def test_every_record_refusal_vector_is_refused(name: str) -> None:
    data = bytes.fromhex(RECORD_REFUSALS[name]["record_hex"])
    assert _wt_reason(lambda: wire.wire_unpack_record(data)) == RECORD_REFUSALS[name]["reason"]


def test_a_record_header_is_judged_before_its_body_exists() -> None:
    assert wire.wire_record_head(b"\x4a\x00\x10\x00\x00") == (wire.KIND_JSON, 1 << 20)
    assert _wt_reason(lambda: wire.wire_record_head(b"\x4a\x00\x10\x00\x01")) == "length"
    assert _wt_reason(lambda: wire.wire_record(wire.KIND_PLAIN, bytes(1185))) == "length"


# --- the window and the cipher -------------------------------------------------------------


def _wt_numbers() -> tuple[wire.StreamCipher, bytes]:
    return _wt_cipher(_V["derivation"]), bytes.fromhex(CASES["data_numbers"]["datagram_hex"])


def test_open_without_commit_moves_nothing_and_a_commit_then_refuses_the_replay() -> None:
    cipher, data = _wt_numbers()
    window, link = wire.StreamWindow(), DERIVED["link_id"]
    wire.wire_open(cipher, wire.R2L, link, window, data, commit=False)
    wire.wire_open(cipher, wire.R2L, link, window, data, commit=False)
    window.commit(1)
    assert _wt_reason(lambda: wire.wire_open(cipher, wire.R2L, link, window, data)) == "replay"


def test_a_forgery_moves_nothing() -> None:
    cipher, data = _wt_numbers()
    window, link = wire.StreamWindow(), DERIVED["link_id"]
    forged = data[:-1] + bytes([data[-1] ^ 1])
    assert _wt_reason(lambda: wire.wire_open(cipher, wire.R2L, link, window, forged)) == "tag"
    assert wire.wire_open(cipher, wire.R2L, link, window, data).counter == 1


def test_the_window_keeps_2048_counters_and_refuses_older_ones() -> None:
    window = wire.StreamWindow()
    window.commit(3000)
    assert window.fresh(3000 - 2047) and not window.fresh(3000 - 2048)
    window.commit(2999)
    assert not window.fresh(2999) and not window.fresh(0)
    assert _wt_reason(lambda: window.commit(2999)) == "replay"


def test_the_cipher_never_shows_its_keys_and_forgets_them() -> None:
    r2l, l2r = bytearray(DERIVED["k_r2l"]), bytearray(DERIVED["k_l2r"])
    cipher = wire.StreamCipher(ChaCha20Poly1305, r2l, l2r)
    shown = repr(cipher) + str(cipher)
    assert DERIVED["k_r2l"].hex() not in shown and DERIVED["k_l2r"].hex() not in shown
    cipher.forget()
    assert r2l == bytearray(32) and l2r == bytearray(32)
    assert _wt_reason(lambda: cipher.seal(wire.R2L, 1, b"h", b"p")) == "forgotten"


def test_a_tag_failure_names_only_its_word() -> None:
    cipher, data = _wt_numbers()
    with pytest.raises(wire.StreamRefusalError) as caught:
        cipher.unseal(wire.R2L, 2, data[:20], data[20:])
    assert str(caught.value) == "tag" and caught.value.__cause__ is None


@pytest.mark.parametrize(
    ("size", "count"), [(0, 1), (1144, 1), (1145, 2), (1024 * 1024, 917)]
)  # fmt: skip
def test_a_unit_is_cut_into_payloads(size: int, count: int) -> None:
    unit = bytes(range(256)) * (size // 256) + bytes(size % 256)
    parts = wire.wire_fragments(unit)
    assert len(parts) == count and b"".join(parts) == unit
    assert all(len(p) <= wire.PAYLOAD_MAX for p in parts)


def test_a_unit_past_its_bound_is_refused() -> None:
    assert _wt_reason(lambda: wire.wire_fragments(bytes(1024 * 1024 + 1))) == "unit"


def test_the_control_payloads() -> None:
    assert wire.wire_unhello(wire.wire_hello(-5, 40000)) == (-5, 40000)
    assert _wt_reason(lambda: wire.wire_hello(1, 0)) == "payload"
    assert _wt_reason(lambda: wire.wire_unhello(bytes(10))) == "payload"
    assert wire.wire_unecho(wire.wire_echo(123)) == 123
    assert _wt_reason(lambda: wire.wire_unecho(wire.wire_echo(1)[:-1] + b"\x01")) == "payload"
    assert len(wire.wire_echo_reply(1, 2, 3)) == len(wire.wire_echo(1)) == 24


# --- the cipher loader ---------------------------------------------------------------------


@pytest.fixture
def wt_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A candidate directory with a `cryptography` package directory in it; sys.path restored."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    pkg = tmp_path / "cryptography"
    pkg.mkdir()
    return tmp_path, pkg


def _wt_fake_root(monkeypatch: pytest.MonkeyPatch, roots: set[Path], extra_mode: int = 0) -> None:
    """`os.stat` says root owns these directories (mode 0755 plus `extra_mode`)."""
    real = os.stat
    owned = {os.path.realpath(p) for p in roots}

    def fake(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        result = real(path, *args, **kwargs)
        if not isinstance(path, int) and os.path.realpath(path) in owned:
            fields = list(result[:10])
            fields[0], fields[4] = stat.S_IFDIR | 0o755 | extra_mode, 0
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(os, "stat", fake)


def _wt_importer(pkg: Path, aead: Any = ChaCha20Poly1305) -> Callable[[], tuple[Any, str]]:
    return lambda: (aead, str(pkg))


def test_the_candidates_are_the_system_package_directories_of_this_python() -> None:
    minor = sys.version_info[1]
    assert wire.system_dirs() == [
        "/usr/lib/python3/dist-packages",
        f"/usr/lib/python3.{minor}/site-packages",
        f"/usr/lib64/python3.{minor}/site-packages",
    ]


def test_a_directory_owned_by_the_test_user_is_refused(wt_scratch: tuple[Path, Path]) -> None:
    root, pkg = wt_scratch
    assert wire.load_aead([str(root)], _wt_importer(pkg)) is None
    assert str(root) not in sys.path


def test_a_root_owned_directory_is_accepted(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root, pkg})
    assert wire.load_aead([str(root)], _wt_importer(pkg)) is ChaCha20Poly1305
    assert str(root) in sys.path


@pytest.mark.parametrize("mode", [0o020, 0o002, 0o022])
def test_a_root_owned_directory_others_may_write_is_refused(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root, pkg}, mode)
    assert wire.load_aead([str(root)], _wt_importer(pkg)) is None
    assert str(root) not in sys.path


def test_a_package_directory_that_fails_the_check_is_refused(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root})
    assert wire.load_aead([str(root)], _wt_importer(pkg)) is None


def test_a_package_from_outside_the_accepted_directories_is_refused(
    wt_scratch: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    root, _pkg = wt_scratch
    other = tmp_path_factory.mktemp("user_site") / "cryptography"
    other.mkdir()
    _wt_fake_root(monkeypatch, {root, other})
    assert wire.load_aead([str(root)], _wt_importer(other)) is None


def test_a_missing_directory_is_skipped(wt_scratch: tuple[Path, Path]) -> None:
    root, pkg = wt_scratch
    assert wire.load_aead([str(root / "absent")], _wt_importer(pkg)) is None
    assert str(root / "absent") not in sys.path


@pytest.mark.parametrize("error", [ImportError, OSError, RuntimeError])
def test_an_import_that_fails_is_no_cipher(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root, pkg})

    def failing() -> tuple[Any, str]:
        raise error("no")

    assert wire.load_aead([str(root)], failing) is None


class _WtPanicError(BaseException):
    """What a cipher library's Rust bindings raise when built for another Python (pyo3)."""


def test_an_import_that_panics_is_no_cipher_and_an_interrupt_still_propagates(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root, pkg})

    def raising(error: BaseException) -> Callable[[], tuple[Any, str]]:
        def importer() -> tuple[Any, str]:
            raise error

        return importer

    assert wire.load_aead([str(root)], raising(_WtPanicError("Python API call failed"))) is None
    for stop in (KeyboardInterrupt(), SystemExit(1)):
        with pytest.raises(type(stop)):
            wire.load_aead([str(root)], raising(stop))


class _WtPanicCipher:
    def __init__(self, key: bytes) -> None:
        raise _WtPanicError("panicked")


def test_a_cipher_that_panics_in_its_self_test_is_no_cipher() -> None:
    assert wire.aead_self_test(_WtPanicCipher) is False


class _WtWrongCipher:
    def __init__(self, key: bytes) -> None:
        self.key = key

    def encrypt(self, nonce: bytes, data: bytes, aad: bytes) -> bytes:
        return bytes(len(data) + 16)

    def decrypt(self, nonce: bytes, data: bytes, aad: bytes) -> bytes:
        return bytes(len(data) - 16)


class _WtBrokenCipher:
    def __init__(self, key: bytes) -> None:
        raise ValueError("no")


@pytest.mark.parametrize("aead", [_WtWrongCipher, _WtBrokenCipher])
def test_a_cipher_that_fails_its_self_test_is_no_cipher(
    wt_scratch: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, aead: Any
) -> None:
    root, pkg = wt_scratch
    _wt_fake_root(monkeypatch, {root, pkg})
    assert not wire.aead_self_test(aead)
    assert wire.load_aead([str(root)], _wt_importer(pkg, aead)) is None


def test_the_real_cipher_passes_the_rfc_8439_self_test() -> None:
    assert wire.aead_self_test(ChaCha20Poly1305)


_WT_SYSTEM_CODE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from robot import wire
aead = wire.load_aead()
if aead is None:
    print("none")
    sys.exit(0)
cases = json.load(open(sys.argv[2]))["cases"]
for c in cases:
    r2l, l2r = wire.derive_robot_keys(
        bytes.fromhex(c["session_key"]), bytes.fromhex(c["link_id"]),
        bytes.fromhex(c["laptop_salt"]))
    cipher = wire.StreamCipher(aead, r2l, l2r)
    d = {"r2l": wire.R2L, "l2r": wire.L2R}[c["direction"]]
    out = wire.wire_seal(cipher, d, c["type"], bytes.fromhex(c["link_id"]), c["counter"],
                         wire.StreamInner(**c["inner"]), bytes.fromhex(c["payload"]))
    assert out.hex() == c["datagram_hex"], c["name"]
print("ok", len(cases), sys.version_info[0], sys.version_info[1])
"""


def test_the_system_python_loads_its_own_cipher_and_seals_every_vector() -> None:
    """The robot's runtime: `/usr/bin/python3 -I -S`, no venv, the loader unpatched."""
    python = shutil.which("python3", path="/usr/bin")
    if python is None:
        pytest.skip("no /usr/bin/python3 on this machine")
    package = Path("/usr/lib/python3/dist-packages/cryptography")
    trusted = package.is_dir() and package.stat().st_uid == 0
    done = subprocess.run(
        [python, "-I", "-S", "-c", _WT_SYSTEM_CODE, str(ROBOT_PARENT), str(VECTORS)],
        capture_output=True, timeout=60, check=False, env={"PATH": "/usr/bin:/bin"},
    )  # fmt: skip
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-2000:]
    words = done.stdout.decode().split()
    assert words[:2] == (["ok", str(len(CASES))] if trusted else ["none"])
