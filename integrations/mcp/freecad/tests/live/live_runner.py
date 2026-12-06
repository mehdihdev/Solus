# mypy: ignore-errors
# ruff: noqa: N999
"""Runs INSIDE FreeCAD's interpreter (`freecadcmd live_runner.py`, SOLUSDEV-331 T3 live tests).

Not a test module. It loads a STAGED add-on exactly the way `Init.py` does (by file path, private
package name), builds the real method table and runs a list of steps against it in ONE FreeCAD
session so document state carries between steps. Inputs come from environment variables; the
result is written to a JSON file (FreeCAD's own console output is noisy and unstructured):

  SOLUS_LIVE_ADDON  directory that contains the staged `SolusFreeCAD/`
  SOLUS_LIVE_STEPS  JSON list of steps
  SOLUS_LIVE_OUT    where to write `{"steps": [...]}`

A step is `{"method": "solus.x", "params": {...}, "expire_after_checks": n?}`, (a param value
`"$FP:Doc"` becomes that document's current fingerprint), or one of the probes
`_http` (a real XML-RPC round trip to a listener started in this process) and `_selectors`.
"""

import http.client
import importlib
import importlib.util
import json
import os
import sys
import traceback
import xmlrpc.client


def _load_staged_package(addon_dir):
    root = os.path.join(addon_dir, "SolusFreeCAD", "solus_freecad_addon")
    spec = importlib.util.spec_from_file_location(
        "solus_freecad_addon",
        os.path.join(root, "__init__.py"),
        submodule_search_locations=[root],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["solus_freecad_addon"] = module
    spec.loader.exec_module(module)


def _expiring_deadline(protocol, checks):
    class Expiring(protocol.Deadline):
        """Expires after `checks` calls to `expired()` (a deadline passing mid-build)."""

        def __init__(self):
            object.__setattr__(self, "at", 1.0e18)
            object.__setattr__(self, "left", checks)

        def expired(self):
            object.__setattr__(self, "left", self.left - 1)
            return self.left < 0

    return Expiring()


def _resolve_guards(table, protocol, params):
    """Replace a top-level `"$FP:<document>"` value with that document's current fingerprint."""
    out = dict(params)
    for key, value in params.items():
        if isinstance(value, str) and value.startswith("$FP:"):
            deadline = protocol.Deadline.after(60)
            found = table["solus.fingerprint"].handler({"document": value[4:]}, deadline)
            out[key] = found["fingerprint"]
    return out


def _run_step(table, protocol, step):
    spec = table[step["method"]]
    checks = step.get("expire_after_checks")
    if checks is None:
        deadline = protocol.Deadline.after(120)
    else:
        deadline = _expiring_deadline(protocol, checks)
    try:
        params = _resolve_guards(table, protocol, step.get("params", {}))
        return {"ok": True, "result": spec.handler(params, deadline)}
    except protocol.AddonError as error:
        return {"ok": False, "error": error.to_error()}


def _http_probe(rpc, table, step):
    token = "k" * 43
    server = rpc.RpcServer(table, token, rpc.InlineDispatcher(), ports=(0,))
    port = server.start()
    try:
        auth = rpc.rpc_auth  # the staged add-on's own copy of ops/rpc_auth.py
        body = xmlrpc.client.dumps(("{}",), methodname=step["rpc"]).encode()
        client_nonce = auth.new_nonce()
        challenge = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        challenge.request(
            "POST", auth.CHALLENGE_PATH, body=b"", headers={auth.HEADER_CLIENT_NONCE: client_nonce}
        )
        answer = challenge.getresponse()
        answer.read()
        nonce = answer.getheader(auth.HEADER_SERVER_NONCE)
        proved = auth.matches(
            answer.getheader(auth.HEADER_PROOF), auth.server_proof(token, port, client_nonce, nonce)
        )
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        headers = {
            "Content-Type": "text/xml",
            auth.HEADER_SERVER_NONCE: nonce,
            auth.HEADER_REQUEST_MAC: auth.request_mac(token, port, nonce, body),
        }
        conn.request("POST", "/RPC2", body=body, headers=headers)
        reply = conn.getresponse()
        data = reply.read()
        signed = auth.matches(
            reply.getheader(auth.HEADER_REPLY_MAC), auth.reply_mac(token, port, nonce, data)
        )
        (value,), _ = xmlrpc.client.loads(data)
        denied = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        denied.request("POST", "/RPC2", body=body, headers={"Content-Type": "text/xml"})
        status = denied.getresponse().status
        envelope = json.loads(value)
        result = {"envelope": envelope, "no_token": status, "proved": proved, "signed": signed}
        return {"ok": True, "result": result}
    finally:
        server.stop()


def _selector_probe(selectors):
    import FreeCAD
    import Part

    two = Part.makeCompound(
        [Part.makeBox(10, 10, 10), Part.makeBox(10, 10, 10, FreeCAD.Vector(10, 0, 0))]
    )
    cube = Part.makeBox(10, 10, 10)
    out = {}

    def attempt(name, fn):
        try:
            out[name] = fn()
        except selectors.SelectorError as error:
            out[name] = "error:" + error.reason

    face = selectors.resolve_face
    edge = selectors.resolve_edge
    attempt("top", lambda: face(cube, (0, 0, 1), (5, 5, 10)).CenterOfMass.z)
    attempt("top_far", lambda: face(cube, (0, 0, 1), (5, 5, 14)).CenterOfMass.z)
    attempt("wrong_normal", lambda: face(cube, (0, 0, 1), (5, 5, 0)).CenterOfMass.z)
    attempt("bottom", lambda: face(cube, (0, 0, -1), (5, 5, 0)).CenterOfMass.z)
    attempt("tilted_ok", lambda: face(cube, (0.02, 0, 1), (5, 5, 10)).CenterOfMass.z)
    attempt("ambiguous", lambda: face(two, (0, 0, 1), (10, 5, 10)).CenterOfMass.z)
    attempt("edge_dir", lambda: edge(cube, (0, 0, 5), (0, 0, 1), 1.0))
    attempt("edge_none", lambda: edge(cube, (5, 5, 5), None, 1.0))
    attempt("edge_corner_any", lambda: edge(cube, (0, 0, 0), None, 1.0))
    attempt("edge_wrong_dir", lambda: edge(cube, (0, 0, 5), (1, 0, 0), 1.0))
    return {"ok": True, "result": out}


def run_all_steps():
    with open(os.environ["SOLUS_LIVE_STEPS"], encoding="utf-8") as handle:
        steps = json.load(handle)
    _load_staged_package(os.environ["SOLUS_LIVE_ADDON"])
    protocol = importlib.import_module("solus_freecad_addon.protocol")
    service = importlib.import_module("solus_freecad_addon.service")
    rpc = importlib.import_module("solus_freecad_addon.rpc")
    selectors = importlib.import_module("solus_freecad_addon.selectors")
    table = service.build_methods(
        service.AddonInfo(freecad_version="live", gui=False, workspace_allowed=lambda _w: True)
    )
    results = []
    for step in steps:
        kind = step.get("method")
        if kind == "_http":
            results.append(_http_probe(rpc, table, step))
        elif kind == "_selectors":
            results.append(_selector_probe(selectors))
        else:
            results.append(_run_step(table, protocol, step))
    return {"steps": results}


try:
    payload = run_all_steps()
except BaseException:
    payload = {"fatal": traceback.format_exc()}
with open(os.environ["SOLUS_LIVE_OUT"], "w", encoding="utf-8") as handle:
    json.dump(payload, handle)
