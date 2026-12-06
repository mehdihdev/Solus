"""The loopback XML-RPC client: bearer auth, timeouts, size bounds, error mapping, no leaks."""

from __future__ import annotations

import json
import xmlrpc.client
from typing import Any

import pytest

from .freecad_paths import overlay_module  # isort: skip
from .test_server_support import TOKEN, FakeAddon, fake_addon, hello_result  # isort: skip


def _client(addon: FakeAddon | None, **kwargs: Any) -> Any:
    module = overlay_module("server.client")
    endpoint = None if addon is None else module.AddonEndpoint(port=addon.port, token=TOKEN)
    return module.AddonClient(endpoint, **kwargs)


def _failure(client: Any, method: str = "solus.status") -> Any:
    errors = overlay_module("server.errors")
    with pytest.raises(errors.FreeCADToolError) as caught:
        client.call(method, {})
    return caught.value


def test_a_call_never_carries_the_token_and_stays_on_loopback() -> None:
    """Phase 4 security H-1: the token never crosses the socket, in any header or body."""
    with fake_addon() as addon:
        addon.handlers["solus.status"] = lambda _p: {"active_document": None}

        result = _client(addon).call("solus.status", {})

        assert result == {"active_document": None}
        for header, body in zip(addon.headers, addon.bodies, strict=True):
            assert "authorization" not in header
            assert all(TOKEN not in value for value in header.values())
            assert TOKEN.encode() not in body
            assert header["host"].startswith("127.0.0.1:")
            assert "origin" not in header
        assert addon.headers[-1]["content-type"].startswith("text/xml")


def test_a_squatter_without_the_token_never_receives_a_request() -> None:
    """Another user binds the add-on port first: the client stops after the challenge."""
    with fake_addon() as addon:
        addon.token = "squatter" * 6

        error = _failure(_client(addon))

        assert error.details == {"reason": "unauthorized"}
        assert addon.paths == ["/RPC2/challenge"]
        assert addon.calls == []


def test_a_relay_to_the_real_add_on_on_another_port_is_refused() -> None:
    """The proof binds the port the add-on is bound to, so relaying it from elsewhere fails."""
    with fake_addon() as addon:
        addon.proof_port = addon.port + 1

        error = _failure(_client(addon))

        assert error.details == {"reason": "unauthorized"}
        assert addon.paths == ["/RPC2/challenge"]


def test_an_unsigned_reply_is_discarded() -> None:
    with fake_addon() as addon:
        addon.sign_replies = False

        error = _failure(_client(addon))

        assert error.details == {"reason": "unauthorized"}


def test_every_call_proves_the_listener_again() -> None:
    """A restart between calls (FreeCAD quit, a squatter took the port) is caught per call."""
    with fake_addon() as addon:
        addon.handlers["solus.status"] = lambda _p: {}
        client = _client(addon)
        client.call("solus.status", {})
        addon.token = "squatter" * 6

        error = _failure(client)

        assert error.details == {"reason": "unauthorized"}
        assert addon.paths[-1] == "/RPC2/challenge"


def test_the_handshake_runs_once_before_the_first_call() -> None:
    with fake_addon() as addon:
        addon.handlers["solus.status"] = lambda _p: {}
        client = _client(addon)

        client.call("solus.status", {})
        client.call("solus.status", {})

        assert addon.methods_called() == ["solus.hello", "solus.status", "solus.status"]


def test_a_wrong_token_is_unauthorized() -> None:
    with fake_addon() as addon:
        module = overlay_module("server.client")
        client = module.AddonClient(module.AddonEndpoint(port=addon.port, token="wrong" * 8))

        error = _failure(client)

        assert error.code == "addon_unavailable"
        assert error.details == {"reason": "unauthorized"}
        assert addon.calls == []


def test_missing_port_or_token_is_addon_unavailable_not_running() -> None:
    error = _failure(_client(None))

    assert error.code == "addon_unavailable"
    assert error.details == {"reason": "not_running"}
    assert "add-on" in str(error)


def test_a_refused_connection_is_not_running() -> None:
    with fake_addon() as addon:
        client = _client(addon)
    error = _failure(client)

    assert error.details == {"reason": "not_running"}


def test_a_slow_add_on_times_out_without_replaying() -> None:
    with fake_addon() as addon:
        addon.delay = 1.0
        client = _client(addon, deadline_slack_seconds=-14.5)  # 0.5 s read deadline

        error = _failure(client)

        assert error.details == {"reason": "timeout"}


def test_a_protocol_version_mismatch_is_refused() -> None:
    with fake_addon() as addon:
        addon.handlers["solus.hello"] = lambda _p: hello_result(protocol_version=1)

        error = _failure(_client(addon))

        assert error.details == {"reason": "protocol_mismatch"}
        assert addon.methods_called() == ["solus.hello"]


def test_an_unknown_method_fault_is_protocol_mismatch() -> None:
    with fake_addon() as addon:
        error = _failure(_client(addon), "solus.nope")

        assert error.details == {"reason": "protocol_mismatch"}


def test_an_oversized_reply_is_refused() -> None:
    with fake_addon() as addon:
        module = overlay_module("server.client")
        blob = xmlrpc.client.dumps(("x" * (module.MAX_RESPONSE_BYTES + 10),), methodresponse=True)
        client = _client(addon)
        client.call("solus.hello", {})
        addon.raw_reply = blob.encode()

        error = _failure(client)

        assert error.code == "op_failed"
        assert error.details == {"reason": "response_too_large"}


def test_a_garbage_reply_is_protocol_mismatch() -> None:
    with fake_addon() as addon:
        client = _client(addon)
        client.call("solus.hello", {})
        addon.raw_reply = b"<html>not xml-rpc</html>"

        assert _failure(client).details == {"reason": "protocol_mismatch"}


def test_a_non_json_or_nan_payload_is_refused() -> None:
    with fake_addon() as addon:
        client = _client(addon)
        client.call("solus.hello", {})
        for payload in ("not json", '{"ok":true,"result":{"v":NaN}}', "[1]", '{"ok":"yes"}'):
            addon.raw_reply = xmlrpc.client.dumps((payload,), methodresponse=True).encode()
            assert _failure(client).details == {"reason": "protocol_mismatch"}


def test_add_on_errors_map_to_fixed_codes_and_never_echo_its_message() -> None:
    with fake_addon() as addon:
        from .test_server_support import AddonError  # isort: skip

        def refuse(_p: dict[str, Any]) -> dict[str, Any]:
            raise AddonError(
                "op_failed", {"op_id": "pad1", "op": "pad", "reason": "recompute_failed",
                              "committed": False, "path": "/Users/x/secret.FCStd"}
            )  # fmt: skip

        addon.handlers["solus.status"] = refuse

        error = _failure(_client(addon))

        assert error.code == "op_failed"
        assert error.details == {
            "op_id": "pad1", "op": "pad", "reason": "recompute_failed", "committed": False,
        }  # fmt: skip
        text = str(error)
        assert "SECRET" not in text and "/Users" not in text and "secret.FCStd" not in text


def test_an_unknown_add_on_error_code_becomes_op_failed() -> None:
    with fake_addon() as addon:
        from .test_server_support import AddonError  # isort: skip

        def refuse(_p: dict[str, Any]) -> dict[str, Any]:
            raise AddonError("totally_new_code")

        addon.handlers["solus.status"] = refuse

        assert _failure(_client(addon)).code == "op_failed"


def test_an_oversized_request_is_refused_before_sending() -> None:
    with fake_addon() as addon:
        module = overlay_module("server.client")
        client = _client(addon)

        with pytest.raises(overlay_module("server.errors").FreeCADToolError) as caught:
            client.call("solus.measure", {"blob": "x" * (module.MAX_REQUEST_BYTES + 1)})

        assert caught.value.code == "invalid_plan"
        assert addon.calls == []


def test_request_payload_is_one_json_string() -> None:
    with fake_addon() as addon:
        addon.handlers["solus.measure"] = lambda p: {"echo": p}

        out = _client(addon).call("solus.measure", {"document": "Mount", "what": "bbox"})

        assert out == {"echo": {"document": "Mount", "what": "bbox"}}
        assert json.loads(json.dumps(addon.calls[-1][1])) == addon.calls[-1][1]


def test_the_token_is_never_in_repr_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    module = overlay_module("server.client")
    endpoint = module.AddonEndpoint(port=9886, token=TOKEN)
    with caplog.at_level("DEBUG"), fake_addon() as addon:
        client = module.AddonClient(module.AddonEndpoint(port=addon.port, token="bad" * 12))
        _failure(client)

    assert TOKEN not in repr(endpoint) and TOKEN not in repr(client)
    assert "bad" * 12 not in caplog.text and TOKEN not in caplog.text


@pytest.mark.parametrize(
    ("port", "token", "ok"),
    [
        ("9886", TOKEN, True),
        ("", TOKEN, False),
        ("9886", "", False),
        ("abc", TOKEN, False),
        ("0", TOKEN, False),
        ("70000", TOKEN, False),
        ("9886", "has space", False),
        ("9886", "line\nbreak", False),
        ("9886", "x" * 600, False),
    ],
)
def test_endpoint_from_env_only_accepts_sane_values(port: str, token: str, ok: bool) -> None:
    module = overlay_module("server.client")

    endpoint = module.endpoint_from_env(
        {"SOLUS_FREECAD_RPC_PORT": port, "SOLUS_FREECAD_RPC_TOKEN": token}
    )

    assert (endpoint is not None) is ok


def test_a_failing_hole_position_index_reaches_the_client() -> None:
    """Live finding: the add-on named the failing hole position, but this sanitiser dropped the
    key, so SOL never learned which of its positions to move."""
    sanitize_details = overlay_module("server.errors").sanitize_details

    kept = sanitize_details({"op": "hole", "reason": "hole_crosses_face_edge", "position": 1})

    assert kept == {"op": "hole", "reason": "hole_crosses_face_edge", "position": 1}


@pytest.mark.parametrize("position", [-1, 64, True, 1.5, "1", None])
def test_an_unsafe_position_index_is_dropped(position: object) -> None:
    sanitize_details = overlay_module("server.errors").sanitize_details

    assert "position" not in sanitize_details({"position": position})
