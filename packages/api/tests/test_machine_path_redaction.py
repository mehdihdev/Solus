"""Exact requested machine paths survive display filtering without a global exemption."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from solus_api.agent.tools.shapes import ToolResult
from solus_api.agent.tools.untrusted import REDACTED, redact_value
from solus_api.bridge.registry import BridgeSession
from solus_api.bridge.service import dispatch, fail_inflight, ingest_result

PATH = "verified-divider-product/uno_fsr_divider.kicad_pro"


def _v(result: ToolResult) -> Any:
    assert result.value is not None
    return result.value


def make_session() -> tuple[BridgeSession, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    async def send(frame: str) -> None:
        sent.append(json.loads(frame))

    async def close(code: int) -> None:
        pass

    session = BridgeSession(
        session_id=uuid4().hex,
        user_id=uuid4(),
        team_id=uuid4(),
        project_id=uuid4(),
        companion_instance_id="i",
        companion_version="1",
        protocol_version=1,
        connected_at=datetime.now(UTC),
        token_exp=datetime.now(UTC),
        inventory=(),
        send=send,
        close=close,
        max_inflight=8,
    )
    return session, sent


async def start(
    session: BridgeSession,
    sent: list[dict[str, Any]],
    tool: str = "machine.write_file",
    path: str = PATH,
    key: str = "path",
) -> tuple["asyncio.Task[ToolResult]", str]:
    task = asyncio.create_task(
        dispatch(
            session, tool, {key: path, "content": "{}\n", "dry_run": True}, call_cap_bytes=10000
        )
    )
    while not sent:
        await asyncio.sleep(0)
    return task, sent[-1]["data"]["call_id"]


async def test_exact_requested_path_preserved_with_secret_keys_still_masked() -> None:
    session, sent = make_session()
    task, call_id = await start(session, sent)
    ingest_result(
        session,
        ToolResult.success(
            call_id, {"preview": [{"label": "File", "before": None, "after": PATH}], "token": PATH}
        ),
    )
    result = await task
    assert _v(result)["preview"][0]["after"] == PATH
    assert _v(result)["token"] == REDACTED
    assert not session.write_paths
    assert redact_value(PATH) == REDACTED


@pytest.mark.parametrize("tool", ["code.run", "kicad.add_symbol", "unknown.read_file"])
async def test_other_tools_have_no_path_exemption(tool: str) -> None:
    session, sent = make_session()
    task, call_id = await start(session, sent, tool)
    ingest_result(session, ToolResult.success(call_id, {"path": PATH}))
    assert _v(await task)["path"] == REDACTED


async def test_different_path_and_entropic_component_remain_masked() -> None:
    session, sent = make_session()
    path = "folder/abcdefghijklmnopqrstuvwxyz0123456789ABCD.txt"
    task, call_id = await start(session, sent, path=path)
    ingest_result(session, ToolResult.success(call_id, {"path": path, "unrelated": PATH}))
    assert _v(await task) == {"path": REDACTED, "unrelated": REDACTED}


async def test_foreign_session_cannot_use_context_and_cancel_cleans_up() -> None:
    session, sent = make_session()
    foreign, _ = make_session()
    task, call_id = await start(session, sent)
    future = asyncio.get_running_loop().create_future()
    foreign.inflight[call_id] = future
    ingest_result(foreign, ToolResult.success(call_id, {"path": PATH}))
    assert _v(await future)["path"] == REDACTED
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not session.write_paths


async def test_disconnect_cleans_context() -> None:
    session, sent = make_session()
    task, _ = await start(session, sent)
    fail_inflight(session, "disconnected")
    assert not session.write_paths
    with pytest.raises(Exception, match="disconnected"):
        await task


@pytest.mark.parametrize(
    "path",
    [
        "../folder/file.txt",
        "/folder/file.txt",
        "folder//file.txt",
        "folder/./file.txt",
        "https://example.com/file.txt",
        "folder/api_key.txt",
        "folder/credentials.json",
        "folder/base64+payload=",
        "folder/back\\slash",
        "folder/line\nbreak",
        "folder/ trailing",
        "folder/" + "x" * 401,
        "single.txt",
        "folder/abcdefghijklmnopqrstuvwxyz0123456789ABCD.txt",
    ],
)
def test_display_validator_refuses_unsafe_or_secret_context(path: str) -> None:
    from solus_api.agent.tools.untrusted import safe_relative_display_path

    assert safe_relative_display_path(path) is None


async def test_real_native_preview_passes_complete_cloud_wrapper(tmp_path: Path) -> None:
    from solus_api.agent.tools.machine_writes import MachineWriteTool
    from solus_api.agent.tools.shapes import ToolDescriptor
    from solus_companion.machine.file_write import preview

    (tmp_path / "verified-divider-product").mkdir()
    args: dict[str, Any] = {"path": PATH, "content": "{}\n", "create_dirs": False}
    plan = preview(tmp_path, **args)
    session, _ = make_session()

    async def send(frame: str) -> None:
        call = json.loads(frame)["data"]
        ingest_result(session, ToolResult.success(call["call_id"], plan))

    session.send = send

    class Raw:
        descriptor = ToolDescriptor(
            name="machine.write_file",
            description="write",
            params={"type": "object"},
            returns={"type": "object"},
        )

        async def invoke(self, args: dict[str, Any]) -> Any:
            result = await dispatch(session, "machine.write_file", args, call_cap_bytes=10000)
            return result.value

    rows = await MachineWriteTool(Raw()).preview(args)
    assert rows[0]["after"] == PATH and rows[-1]["after"] == "{}\n"
    assert not (tmp_path / PATH).exists()


async def test_path_context_uses_sent_argument_snapshot_not_mutable_caller_dict() -> None:
    session, sent = make_session()
    session.slots = asyncio.Semaphore(0)
    args = {"path": PATH, "content": "{}\n", "dry_run": True}
    task = asyncio.create_task(dispatch(session, "machine.write_file", args, call_cap_bytes=10000))
    while session.entered == 0:
        await asyncio.sleep(0)
    args["path"] = "another-folder/completely_different_file.kicad_pro"
    session.slots.release()
    while not sent:
        await asyncio.sleep(0)
    call = sent[0]["data"]
    assert call["args"]["path"] == PATH
    ingest_result(session, ToolResult.success(call["call_id"], {"path": PATH}))
    assert _v(await task)["path"] == PATH


@pytest.mark.parametrize(
    "tool,key",
    [
        ("machine.read_file", "path"),
        ("kicad.create_schematic", "schematic_path"),
        ("kicad.get_schematic_geometry", "schematic_path"),
    ],
)
async def test_supported_call_bound_paths_survive_bridge_and_preview(tool: str, key: str) -> None:
    from types import SimpleNamespace

    from solus_api.agent.confirmations import _build_preview

    session, sent = make_session()
    task, call_id = await start(session, sent, tool, key=key)
    ingest_result(session, ToolResult.success(call_id, {"path": PATH}))
    assert _v(await task)["path"] == PATH
    rows = await _build_preview(SimpleNamespace(descriptor=SimpleNamespace(name=tool)), {key: PATH})
    assert rows[0]["after"] == PATH


def test_text_path_context_is_exact_and_secret_assignments_win() -> None:
    from solus_api.agent.tools.untrusted import redact_text

    allowed = frozenset({PATH})
    assert redact_text(f"Path: '{PATH}'", allowed_paths=allowed) == f"Path: '{PATH}'"
    assert PATH not in redact_text(f"api_key={PATH}", allowed_paths=allowed)
    assert PATH not in redact_text(PATH + "-extra", allowed_paths=allowed)
    assert redact_text(PATH) == REDACTED


@pytest.mark.parametrize(
    "tool,key", [("machine.read_file", "path"), ("kicad.add_symbol", "schematic_path")]
)
async def test_preview_rows_preserve_only_exact_path_and_mask_sensitive_arguments(
    tool: str, key: str
) -> None:
    from types import SimpleNamespace

    from solus_api.agent.confirmations import _build_preview

    async def preview(args: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"label": "File", "before": None, "after": PATH},
            {"label": "Unrelated", "before": None, "after": PATH + "-different"},
            {"label": "Content", "before": None, "after": "password=" + PATH},
        ]

    descriptor = SimpleNamespace(name=tool)
    rows = await _build_preview(
        SimpleNamespace(descriptor=descriptor, preview=preview), {key: PATH}
    )
    assert rows[0]["after"] == PATH
    assert PATH not in rows[1]["after"]
    assert PATH not in rows[2]["after"]
    fallback = await _build_preview(
        SimpleNamespace(descriptor=descriptor), {key: PATH, "password": PATH}
    )
    assert next(row for row in fallback if row["label"] == "password")["after"] == REDACTED


def test_call_display_context_requires_known_tool_correct_key_and_safe_path() -> None:
    from solus_api.agent.tools.untrusted import call_display_paths

    assert call_display_paths("unknown.tool", {"schematic_path": PATH}) == frozenset()
    assert call_display_paths("kicad.add_symbol", {"path": PATH}) == frozenset()
    for path in ["../" + PATH, "credentials/" + PATH, "x/abcdefghijklmnopqrstuvwxyz0123456789ABCD"]:
        assert call_display_paths("kicad.add_symbol", {"schematic_path": path}) == frozenset()


def test_exact_demo_schematic_filename_survives_without_global_exemption() -> None:
    from solus_api.agent.tools.untrusted import call_display_paths, redact_text

    path = "hardware/proposed_dual_fsr_pullup_wiring.kicad_sch"
    allowed = call_display_paths("kicad.add_symbol", {"schematic_path": path})
    assert allowed == frozenset({path})
    assert redact_text(path, allowed_paths=allowed) == path
    assert redact_text(path) == REDACTED
    assert redact_value({"password": path}, allowed_paths=allowed) == {"password": REDACTED}


@pytest.mark.parametrize(
    "basename",
    [
        "abcdefghijklmnopqrstuvwxyz_abcdefghijklmnopqr_abcdefgh.kicad_sch",
        "abCdefghIjk_lmnOpqrStuv_wxYz012345.kicad_sch",
        "abc1234567_def7890123_ghi3456789.kicad_sch",
        "private_key_material.kicad_sch",
        "proposed_dual_fsr_pullup_wiring.kicad_document",
    ],
)
def test_secretlike_basenames_do_not_gain_display_exemption(basename: str) -> None:
    from solus_api.agent.tools.untrusted import safe_relative_display_path

    assert safe_relative_display_path("hardware/" + basename) is None


def test_final_model_boundary_preserves_exact_call_path_only() -> None:
    from solus_api.agent.prompt import contain_result
    from solus_api.agent.tools.shapes import ToolCall

    path = "hardware/proposed_dual_fsr_pullup_wiring.kicad_sch"
    call = ToolCall(tool="kicad.get_schematic_geometry", args={"schematic_path": path})
    result = ToolResult.success(call.call_id, {"path": path, "token": path, "other": PATH})
    payload = json.loads(contain_result(call, result).content)
    assert payload["value"] == {"path": path, "token": REDACTED, "other": REDACTED}


def test_board_tools_show_their_board_path() -> None:
    from solus_api.agent.tools.untrusted import call_display_paths

    board = "camera-adapter/camera-adapter.kicad_pcb"
    for tool in (
        "kicad.sync_board_from_schematic",
        "kicad.set_board_outline",
        "kicad.place_footprints",
        "kicad.add_tracks",
        "kicad.add_zone",
        "kicad.check_board_drc",
        "kicad.get_board_geometry",
    ):
        assert call_display_paths(tool, {"board_path": board}) == frozenset({board})
    assert call_display_paths("kicad.add_tracks", {"schematic_path": board}) == frozenset()
    assert call_display_paths("kicad.add_wire", {"board_path": board}) == frozenset()
