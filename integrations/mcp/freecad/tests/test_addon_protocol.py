"""SOLUSDEV-331 T3 - add-on wire envelope, error type and deadlines (API doc sections 4 and 8)."""

import json

import pytest

from ..solus.addon.SolusFreeCAD import protocol


def test_error_envelope_uses_the_fixed_message_and_details() -> None:
    error = protocol.op_failed("recompute_failed", op_id="pad_base", op="pad")

    payload = json.loads(protocol.error_envelope(error))

    assert payload["ok"] is False
    assert payload["error"]["code"] == "op_failed"
    assert payload["error"]["message"] == protocol.MESSAGES["op_failed"]
    assert payload["error"]["details"] == {
        "reason": "recompute_failed",
        "committed": False,
        "op_id": "pad_base",
        "op": "pad",
    }


def test_oversized_details_are_dropped() -> None:
    error = protocol.AddonError("op_failed", {"blob": "x" * 5000})

    assert error.to_error()["details"] == {}


def test_unserialisable_details_are_dropped() -> None:
    error = protocol.AddonError("op_failed", {"bad": float("nan")})

    assert error.to_error()["details"] == {}


def test_ok_envelope_round_trips_and_refuses_nan() -> None:
    assert json.loads(protocol.ok_envelope({"a": 1})) == {"ok": True, "result": {"a": 1}}
    with pytest.raises(ValueError):
        protocol.ok_envelope({"a": float("inf")})


def test_deadline_expires_as_rpc_timeout() -> None:
    deadline = protocol.Deadline.after(-1.0)

    assert deadline.expired()
    with pytest.raises(protocol.AddonError) as raised:
        deadline.check(op_id="x", op="pad")
    assert raised.value.details["reason"] == "rpc_timeout"


def test_future_deadline_does_not_raise() -> None:
    deadline = protocol.Deadline.after(60.0)

    deadline.check()
    assert deadline.remaining() > 0
