"""SOLUSDEV-331 T3 - the add-on's loopback XML-RPC listener (ADR-045, API doc section 4).

Runs under plain Python (no FreeCAD): the RPC layer is stdlib only and the method table is built
against a fake FreeCAD shim. A real server is started on an ephemeral loopback port.
"""

import http.client
import json
import os
import socket
import threading
import types
import xmlrpc.client
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ..solus.addon.SolusFreeCAD import protocol, rpc
from ..solus.ops import rpc_auth

TOKEN = "t" * 43
PACKAGE = "integrations.mcp.freecad.solus.addon.SolusFreeCAD"


def _echo_method(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    return {"echo": params}


def _boom_method(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    raise RuntimeError("secret internal detail /Users/someone/file.step")


def _typed_method(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
    raise protocol.AddonError("stale_plan")


METHODS = {
    "solus.echo": rpc.MethodSpec(handler=_echo_method, timeout_s=5, on_gui=False),
    "solus.boom": rpc.MethodSpec(handler=_boom_method, timeout_s=5, on_gui=False),
    "solus.typed": rpc.MethodSpec(handler=_typed_method, timeout_s=5, on_gui=False),
}


@pytest.fixture
def server() -> Iterator[rpc.RpcServer]:
    instance = rpc.RpcServer(METHODS, TOKEN, rpc.InlineDispatcher(), ports=(0,))
    instance.start()
    yield instance
    instance.stop()


def _challenge(server: rpc.RpcServer, client_nonce: str | None = None) -> tuple[int, Any]:
    """(status, response) of a challenge; the response's headers carry the nonce and proof."""
    headers = (
        {}
        if client_nonce == ""
        else {rpc_auth.HEADER_CLIENT_NONCE: client_nonce or rpc_auth.new_nonce()}
    )
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        connection.request("POST", rpc_auth.CHALLENGE_PATH, body=b"", headers=headers)
        response = connection.getresponse()
        response.read()
        return response.status, response
    finally:
        connection.close()


def _nonce(server: rpc.RpcServer) -> str:
    status, response = _challenge(server)
    assert status == 200
    return str(response.getheader(rpc_auth.HEADER_SERVER_NONCE))


def _addon_exchange(
    server: rpc.RpcServer,
    body: bytes,
    *,
    token: str | None = TOKEN,
    nonce: str | None = None,
    headers: dict[str, str] | None = None,
    path: str = "/RPC2",
) -> tuple[int, bytes, str, str | None]:
    """(status, body, server nonce, reply MAC). `token=None` sends no auth headers at all."""
    merged = {"Content-Type": "text/xml"}
    nonce = nonce or _nonce(server)
    if token is not None:
        merged[rpc_auth.HEADER_SERVER_NONCE] = nonce
        merged[rpc_auth.HEADER_REQUEST_MAC] = rpc_auth.request_mac(token, server.port, nonce, body)
    merged.update(headers or {})
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        connection.request("POST", path, body=body, headers=merged)
        response = connection.getresponse()
        data = response.read()
        return response.status, data, nonce, response.getheader(rpc_auth.HEADER_REPLY_MAC)
    finally:
        connection.close()


def _addon_post(server: rpc.RpcServer, body: bytes, **options: Any) -> tuple[int, bytes]:
    status, data, _nonce_used, _mac = _addon_exchange(server, body, **options)
    return status, data


def _xml(method: str, *params: Any) -> bytes:
    return xmlrpc.client.dumps(params, methodname=method).encode()


def _addon_call(server: rpc.RpcServer, method: str, *params: Any) -> Any:
    status, data = _addon_post(server, _xml(method, *params))
    assert status == 200, status
    (value,), _ = xmlrpc.client.loads(data)
    return value


def _addon_envelope(server: rpc.RpcServer, method: str, payload: object) -> dict[str, Any]:
    result = json.loads(_addon_call(server, method, json.dumps(payload)))
    assert isinstance(result, dict)
    return result


def _fault_code(data: bytes) -> int:
    with pytest.raises(xmlrpc.client.Fault) as raised:
        xmlrpc.client.loads(data)
    return int(raised.value.faultCode)


# --- token ---------------------------------------------------------------------------------


def test_a_call_without_a_challenge_nonce_is_401_and_never_reaches_a_method(
    server: rpc.RpcServer,
) -> None:
    status, data = _addon_post(server, _xml("solus.echo", "{}"), token=None)

    assert status == 401
    assert b"echo" not in data


@pytest.mark.parametrize("token", ["wrong", "", "t" * 42, "t" * 44, "é" * 43])
def test_a_call_signed_with_the_wrong_token_is_401(server: rpc.RpcServer, token: str) -> None:
    status, _ = _addon_post(server, _xml("solus.echo", "{}"), token=token)

    assert status == 401


def test_a_bearer_token_alone_is_401(server: rpc.RpcServer) -> None:
    """Protocol 1's bearer header is no longer accepted: the token must never be sent."""
    status, _ = _addon_post(
        server, _xml("solus.echo", "{}"), token=None, headers={"Authorization": f"Bearer {TOKEN}"}
    )

    assert status == 401


def test_a_signed_call_reaches_the_method_and_the_reply_is_signed(server: rpc.RpcServer) -> None:
    status, data, nonce, mac = _addon_exchange(server, _xml("solus.echo", json.dumps({"a": 1})))

    assert status == 200
    assert rpc_auth.matches(mac, rpc_auth.reply_mac(TOKEN, server.port, nonce, data))
    (value,), _ = xmlrpc.client.loads(data)
    assert json.loads(value) == {"ok": True, "result": {"echo": {"a": 1}}}


def test_a_nonce_works_once(server: rpc.RpcServer) -> None:
    nonce = _nonce(server)
    body = _xml("solus.echo", "{}")

    assert _addon_post(server, body, nonce=nonce)[0] == 200
    assert _addon_post(server, body, nonce=nonce)[0] == 401


def test_a_nonce_the_server_never_issued_is_401(server: rpc.RpcServer) -> None:
    assert _addon_post(server, _xml("solus.echo", "{}"), nonce=rpc_auth.new_nonce())[0] == 401


def test_a_signed_body_cannot_be_swapped(server: rpc.RpcServer) -> None:
    nonce = _nonce(server)
    mac = rpc_auth.request_mac(TOKEN, server.port, nonce, _xml("solus.echo", "{}"))
    headers = {rpc_auth.HEADER_SERVER_NONCE: nonce, rpc_auth.HEADER_REQUEST_MAC: mac}

    status, _ = _addon_post(server, _xml("solus.boom", "{}"), token=None, headers=headers)

    assert status == 401


def test_the_challenge_proves_the_token_and_the_bound_port(server: rpc.RpcServer) -> None:
    client_nonce = rpc_auth.new_nonce()

    status, response = _challenge(server, client_nonce)

    server_nonce = response.getheader(rpc_auth.HEADER_SERVER_NONCE)
    proof = response.getheader(rpc_auth.HEADER_PROOF)
    assert status == 200 and rpc_auth.is_nonce(server_nonce)
    assert rpc_auth.matches(
        proof, rpc_auth.server_proof(TOKEN, server.port, client_nonce, server_nonce)
    )
    assert not rpc_auth.matches(
        proof, rpc_auth.server_proof(TOKEN, server.port + 1, client_nonce, server_nonce)
    )
    assert TOKEN not in str(response.getheaders())


@pytest.mark.parametrize("client_nonce", ["", "short", "Z" * 32])
def test_a_challenge_without_a_well_formed_client_nonce_is_400(
    server: rpc.RpcServer, client_nonce: str
) -> None:
    status, response = _challenge(server, client_nonce)

    assert status == 400
    assert response.getheader(rpc_auth.HEADER_PROOF) is None


def test_a_challenge_flood_drops_expired_nonces_before_live_ones() -> None:
    """Re-check LOW: a flood of challenges must not evict a live nonce while expired ones remain."""
    now = [0.0]
    challenges = rpc.Challenges(ttl_s=10, cap=3, clock=lambda: now[0])
    stale = [challenges.issue(), challenges.issue()]
    now[0] = 5.0
    live = challenges.issue()
    now[0] = 11.0  # the first two have expired, `live` has not
    challenges.issue()
    challenges.issue()

    assert challenges.consume(live)
    assert not any(challenges.consume(nonce) for nonce in stale)


def test_challenges_expire_and_are_capped() -> None:
    now = [0.0]
    challenges = rpc.Challenges(ttl_s=10, cap=2, clock=lambda: now[0])
    oldest, _middle, newest = challenges.issue(), challenges.issue(), challenges.issue()

    assert not challenges.consume(oldest)  # dropped past the cap
    assert challenges.consume(newest)
    stale = challenges.issue()
    now[0] = 10.5
    assert not challenges.consume(stale)  # past its time to live


# --- loopback only -------------------------------------------------------------------------


def test_the_listener_is_bound_to_loopback_only(server: rpc.RpcServer) -> None:
    assert server.bound_host == "127.0.0.1"


@pytest.mark.parametrize("host", ["0.0.0.0", "", "::", "192.168.1.5", "localhost"])  # noqa: S104
def test_a_non_loopback_bind_address_is_refused(host: str) -> None:
    with pytest.raises(ValueError):
        rpc.RpcServer(METHODS, TOKEN, rpc.InlineDispatcher(), host=host, ports=(0,))


def test_a_browser_origin_is_403(server: rpc.RpcServer) -> None:
    status, _ = _addon_post(
        server, _xml("solus.echo", "{}"), headers={"Origin": "https://evil.example"}
    )

    assert status == 403


def test_a_non_loopback_host_header_is_403(server: rpc.RpcServer) -> None:
    status, _ = _addon_post(
        server, _xml("solus.echo", "{}"), headers={"Host": "attacker.example:9886"}
    )

    assert status == 403


@pytest.mark.parametrize("host", ["127.0.0.1:9886", "localhost:9886", "[::1]:9886"])
def test_loopback_host_headers_are_accepted(server: rpc.RpcServer, host: str) -> None:
    status, _ = _addon_post(server, _xml("solus.echo", "{}"), headers={"Host": host})

    assert status == 200


def test_a_non_xml_content_type_is_415(server: rpc.RpcServer) -> None:
    status, _ = _addon_post(
        server, _xml("solus.echo", "{}"), headers={"Content-Type": "application/json"}
    )

    assert status == 415


def test_other_paths_and_verbs_are_refused(server: rpc.RpcServer) -> None:
    assert _addon_post(server, _xml("solus.echo", "{}"), path="/other")[0] == 404
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    connection.request("GET", "/RPC2")
    assert connection.getresponse().status in (404, 405, 501)
    connection.close()


# --- method allowlist ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "method",
    [
        "execute_code",
        "solus.execute_code",
        "system.listMethods",
        "system.multicall",
        "solus.__class__",
        "__import__",
        "solus.unknown",
    ],
)
def test_only_registered_methods_are_callable(server: rpc.RpcServer, method: str) -> None:
    status, data = _addon_post(server, _xml(method, "{}"))

    assert status == 200
    assert _fault_code(data) == -32601


@pytest.mark.parametrize(
    "name", ["execute_code", "exec", "solus.execute_code", "solus.eval", "solus.macro", "x.y"]
)
def test_a_method_table_with_a_bad_name_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        rpc.RpcServer(
            {name: rpc.MethodSpec(handler=_echo_method, timeout_s=1)},
            TOKEN,
            rpc.InlineDispatcher(),
            ports=(0,),
        )


def _table(service: types.ModuleType, *, gui: bool = True) -> dict[str, rpc.MethodSpec]:
    table: dict[str, rpc.MethodSpec] = service.build_methods(
        service.AddonInfo(freecad_version="26.3", gui=gui, workspace_allowed=lambda _w: True)
    )
    return table


def test_the_real_method_table_is_the_fixed_documented_set(
    addon_modules: types.ModuleType,
) -> None:
    table = _table(addon_modules)

    assert set(table) == {
        "solus.hello",
        "solus.status",
        "solus.list_documents",
        "solus.fingerprint",
        "solus.inspect_document",
        "solus.inspect_step",
        "solus.measure",
        "solus.check_clearance",
        "solus.export_document",
        "solus.get_view",
        "solus.build",
        "solus.save_document",
    }
    assert not any("exec" in name or "eval" in name or "macro" in name for name in table)


def test_documented_deadlines(addon_modules: types.ModuleType) -> None:
    table = _table(addon_modules)

    assert table["solus.build"].timeout_s == 120
    assert table["solus.get_view"].timeout_s == 30
    assert table["solus.inspect_step"].timeout_s == 60
    assert table["solus.export_document"].timeout_s == 60
    assert table["solus.measure"].timeout_s == 15


def test_hello_reports_protocol_and_methods(addon_modules: types.ModuleType) -> None:
    table = _table(addon_modules, gui=False)

    result = table["solus.hello"].handler({}, protocol.Deadline.after(5))

    assert result["protocol_version"] == 2
    assert result["gui"] is False
    assert result["freecad_version"] == "26.3"
    assert sorted(result["methods"]) == sorted(table)
    assert len(result["instance_id"]) >= 16


def test_methods_reject_unknown_fields(addon_modules: types.ModuleType) -> None:
    table = _table(addon_modules)

    with pytest.raises(protocol.AddonError) as raised:
        table["solus.fingerprint"].handler(
            {"document": "Mount", "extra": 1}, protocol.Deadline.after(5)
        )

    assert raised.value.code == "invalid_plan"


@pytest.mark.parametrize("name", ["", "1abc", "has space", "a" * 65, "../x", "a;b"])
def test_methods_validate_document_names(addon_modules: types.ModuleType, name: str) -> None:
    table = _table(addon_modules)

    with pytest.raises(protocol.AddonError) as raised:
        table["solus.fingerprint"].handler({"document": name}, protocol.Deadline.after(5))

    assert raised.value.code == "invalid_plan"


# --- payload bounds ------------------------------------------------------------------------


@pytest.mark.parametrize("params", [(), ("{}", "{}"), (1,), ([],)])
def test_params_must_be_exactly_one_string(server: rpc.RpcServer, params: tuple[Any, ...]) -> None:
    _, data = _addon_post(server, _xml("solus.echo", *params))

    assert _fault_code(data) == -32602


def test_a_param_over_256_kib_is_refused(server: rpc.RpcServer) -> None:
    payload = json.dumps({"x": "a" * protocol.MAX_PARAM_BYTES})

    status, data = _addon_post(server, _xml("solus.echo", payload))

    assert status == 200
    assert _fault_code(data) == -32602


def test_a_request_body_over_the_cap_is_413(server: rpc.RpcServer) -> None:
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    sock.sendall(
        b"POST /RPC2 HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: text/xml\r\n"
        + f"{rpc_auth.HEADER_SERVER_NONCE}: {_nonce(server)}\r\n".encode()
        + f"Content-Length: {protocol.MAX_REQUEST_BODY_BYTES + 1}\r\n\r\n".encode()
    )
    reply = sock.recv(64)
    sock.close()

    assert b" 413 " in reply


def test_a_missing_content_length_is_411(server: rpc.RpcServer) -> None:
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=5)
    sock.sendall(
        b"POST /RPC2 HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: text/xml\r\n"
        + f"{rpc_auth.HEADER_SERVER_NONCE}: {_nonce(server)}\r\n".encode()
        + b"Connection: close\r\n\r\n"
    )
    reply = sock.recv(64)
    sock.close()

    assert b" 411 " in reply


@pytest.mark.parametrize("payload", ["not json", "[1,2]", '"str"', "NaN", '{"a": Infinity}'])
def test_a_non_object_or_non_finite_json_is_invalid(server: rpc.RpcServer, payload: str) -> None:
    result = json.loads(_addon_call(server, "solus.echo", payload))

    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_plan"


def test_malformed_xml_is_a_parse_fault(server: rpc.RpcServer) -> None:
    status, data = _addon_post(server, b"<methodCall><oops")

    assert status == 200
    assert _fault_code(data) == -32700


# --- error handling ------------------------------------------------------------------------


def test_an_internal_error_never_leaks_its_message(server: rpc.RpcServer) -> None:
    logged: list[str] = []
    server.log = logged.append

    result = _addon_envelope(server, "solus.boom", {})

    assert result["ok"] is False
    assert result["error"]["code"] == "op_failed"
    assert "secret" not in json.dumps(result)
    assert "/Users" not in json.dumps(result)
    assert logged and "RuntimeError" in logged[0]


def test_a_typed_error_passes_through(server: rpc.RpcServer) -> None:
    result = _addon_envelope(server, "solus.typed", {})

    assert result["error"]["code"] == "stale_plan"


# --- token file ----------------------------------------------------------------------------


def _write_token_file(directory: Path, content: str, mode: int = 0o600) -> Path:
    path = directory / "rpc-token"
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_load_token_reads_a_private_file(tmp_path: Path) -> None:
    _write_token_file(tmp_path, TOKEN + "\n")

    assert rpc.load_token(tmp_path) == TOKEN


def test_load_token_refuses_a_short_token(tmp_path: Path) -> None:
    _write_token_file(tmp_path, "short")

    with pytest.raises(rpc.TokenError):
        rpc.load_token(tmp_path)


def test_load_token_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(rpc.TokenError):
        rpc.load_token(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_load_token_refuses_a_group_or_world_readable_file(tmp_path: Path) -> None:
    _write_token_file(tmp_path, TOKEN, mode=0o644)

    with pytest.raises(rpc.TokenError):
        rpc.load_token(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_load_token_refuses_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.write_text(TOKEN, encoding="utf-8")
    os.chmod(real, 0o600)
    state = tmp_path / "state"
    state.mkdir()
    (state / "rpc-token").symlink_to(real)

    with pytest.raises(rpc.TokenError):
        rpc.load_token(state)


# --- ports ---------------------------------------------------------------------------------


def test_the_server_walks_to_the_next_free_port_and_records_it(tmp_path: Path) -> None:
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    taken = blocker.getsockname()[1]
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    candidate = probe.getsockname()[1]
    probe.close()
    instance = rpc.RpcServer(
        METHODS, TOKEN, rpc.InlineDispatcher(), ports=(taken, candidate), state_dir=tmp_path
    )
    try:
        assert instance.start() == candidate
        assert (tmp_path / "rpc-port").read_text(encoding="utf-8").strip() == str(candidate)
    finally:
        instance.stop()
        blocker.close()


def test_all_ports_busy_is_an_error() -> None:
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    instance = rpc.RpcServer(
        METHODS, TOKEN, rpc.InlineDispatcher(), ports=(blocker.getsockname()[1],)
    )
    try:
        with pytest.raises(OSError):
            instance.start()
    finally:
        blocker.close()


# --- GUI-thread dispatcher -----------------------------------------------------------------


def test_the_gui_dispatcher_runs_work_only_when_pumped() -> None:
    dispatcher = rpc.GuiDispatcher()
    results: list[object] = []
    ran_on: list[int] = []

    def work(deadline: protocol.Deadline) -> dict[str, Any]:
        ran_on.append(threading.get_ident())
        return {"v": 1}

    worker = threading.Thread(target=lambda: results.append(dispatcher.submit(work, 5.0)))
    worker.start()
    assert dispatcher.wait_for_work(2.0)
    assert not ran_on
    dispatcher.pump()
    worker.join(5)

    assert results == [{"v": 1}]
    assert ran_on == [threading.get_ident()]


def test_the_gui_dispatcher_times_out_when_nothing_pumps() -> None:
    dispatcher = rpc.GuiDispatcher(grace_s=0.05)

    with pytest.raises(protocol.AddonError) as raised:
        dispatcher.submit(lambda d: {}, 0.05)

    assert raised.value.details["reason"] == "rpc_timeout"


def test_a_timed_out_task_is_skipped_when_pumped_later() -> None:
    dispatcher = rpc.GuiDispatcher(grace_s=0.05)
    ran: list[int] = []

    def work(deadline: protocol.Deadline) -> dict[str, Any]:
        ran.append(1)
        return {}

    with pytest.raises(protocol.AddonError):
        dispatcher.submit(work, 0.05)
    dispatcher.pump()

    assert ran == []


def test_a_task_exception_is_returned_to_the_caller() -> None:
    dispatcher = rpc.GuiDispatcher()

    def work(deadline: protocol.Deadline) -> dict[str, Any]:
        raise protocol.AddonError("stale_plan")

    box: list[BaseException] = []

    def call() -> None:
        try:
            dispatcher.submit(work, 5.0)
        except protocol.AddonError as error:
            box.append(error)

    worker = threading.Thread(target=call)
    worker.start()
    assert dispatcher.wait_for_work(2.0)
    dispatcher.pump()
    worker.join(5)

    assert isinstance(box[0], protocol.AddonError) and box[0].code == "stale_plan"


def _submit_quietly(dispatcher: rpc.GuiDispatcher, timeout: float) -> None:
    try:
        dispatcher.submit(lambda d: {}, timeout)
    except protocol.AddonError:
        pass


def test_the_gui_dispatcher_bounds_its_queue() -> None:
    dispatcher = rpc.GuiDispatcher(max_pending=1, grace_s=0.05)
    first = threading.Thread(target=_submit_quietly, args=(dispatcher, 0.5))
    first.start()
    assert dispatcher.wait_for_work(2.0)

    with pytest.raises(protocol.AddonError) as raised:
        dispatcher.submit(lambda d: {}, 0.05)

    assert raised.value.details["reason"] == "rpc_timeout"
    first.join(5)


def test_a_task_running_past_the_timeout_is_outcome_unknown_not_failed() -> None:
    dispatcher = rpc.GuiDispatcher(grace_s=0.05)
    started = threading.Event()
    release = threading.Event()
    finished: list[int] = []

    def work(deadline: protocol.Deadline) -> dict[str, Any]:
        started.set()
        release.wait(5)
        finished.append(1)
        return {"built": True}

    def pump_once() -> None:
        dispatcher.wait_for_work(2.0)
        dispatcher.pump()

    pumper = threading.Thread(target=pump_once)
    pumper.start()
    with pytest.raises(protocol.AddonError) as raised:
        dispatcher.submit(work, 0.05)
    assert started.is_set()

    error = raised.value.to_error()
    assert error["code"] == "op_failed"
    assert error["details"]["reason"] == "rpc_timeout_outcome_unknown"
    assert "committed" not in error["details"]
    assert "aborted" not in error["message"]
    assert "re-inspect" in error["message"]
    release.set()
    pumper.join(5)
    assert finished == [1]


def test_a_queued_task_that_times_out_never_runs_and_says_so() -> None:
    dispatcher = rpc.GuiDispatcher(grace_s=0.05)
    ran: list[int] = []

    def work(deadline: protocol.Deadline) -> dict[str, Any]:
        ran.append(1)
        return {}

    with pytest.raises(protocol.AddonError) as raised:
        dispatcher.submit(work, 0.05)
    dispatcher.pump()

    assert ran == []
    assert raised.value.details["reason"] == "rpc_timeout"
    assert raised.value.details["committed"] is False


def test_a_task_cannot_start_after_the_caller_cancelled_it() -> None:
    task = rpc.Task(lambda d: {}, 1.0)

    assert task.try_cancel() is True
    assert task.try_start() is False


def test_a_running_task_cannot_be_cancelled() -> None:
    task = rpc.Task(lambda d: {}, 1.0)

    assert task.try_start() is True
    assert task.try_cancel() is False


def test_load_token_refuses_an_oversized_file(tmp_path: Path) -> None:
    _write_token_file(tmp_path, "x" * (rpc.MAX_TOKEN_FILE_BYTES + 1))

    with pytest.raises(rpc.TokenError):
        rpc.load_token(tmp_path)
