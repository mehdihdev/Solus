"""The add-on's fixed `solus.*` method table (API doc section 4).

This table IS the add-on's vocabulary: twelve typed methods, no code execution, no macros, no
generic attribute access, no calls into other add-ons. Anything not listed here does not exist."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import args, documents, executor, fc, inspect, protocol, view
from .rpc import MethodSpec

READ_TIMEOUT_S = 15
STEP_TIMEOUT_S = 60
EXPORT_TIMEOUT_S = 60
VIEW_TIMEOUT_S = 30
BUILD_TIMEOUT_S = 120


@dataclass
class AddonInfo:
    """What `solus.hello` reports; captured once on the GUI thread at start. `workspace_allowed`
    says whether a method may work in a workspace root (`workspaces.RootGate.allows`)."""

    freecad_version: str
    gui: bool
    workspace_allowed: Callable[[object], bool]
    instance_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    busy: Callable[[], bool] = lambda: False


def _hello(info: AddonInfo, names: Callable[[], list[str]]) -> MethodSpec:
    def handler(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
        args.check_keys(params, ())
        return {
            "protocol_version": protocol.PROTOCOL_VERSION,
            "addon_version": protocol.ADDON_VERSION,
            "freecad_version": info.freecad_version,
            "gui": info.gui,
            "instance_id": info.instance_id,
            "methods": names(),
        }

    return MethodSpec(handler=handler, timeout_s=READ_TIMEOUT_S, on_gui=False)


def _status(info: AddonInfo) -> MethodSpec:
    def handler(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
        args.check_keys(params, ())
        active = fc.App.ActiveDocument
        return {
            "active_document": None if active is None else str(active.Name),
            "document_count": len(fc.App.listDocuments()),
            "busy": bool(info.busy()),
        }

    return MethodSpec(handler=handler, timeout_s=READ_TIMEOUT_S, on_gui=False)


def guard_workspace(spec: MethodSpec, allowed: Callable[[object], bool]) -> MethodSpec:
    """`spec`, refusing any call that names a workspace root the companion did not register."""
    inner = spec.handler

    def handler(params: dict[str, Any], deadline: protocol.Deadline) -> dict[str, Any]:
        if "workspace" not in params:
            return inner(params, deadline)
        workspace = params["workspace"]
        if not isinstance(workspace, str) or not os.path.isabs(workspace):
            raise protocol.AddonError(protocol.CODE_PATH_OUTSIDE)
        root = os.path.realpath(workspace)
        if not allowed(root):
            raise protocol.AddonError(protocol.CODE_PATH_OUTSIDE)
        # The method works in the canonical root that was checked, never the caller's string.
        return inner({**params, "workspace": root}, deadline)

    return MethodSpec(handler, spec.timeout_s, spec.on_gui)


def build_methods(info: AddonInfo) -> dict[str, MethodSpec]:
    """The complete method table, keyed by RPC method name."""
    table: dict[str, MethodSpec] = {
        "solus.status": _status(info),
        "solus.list_documents": MethodSpec(documents.list_documents, READ_TIMEOUT_S),
        "solus.fingerprint": MethodSpec(documents.document_fingerprint, READ_TIMEOUT_S),
        "solus.inspect_document": MethodSpec(inspect.inspect_document, READ_TIMEOUT_S),
        "solus.inspect_step": MethodSpec(inspect.inspect_step, STEP_TIMEOUT_S),
        "solus.measure": MethodSpec(inspect.measure, READ_TIMEOUT_S),
        "solus.check_clearance": MethodSpec(inspect.check_clearance, READ_TIMEOUT_S),
        "solus.export_document": MethodSpec(documents.export_document, EXPORT_TIMEOUT_S),
        "solus.get_view": MethodSpec(view.get_view, VIEW_TIMEOUT_S),
        "solus.build": MethodSpec(executor.build, BUILD_TIMEOUT_S),
        "solus.save_document": MethodSpec(documents.save_document, READ_TIMEOUT_S),
    }
    table = {name: guard_workspace(spec, info.workspace_allowed) for name, spec in table.items()}
    table["solus.hello"] = _hello(info, lambda: sorted(table))
    return table
