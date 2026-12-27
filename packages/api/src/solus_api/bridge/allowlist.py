"""The Solus-owned tool allowlist and the hello-inventory gate (ADR-031).

`allowlist.yaml` (one per fork under `integrations/mcp/<tool>/`) is the single
source of truth for which tools a companion may expose and which carry the
confirmation gate. Everything a companion ADVERTISES is untrusted input: the
tool namespace available to any SOL invocation is fixed cloud-side against this
allowlist, never by what a machine advertises. Failing entries are skipped with
a warning — one bad advertised tool never kills registration (same posture as
`discover_mcp_tools`).
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from solus_api.agent.tools.shapes import ToolDescriptor
from solus_api.agent.tools.untrusted import (
    SAFE_REMOTE_NAME,
    UNTRUSTED_TEXT_CAP,
    schema_oversized,
    unsafe_schema_reason,
)
from solus_api.bridge.frames import HelloData, HelloTool

logger = logging.getLogger("solus.bridge.allowlist")

# Fork/server names per integrations/mcp/README.md: no dots (the dot is the
# {server}.{tool} separator), 32 chars max.
SERVER_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
COMPOSED_NAME_MAX = 128
_ANY_OBJECT_RETURNS: dict[str, Any] = {"type": "object"}

#: Composed names whose companion implementation advertises `dry_run` and
#: answers it with the resolved plan instead of running it
#: (packages/companion/src/solus_companion/machine/server.py). Solus-owned, like
#: `requires_confirmation`.
_COMPLETE_PREVIEW_TOOLS: Final = frozenset(
    {
        "kicad.create_schematic",
        "kicad.add_symbol",
        "kicad.add_wire",
        "kicad.add_net_label",
        "kicad.mark_no_connect",
        "kicad.set_symbol_property",
        # SOLUSDEV-330: the board writes (ADR-040 amendment 2), planned exactly like the sheet's
        "kicad.sync_board_from_schematic",
        "kicad.set_board_outline",
        "kicad.place_footprints",
        "kicad.add_tracks",
        "kicad.add_zone",
        # SOLUSDEV-331 (ADR-045): FreeCAD's two writes are built from the add-on's own dry run:
        # the whole design plan, never argument rows.
        "freecad.build_design",
        "freecad.save_document",
        "code.git_commit",
        "code.git_push",
        "code.arduino_prepare",
        "code.arduino_compile",
        "code.arduino_upload",
        # SOLUSDEV-326 P5-C1: gated as the upload is, wherever the raw tool could park. SOL is
        # offered only its wrapper (agent/tools/board_flash.py::ChipReadTool).
        "code.arduino_read_chip",
        "isaac.start",
        "isaac.stop",
        "isaac.load_model",
        "isaac.set_joint_limits",
        "isaac.set_sensor_pose",
        "isaac.run_routine",
        # SOLUSDEV-322 P4-T2: the user's own stages (agent/tools/isaac_tools.py).
        "isaac.open_stage",
        "isaac.spawn_at",
        "isaac.control",
        "isaac.save_stage",
        # SOLUSDEV-322 P3-T4: the gazebo writers (agent/tools/gazebo_tools.py).
        "gazebo.open_world",
        "gazebo.spawn",
        "gazebo.set_joint_targets",
        "gazebo.control",
        "gazebo.run_routine",
        "gazebo.stop",
        "gazebo.save_world",
    }
)
_DRY_RUN_TOOLS: Final = _COMPLETE_PREVIEW_TOOLS | frozenset(
    {"machine.run_command", "machine.install_package", "machine.create_environment"}
)


#: Per-tool ceilings on what a bridge read returns to SOL (the default is
#: `prompt.TOOL_RESULT_CAP`). Code-owned like the sets above, never the yaml's: SOLUSDEV-331 found
#: inspect_step's recognised mounting features cut away by the default cap.
_RESULT_CAPS: Final = {
    "freecad.inspect_step": 16_000,
    "freecad.inspect_document": 16_000,
    # SOLUSDEV-341: up to 24 checks with their limits, plus what was left out.
    "kicad.simulate_circuit": 8_000,
}


def result_cap(composed_name: str) -> int | None:
    """The tool's own result ceiling, or None for the default."""
    return _RESULT_CAPS.get(composed_name)


def requires_complete_preview(composed_name: str) -> bool:
    """Solus-owned policy: argument-only approval cannot authorize these writes."""
    return composed_name in _COMPLETE_PREVIEW_TOOLS


def is_kicad_design_write(composed_name: str) -> bool:
    """A reviewed write to a KiCad schematic or board: it raises the turn's limits."""
    return composed_name in _COMPLETE_PREVIEW_TOOLS and composed_name.startswith("kicad.")


def supports_dry_run(composed_name: str) -> bool:
    """Whether `{server}.{tool}` may be previewed by re-issuing it with
    `dry_run: true`."""
    return composed_name in _DRY_RUN_TOOLS


class AllowedTool(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    requires_confirmation: bool = False
    reason: str | None = None  # required on destructive entries (README rule)
    # SOLUSDEV-250 security review M5: a tool that legitimately runs longer
    # than the registry's default dispatch bound (a pip install, a test run)
    # declares its own bound HERE, in the Solus-owned allowlist — never from
    # the fork's advertised schema. It must exceed the fork's own cap so the
    # cloud never reports TIMEOUT while the child keeps running.
    timeout_seconds: int | None = Field(default=None, ge=1, le=900)
    #: SOLUSDEV-252 S5: a failing call is filed into `.solus` Error logging
    #: automatically. Solus-authored here, never advertised by the companion.
    files_errors: bool = False
    #: The tool accepts `dry_run: true` and returns the resolved plan WITHOUT
    #: executing, so the consent card can show the argv/path that will really
    #: run (bridge/tool.py::BridgeTool). Overwritten from `_DRY_RUN_TOOLS` at
    #: load: it states what the IMPLEMENTATION accepts, so a yaml (or a fork)
    #: can never opt a tool into being called with an argument it does not
    #: advertise.
    supports_dry_run: bool = False
    #: SOLUSDEV-321 P5 (R102, R125): the tool answers with an image, or a PDF to rasterise,
    #: uploaded as this call's one artifact. Solus-authored here, never advertised by the
    #: companion. Such a tool is never offered to the model: `render_view` calls it and consumes
    #: its artifact through `bridge.service.consume_tool_image`, which checks the bytes.
    returns_image: bool = False
    #: SOLUSDEV-330: the tool answers with a 3D model (binary glTF) uploaded as this call's one
    #: artifact. Solus-authored, never offered to the model: the board model route calls it and
    #: reads its artifact through `bridge.service.consume_tool_model`, which checks the bytes.
    returns_model: bool = False
    #: SOLUSDEV-341 (ADR-049): the tool answers with a PDF of drawings uploaded as this call's one
    #: artifact. Solus-authored, never offered to the model: a design report calls it and reads the
    #: artifact through `bridge.service.consume_tool_document`, which checks the bytes.
    returns_document: bool = False

    @model_validator(mode="after")
    def _destructive_needs_reason(self) -> Self:
        if self.requires_confirmation and not self.reason:
            raise ValueError("a destructive (requires_confirmation) entry must carry a reason")
        return self


class ServerAllowlist(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    server: str
    #: A VENDOR-RUN MCP server on the customer's machine (CAD-02: Autodesk's
    #: Fusion server at 127.0.0.1:27182), rather than a vendored fork the
    #: companion launches. The cloud never dials it — the companion does — but
    #: the field must exist here: this model is `extra="forbid"`, so an
    #: allowlist carrying `url:` without it would fail validation and the whole
    #: server would register with ZERO tools, silently.
    url: str | None = None
    #: WHO starts this server. `companion` (the default) is a vendored fork the
    #: companion launches from `bin/launch`. `cloud` is a fork the API spawns
    #: itself — the companion must not try, and would only fail noisily (the
    #: brave fork needs Node, which the companion does not ship). `builtin` is a
    #: server the companion implements natively, so there is no launcher to find.
    #: Declared here because this file is the single source of truth for a
    #: server, and because both readers are `extra="forbid"`.
    launched_by: Literal["companion", "cloud", "builtin"] = "companion"
    #: WHO may call these tools. `model` (the default) registers them in the SOL
    #: agent's tool set. `internal` accepts them from the companion but leaves
    #: them out of every agent tool set: only Solus code dispatches them (the
    #: ADR-041 drive executor calls `drive.act`; the model never can).
    exposure: Literal["model", "internal"] = "model"
    tools: tuple[AllowedTool, ...] = ()


@dataclass(frozen=True)
class BridgeAllowlist:
    """Loaded allowlists: `servers[server_name][tool_name] -> AllowedTool`."""

    servers: dict[str, dict[str, AllowedTool]]
    internal: frozenset[str] = frozenset()

    def get(self, server: str, tool: str) -> AllowedTool | None:
        return self.servers.get(server, {}).get(tool)


def _load_one(path: Path) -> ServerAllowlist | None:
    try:
        parsed = ServerAllowlist.model_validate(yaml.safe_load(path.read_text()))
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        logger.error("bridge allowlist %s is invalid; skipping: %s", path, exc)
        return None
    if parsed.server != path.parent.name:
        logger.error(
            "bridge allowlist %s server %r does not match its directory; skipping",
            path,
            parsed.server,
        )
        return None
    if SERVER_NAME.fullmatch(parsed.server) is None:
        logger.error("bridge allowlist %s has an invalid server name; skipping", path)
        return None
    return parsed


def load_allowlist(root: Path) -> BridgeAllowlist:
    """Scan `<root>/*/allowlist.yaml` once at app start. These are Solus-owned
    repo files — a bad one is OUR bug, logged loudly and skipped so one broken
    fork cannot brick the API."""
    servers: dict[str, dict[str, AllowedTool]] = {}
    internal: set[str] = set()
    for path in sorted(root.glob("*/allowlist.yaml")):
        parsed = _load_one(path)
        if parsed is None:
            continue
        entries: dict[str, AllowedTool] = {}
        for tool in parsed.tools:
            if SAFE_REMOTE_NAME.fullmatch(tool.name) is None:
                logger.error(
                    "allowlist %s tool %.64r has an unsafe name; skipping", path, tool.name
                )
                continue
            if len(parsed.server) + 1 + len(tool.name) > COMPOSED_NAME_MAX:
                logger.error(
                    "allowlist %s tool %.64r composed name too long; skipping", path, tool.name
                )
                continue
            entries[tool.name] = tool.model_copy(
                update={"supports_dry_run": supports_dry_run(f"{parsed.server}.{tool.name}")}
            )
        servers[parsed.server] = entries
        if parsed.exposure == "internal":
            internal.add(parsed.server)
    if not servers:
        # A wrong root and a correct-but-empty one used to look identical: every
        # bridge tool would then be rejected as un-allowlisted, with no clue why.
        logger.warning("no bridge allowlists found under %s — is the root correct?", root)
    return BridgeAllowlist(servers=servers, internal=frozenset(internal))


@dataclass(frozen=True)
class BridgeToolSpec:
    """One companion-advertised tool that survived the cloud-side gate."""

    server: str
    remote_name: str
    descriptor: ToolDescriptor
    #: From the allowlist's `exposure` — never from the advertisement.
    internal: bool = False
    #: From the allowlist entry (`AllowedTool.returns_image`): only such a tool's artifact is ever
    #: consumed as an image, and the runtime never offers it to the model.
    returns_image: bool = False
    #: From `AllowedTool.returns_model`: only such a tool's artifact is ever read as a 3D model.
    returns_model: bool = False
    #: From `AllowedTool.returns_document`: only such a tool's artifact is ever read as drawings.
    returns_document: bool = False


def _skip_advertised(server: str, name: str, reason: str) -> None:
    # %.64r bounds the companion-authored name inside our own log lines.
    logger.warning("bridge server %.64r tool %.64r %s; skipping", server, name, reason)


def _gate_tool(server: str, tool: HelloTool, allowed: AllowedTool | None) -> str | None:
    """Why an advertised tool is rejected, or None if it passes."""
    if SAFE_REMOTE_NAME.fullmatch(tool.name) is None:
        return "has an unsafe name"
    if allowed is None:
        return "is not allowlisted"
    if len(server) + 1 + len(tool.name) > COMPOSED_NAME_MAX:
        return "composed name too long"
    if tool.output_schema is not None and schema_oversized(tool.output_schema):
        return "advertises an oversized schema"
    return unsafe_schema_reason(tool.input_schema)


def validate_inventory(hello: HelloData, allowlist: BridgeAllowlist) -> tuple[BridgeToolSpec, ...]:
    """Gate a companion's advertised inventory into descriptors (contract §2 /
    ADR-031). `requires_confirmation` comes ONLY from the allowlist."""
    specs: list[BridgeToolSpec] = []
    seen: set[str] = set()
    for advertised in hello.servers:
        if SERVER_NAME.fullmatch(advertised.server) is None:
            _skip_advertised(advertised.server, "", "has an invalid server name")
            continue
        for tool in advertised.tools:
            if f"{advertised.server}.{tool.name}" in seen:
                # SEC-M4: a duplicate advertised name would blow up
                # ToolRegistry.register downstream — first wins, rest dropped.
                _skip_advertised(advertised.server, tool.name, "is a duplicate advertisement")
                continue
            allowed = allowlist.get(advertised.server, tool.name)
            reason = _gate_tool(advertised.server, tool, allowed)
            if reason is not None:
                _skip_advertised(advertised.server, tool.name, reason)
                continue
            assert allowed is not None  # _gate_tool returned None ⇒ allowlisted
            seen.add(f"{advertised.server}.{tool.name}")
            descriptor = ToolDescriptor(
                name=f"{advertised.server}.{tool.name}",
                description=tool.description[:UNTRUSTED_TEXT_CAP],
                # SOLX-01 SEC-C1/H1: the advertised `description` above is
                # UNTRUSTED fork text — fenced in prompts, refused on consent
                # cards. For the consent card we use OUR words: the Solus-written
                # allowlist `reason` is mandatory on every destructive entry and
                # is reviewed with the fork, so it is what a human reads when
                # approving.
                description_trusted=False,
                consent_summary=allowed.reason,
                params=tool.input_schema,
                returns=(
                    tool.output_schema if tool.output_schema is not None else _ANY_OBJECT_RETURNS
                ),
                timeout_seconds=allowed.timeout_seconds,  # None: the registry default
                requires_confirmation=allowed.requires_confirmation,
                files_errors=allowed.files_errors,
                result_cap=result_cap(f"{advertised.server}.{tool.name}"),
            )
            specs.append(
                BridgeToolSpec(
                    server=advertised.server,
                    remote_name=tool.name,
                    descriptor=descriptor,
                    internal=advertised.server in allowlist.internal,
                    returns_image=allowed.returns_image,
                    returns_model=allowed.returns_model,
                    returns_document=allowed.returns_document,
                )
            )
    return tuple(specs)
