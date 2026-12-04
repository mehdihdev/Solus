"""Shared fixtures for the test_server_* modules: a fake add-on on loopback and server builders.

The fake speaks the add-on's real wire format (XML-RPC over HTTP POST to /RPC2, bearer token,
one JSON string in, one JSON string out; docs/api/freecad-development.md section 4), so the
tests exercise the real client end to end. It never imports FreeCAD.
"""

from __future__ import annotations

import json
import threading
import time
import xmlrpc.client
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .freecad_paths import overlay_module  # isort: skip

TOKEN = "t0k3n-" + "x" * 40
FP_A = ":".join(["0123456789abcdef"] * 4)
FP_B = ":".join(["fedcba9876543210"] * 4)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

Handler = Callable[[dict[str, Any]], dict[str, Any]]

PLAN: dict[str, Any] = {
    "schema_version": 1,
    "title": "Wrist camera mount",
    "document": "Mount",
    "ops": [
        {"id": "mount", "op": "body", "name": "Body"},
        {
            "id": "base",
            "op": "sketch",
            "body": "mount",
            "plane": "XY",
            "geometry": [{"id": "r1", "type": "rect", "origin": [0, 0], "width": 40, "height": 30}],
        },
        {"id": "pad1", "op": "pad", "sketch": "base", "length_mm": 5},
    ],
}

METRICS: dict[str, Any] = {
    "bbox_mm": {"min": [0, 0, 0], "max": [40, 30, 5], "size": [40, 30, 5]},
    "volume_mm3": 6000.0,
    "bodies": [
        {"id": "mount", "name": "Body", "volume_mm3": 6000.0,
         "bbox_mm": {"min": [0, 0, 0], "max": [40, 30, 5]}},
    ],
    "sketches": [{"id": "base", "dof": 0, "fully_constrained": True}],
    "interference": {"count": 0, "pairs": []},
}  # fmt: skip


def hello_result(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "protocol_version": 1,
        "addon_version": "0.1.0",
        "freecad_version": "26.3",
        "gui": True,
        "instance_id": "abc",
        "methods": ["solus.hello"],
    }
    return {**base, **overrides}


class FakeAddon:
    """Loopback XML-RPC add-on double. `handlers` maps method name -> callable(params)->result."""

    def __init__(self) -> None:
        self.handlers: dict[str, Handler] = {"solus.hello": lambda _p: hello_result()}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.headers: list[dict[str, str]] = []
        self.delay = 0.0
        self.raw_reply: bytes | None = None
        self.status_override: int | None = None
        self.fault: tuple[int, str] | None = None
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _request_handler(self))
        self.port: int = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def reply(self, auth: str | None, body: bytes) -> tuple[int, bytes]:
        """(HTTP status, body) for one request."""
        if auth != f"Bearer {TOKEN}":
            return 401, b""
        if self.status_override is not None:
            return self.status_override, b""
        if self.delay:
            time.sleep(self.delay)
        if self.raw_reply is not None:
            return 200, self.raw_reply
        if self.fault is not None:
            return 200, _fault_xml(*self.fault)
        params, method = xmlrpc.client.loads(body)
        payload = json.loads(str(params[0]))
        self.calls.append((str(method), payload))
        handler = self.handlers.get(str(method))
        if handler is None:
            return 200, _fault_xml(-32601, "no such method")
        reply = xmlrpc.client.dumps((json.dumps(_envelope(handler, payload)),), methodresponse=True)
        return 200, reply.encode()

    def start(self) -> FakeAddon:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def methods_called(self) -> list[str]:
        return [m for m, _ in self.calls]

    def last(self, method: str) -> dict[str, Any]:
        return [p for m, p in self.calls if m == method][-1]


def _fault_xml(code: int, message: str) -> bytes:
    return xmlrpc.client.dumps(xmlrpc.client.Fault(code, message), methodresponse=True).encode()


def _request_handler(owner: FakeAddon) -> type[BaseHTTPRequestHandler]:
    class _Req(BaseHTTPRequestHandler):
        def log_message(self, *_a: Any) -> None:
            return

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            owner.headers.append({k.lower(): v for k, v in self.headers.items()})
            status, data = owner.reply(self.headers.get("Authorization"), body)
            self.send_response(status)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

    return _Req


def _envelope(handler: Handler, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "result": handler(payload)}
    except AddonError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": "SECRET /Users/x/design",
                                       "details": exc.details}}  # fmt: skip


class AddonError(Exception):
    def __init__(self, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.details = details or {}


@contextmanager
def fake_addon() -> Iterator[FakeAddon]:
    addon = FakeAddon().start()
    try:
        yield addon
    finally:
        addon.stop()


def env_for(addon: FakeAddon | None, workspace: Path | None) -> dict[str, str]:
    env: dict[str, str] = {}
    if addon is not None:
        env["SOLUS_FREECAD_RPC_PORT"] = str(addon.port)
        env["SOLUS_FREECAD_RPC_TOKEN"] = TOKEN
    if workspace is not None:
        env["SOLUS_MCP_WORKSPACE"] = str(workspace)
    return env


def server_module() -> Any:
    return overlay_module("server.server")


def make_server(addon: FakeAddon | None, workspace: Path | None) -> Any:
    return server_module().SolusFreeCADServer(env_for(addon, workspace))


def text_of(result: Any) -> str:
    return "".join(b.text for b in result.content if getattr(b, "type", "") == "text")
