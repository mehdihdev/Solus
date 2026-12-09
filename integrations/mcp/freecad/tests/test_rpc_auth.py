"""Phase 4 security H-1: the add-on RPC token never crosses the socket.

The listener proves it holds the token before the client sends anything, and the proof binds the
port it is bound to, so a squatter cannot prove and a relay to another port proves the wrong port.
"""

import pytest

from ..solus.ops import rpc_auth

TOKEN = "t0k3n-" + "x" * 40


def test_nonces_are_fresh_and_well_formed() -> None:
    first, second = rpc_auth.new_nonce(), rpc_auth.new_nonce()

    assert first != second
    assert rpc_auth.is_nonce(first) and rpc_auth.is_nonce(second)


@pytest.mark.parametrize("value", [None, "", "abc", "G" * 32, "a" * 31, "a" * 33, 12, "A" * 32])
def test_anything_else_is_not_a_nonce(value: object) -> None:
    assert not rpc_auth.is_nonce(value)


def test_a_proof_needs_the_token_and_binds_the_port_and_both_nonces() -> None:
    proof = rpc_auth.server_proof(TOKEN, 9886, "a" * 32, "b" * 32)

    assert rpc_auth.matches(proof, rpc_auth.server_proof(TOKEN, 9886, "a" * 32, "b" * 32))
    assert not rpc_auth.matches(proof, rpc_auth.server_proof("other" * 9, 9886, "a" * 32, "b" * 32))
    assert not rpc_auth.matches(proof, rpc_auth.server_proof(TOKEN, 9887, "a" * 32, "b" * 32))
    assert not rpc_auth.matches(proof, rpc_auth.server_proof(TOKEN, 9886, "c" * 32, "b" * 32))
    assert not rpc_auth.matches(proof, rpc_auth.server_proof(TOKEN, 9886, "a" * 32, "c" * 32))


def test_request_and_reply_macs_bind_the_body_and_cannot_stand_in_for_each_other() -> None:
    request = rpc_auth.request_mac(TOKEN, 9886, "b" * 32, b"<call/>")

    assert not rpc_auth.matches(request, rpc_auth.request_mac(TOKEN, 9886, "b" * 32, b"<other/>"))
    assert not rpc_auth.matches(request, rpc_auth.reply_mac(TOKEN, 9886, "b" * 32, b"<call/>"))
    assert not rpc_auth.matches(request, rpc_auth.server_proof(TOKEN, 9886, "b" * 32, "b" * 32))


def test_the_token_never_appears_in_any_value_sent() -> None:
    values = (
        rpc_auth.server_proof(TOKEN, 1, "a" * 32, "b" * 32),
        rpc_auth.request_mac(TOKEN, 1, "b" * 32, TOKEN.encode()),
        rpc_auth.reply_mac(TOKEN, 1, "b" * 32, b""),
    )

    assert all(TOKEN not in value for value in values)


def test_a_missing_value_never_matches() -> None:
    assert not rpc_auth.matches(None, "x")
    assert not rpc_auth.matches("", "x")
