"""ADR-046 item 6 (amended 2026-12-04): SOL may dry-run a design plan itself, with no card.

`design.dry_run` is a Solus-authored read tool. It forwards the plan to the CAD tool's build with
`dry_run` forced true by Solus code (the model cannot turn it off), and returns only the dry run's
checks, so SOL can fix interference or loose sketches before the real build parks the one card.
Live finding: a parked card showed 1,154 mm^3 of interference that SOL never saw.
"""

from typing import Any

import pytest
from solus_api.agent.tools.design_dry_run import build_design_dry_run_tool, design_dry_run_for
from solus_api.agent.tools.shapes import ToolDescriptor, ToolErrorCode
from solus_api.agent.tools.tool import ToolException

BUILD_PARAMS = {
    "type": "object",
    "properties": {
        "plan": {"type": "object"},
        "expected_fingerprint": {"type": "string"},
        "expected_absent": {"type": "boolean"},
        "dry_run": {"type": "boolean"},
    },
    "required": ["plan"],
    "additionalProperties": False,
}

DRY = {
    "dry_run": True,
    "plan_fingerprint": "a:b:c:d",
    "document": {"name": "Mount", "exists": False, "fingerprint": None},
    "rows": [
        {"n": 1, "kind": "result", "text": "Interference: 1 pair (Body / Body001, 1154 mm^3)"}
    ],
    "preview": [{"label": "Check", "before": None, "after": "Interference: 1 pair"}],
    "metrics": {"interference": {"count": 1, "pairs": []}},
    "warnings": ["interference"],
}


class FakeBuild:
    def __init__(self, reply: dict[str, Any] | Exception, name: str = "freecad.build_design"):
        self.descriptor = ToolDescriptor(
            name=name,
            description="d",
            params=BUILD_PARAMS,
            returns={"type": "object"},
            requires_confirmation=True,
        )
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(dict(args))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def test_the_tool_is_an_ungated_read_whose_schema_cannot_turn_dry_run_off() -> None:
    tool = build_design_dry_run_tool(FakeBuild(DRY))

    assert tool.descriptor.name == "design.dry_run"
    assert tool.descriptor.requires_confirmation is False
    assert tool.descriptor.description_trusted is True
    assert "dry_run" not in tool.descriptor.params["properties"]
    assert tool.descriptor.params["additionalProperties"] is False
    assert tool.descriptor.params["required"] == ["plan"]


async def test_the_build_always_runs_as_a_dry_run_and_only_checks_come_back() -> None:
    build = FakeBuild({**DRY, "secret_extra": "x"})
    tool = build_design_dry_run_tool(build)

    out = await tool.invoke({"plan": {"ops": []}, "expected_absent": True, "dry_run": False})

    assert build.calls == [{"plan": {"ops": []}, "expected_absent": True, "dry_run": True}]
    assert set(out) == {
        "plan_fingerprint",
        "document",
        "rows",
        "metrics",
        "warnings",
        "fit",
        "next",
    }
    assert out["rows"] == DRY["rows"] and out["warnings"] == ["interference"]
    assert "build_design" in out["next"]


async def test_a_reply_that_is_not_a_dry_run_is_refused_never_passed_on() -> None:
    tool = build_design_dry_run_tool(FakeBuild({**DRY, "dry_run": False}))

    with pytest.raises(ToolException) as raised:
        await tool.invoke({"plan": {"ops": []}, "expected_absent": True})

    assert raised.value.code is ToolErrorCode.TOOL_ERROR


async def test_a_refused_plan_reaches_sol_with_its_reason() -> None:
    refusal = ToolException(
        "The plan failed validation. Fix: $.ops[0].op: unknown_op", code=ToolErrorCode.INVALID_ARGS
    )
    tool = build_design_dry_run_tool(FakeBuild(refusal))

    with pytest.raises(ToolException) as raised:
        await tool.invoke({"plan": {"ops": []}, "expected_absent": True})

    assert raised.value.code is ToolErrorCode.INVALID_ARGS
    assert "unknown_op" in raised.value.message


def test_it_exists_only_when_the_design_build_tool_is_live() -> None:
    assert design_dry_run_for([FakeBuild(DRY, name="kicad.add_zone")]) is None
    found = design_dry_run_for([FakeBuild(DRY, name="kicad.add_zone"), FakeBuild(DRY)])
    assert found is not None and found.descriptor.name == "design.dry_run"


def _registry_names(tools: list[str]) -> dict[str, bool]:
    """name -> requires_confirmation, for a SOL registry over a live FreeCAD bridge session that
    advertises `tools` under the REAL freecad allowlist."""
    import uuid
    from datetime import UTC, datetime
    from pathlib import Path

    from solus_api.agent.runtime import build_sol_registry
    from solus_api.bridge.allowlist import load_allowlist, validate_inventory
    from solus_api.bridge.frames import HelloData
    from solus_api.bridge.registry import BridgeSession, InMemoryBridgeSessionRegistry
    from sqlalchemy.ext.asyncio import async_sessionmaker

    hello = HelloData.model_validate(
        {
            "protocol_version": 1,
            "companion_version": "0.1.0",
            "companion_instance_id": "i-1",
            "servers": [
                {
                    "server": "freecad",
                    "tools": [
                        {"name": n, "description": "d", "input_schema": BUILD_PARAMS} for n in tools
                    ],
                }
            ],
        }
    )
    root = Path(__file__).resolve().parents[3] / "integrations" / "mcp"
    specs = validate_inventory(hello, load_allowlist(root))
    scope = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())

    async def _noop(_x: Any) -> None:
        return None

    sessions = InMemoryBridgeSessionRegistry()
    sessions.bind(
        BridgeSession(
            session_id=uuid.uuid4().hex,
            user_id=scope[0],
            team_id=scope[1],
            project_id=scope[2],
            companion_instance_id="i-1",
            companion_version="0.1.0",
            protocol_version=1,
            connected_at=datetime.now(UTC),
            token_exp=datetime.now(UTC),
            inventory=specs,
            send=_noop,
            close=_noop,
            max_inflight=8,
        )
    )
    registry = build_sol_registry(
        async_sessionmaker(), scope[2], bridge=sessions, user_id=scope[0], team_id=scope[1]
    )
    return {d.name: d.requires_confirmation for d in registry.list()}


def test_the_sol_registry_offers_the_dry_run_beside_the_still_gated_build() -> None:
    names = _registry_names(["build_design", "get_status"])

    assert names["design.dry_run"] is False
    assert names["freecad.build_design"] is True  # the real build still parks the one card


def test_no_dry_run_tool_without_the_build_tool() -> None:
    assert "design.dry_run" not in _registry_names(["get_status"])


# SOLUSDEV-331 (docs/api/onshape-design.md section 2): `cad` picks between live design tools.

ONSHAPE_PARAMS = {
    "type": "object",
    "properties": {
        "document_id": {"type": "string"},
        "workspace_id": {"type": "string"},
        "element_id": {"type": "string"},
        "plan": {"type": "object"},
        "expected_microversion": {"type": "string"},
        "dry_run": {"type": "boolean"},
    },
    "required": ["document_id", "workspace_id", "element_id", "plan"],
    "additionalProperties": False,
}


def _onshape(reply: dict[str, Any] | Exception = DRY) -> FakeBuild:
    build = FakeBuild(reply, name="onshape.build_design")
    build.descriptor = ToolDescriptor(
        name="onshape.build_design",
        description="d",
        params=ONSHAPE_PARAMS,
        returns={"type": "object"},
        requires_confirmation=True,
    )
    return build


def test_one_live_tool_advertises_cad_as_just_that_tool() -> None:
    tool = design_dry_run_for([_onshape()])

    assert tool is not None
    props = tool.descriptor.params["properties"]
    assert props["cad"]["enum"] == ["onshape"]
    assert "dry_run" not in props and "document_id" in props
    assert tool.descriptor.params["required"] == [
        "document_id",
        "workspace_id",
        "element_id",
        "plan",
    ]


async def test_with_one_live_tool_cad_may_be_omitted() -> None:
    build = _onshape()
    tool = design_dry_run_for([build])
    assert tool is not None

    out = await tool.invoke(
        {"document_id": "d", "workspace_id": "w", "element_id": "e", "plan": {}, "dry_run": False}
    )

    assert build.calls == [
        {"document_id": "d", "workspace_id": "w", "element_id": "e", "plan": {}, "dry_run": True}
    ]
    assert "onshape.build_design" in out["next"]


def test_two_live_tools_merge_their_fields_and_require_only_the_shared_ones() -> None:
    tool = design_dry_run_for([FakeBuild(DRY), _onshape()])
    assert tool is not None

    params = tool.descriptor.params
    assert params["properties"]["cad"]["enum"] == ["freecad", "onshape"]
    assert {"expected_absent", "document_id", "plan"} <= set(params["properties"])
    assert params["required"] == ["plan"]
    assert params["additionalProperties"] is False


async def test_two_live_tools_and_no_cad_is_cad_required() -> None:
    freecad, onshape = FakeBuild(DRY), _onshape()
    tool = design_dry_run_for([freecad, onshape])
    assert tool is not None

    with pytest.raises(ToolException) as raised:
        await tool.invoke({"plan": {}})

    assert raised.value.code is ToolErrorCode.INVALID_ARGS
    assert "cad_required" in raised.value.message
    assert freecad.calls == [] and onshape.calls == []


async def test_cad_routes_to_that_tool_with_only_its_own_fields() -> None:
    freecad, onshape = FakeBuild(DRY), _onshape()
    tool = design_dry_run_for([freecad, onshape])
    assert tool is not None

    await tool.invoke(
        {"cad": "freecad", "plan": {}, "expected_absent": True, "document_id": "stray"}
    )

    assert onshape.calls == []
    assert freecad.calls == [{"plan": {}, "expected_absent": True, "dry_run": True}]


async def test_a_cad_that_is_not_live_is_refused() -> None:
    build = FakeBuild(DRY)
    tool = design_dry_run_for([build])
    assert tool is not None

    with pytest.raises(ToolException) as raised:
        await tool.invoke({"cad": "onshape", "plan": {}})

    assert raised.value.code is ToolErrorCode.INVALID_ARGS
    assert build.calls == []


# --- ADR-041 amendment (2026-12-06): a checked plan may be driven in Onshape's UI -------------


async def test_a_dry_run_reports_the_plan_it_checked_with_its_warnings() -> None:
    from onshape_design_twin import mount_plan

    plan, _ = mount_plan()
    checked: list[tuple[Any, list[str]]] = []
    tool = build_design_dry_run_tool(FakeBuild(DRY), on_checked=lambda p, w: checked.append((p, w)))

    await tool.invoke({"plan": plan.to_dict()})

    assert checked == [(plan, ["interference"])]


async def test_a_failed_dry_run_reports_nothing() -> None:
    from onshape_design_twin import mount_plan

    plan, _ = mount_plan()
    checked: list[Any] = []
    refused = ToolException("bad plan", code=ToolErrorCode.INVALID_ARGS)
    tool = build_design_dry_run_tool(FakeBuild(refused), on_checked=lambda p, w: checked.append(p))

    with pytest.raises(ToolException):
        await tool.invoke({"plan": plan.to_dict()})

    assert checked == []


FIT = {"bodies": [{"body": "plate", "contacts": [], "warnings": []}], "warnings": []}


async def test_a_design_that_does_not_fit_is_told_to_fix_it_not_to_build() -> None:
    # SOLUSDEV-332: SOL built plates whose screw holes met solid material; the dry run says so
    # first, with the fit up front (results are read through a size cap).
    reply = {**DRY, "metrics": {**DRY["metrics"], "fit": FIT}, "warnings": ["hole_blocked:plate"]}
    tool = build_design_dry_run_tool(FakeBuild(reply))

    out = await tool.invoke({"plan": {"ops": []}, "expected_absent": True})

    assert list(out)[:4] == ["warnings", "next", "plan_fingerprint", "fit"]
    assert out["fit"] == FIT and "fit" not in out["metrics"]
    assert "does not fit" in out["next"] and "Do not call" in out["next"]


async def test_a_fitting_design_is_told_to_build() -> None:
    reply = {**DRY, "metrics": {"fit": FIT}, "warnings": ["not_touching:cap"]}
    out = await build_design_dry_run_tool(FakeBuild(reply)).invoke({"plan": {"ops": []}})

    assert out["next"].startswith("If the checks pass, call freecad.build_design")
