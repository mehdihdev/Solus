"""`check_board_drc`: kicad-cli's design-rule check on a private copy, bounded and honest.

The board (and, for schematic parity, its project and schematic) are read no-follow into a private
directory outside the workspace; zones are refilled on the copy only. An unavailable or failing
check is degraded with a stable reason and never counts as passing.
"""

import json
import math
import os
from typing import Any

from solus.development.board_snapshot import (
    private_directory,
    project_files,
    run_cli,
    usable_cli,
    write_snapshot,
)
from solus.development.commit import read_board
from solus.development.common import text, workspace
from solus.development.models import DevelopmentError, fingerprint
from solus.development.models import board_path as valid_board_path
from solus.export_files import read_regular_at

MAX_REPORT_BYTES = 8 * 1024 * 1024
MAX_LISTED = 50
DRC_TIMEOUT_S = 90
_SEVERITIES = ("error", "warning", "exclusion")


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise DevelopmentError("invalid_drc_report")
    return value


def _item(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or not isinstance(item.get("pos"), dict):
        raise DevelopmentError("invalid_drc_report")
    position = item["pos"]
    for axis in ("x", "y"):
        number = position.get(axis)
        if (
            isinstance(number, bool)
            or not isinstance(number, int | float)
            or not math.isfinite(number)
        ):
            raise DevelopmentError("invalid_drc_report")
    return {
        "description": text(item.get("description"), 400),
        "x_mm": position["x"],
        "y_mm": position["y"],
    }


def _violations(section: Any) -> list[dict[str, Any]]:
    result = []
    for entry in _list(section):
        if not isinstance(entry, dict) or entry.get("severity") not in _SEVERITIES:
            raise DevelopmentError("invalid_drc_report")
        result.append(
            {
                "severity": entry["severity"],
                "type": text(entry.get("type", "unknown"), 80),
                "description": text(entry.get("description"), 400),
                "items": [_item(item) for item in _list(entry.get("items"))],
            }
        )
    return result


def _ignored(raw: Any) -> list[dict[str, str]]:
    """The rules this project switched off, as KiCad names them."""
    checks = [check for check in _list(raw) if isinstance(check, dict)]
    return [
        {"key": text(check.get("key"), 120), "description": text(check.get("description"), 400)}
        for check in checks
    ]


def _unchecked(digest: str, reason: str) -> dict[str, Any]:
    return {
        "checked": False,
        "passed": None,
        "fingerprint": digest,
        "errors": None,
        "warnings": None,
        "unconnected": None,
        "parity_violations": None,
        "schematic_parity_checked": False,
        "violations": [],
        "violations_truncated": False,
        "degraded": True,
        "reason": reason,
    }


def _summary(body: Any, digest: str, parity: bool) -> dict[str, Any]:
    if not isinstance(body, dict) or body.get("coordinate_units") != "mm":
        raise DevelopmentError("invalid_drc_report")
    violations = _violations(body.get("violations"))
    unconnected = _violations(body.get("unconnected_items"))
    mismatches = _violations(body.get("schematic_parity", []))
    errors = sum(v["severity"] == "error" for v in violations)
    warnings = sum(v["severity"] == "warning" for v in violations)
    everything = violations + unconnected + mismatches
    return {
        "checked": True,
        "passed": not (errors or warnings or unconnected or mismatches),
        "fingerprint": digest,
        "errors": errors,
        "warnings": warnings,
        "unconnected": len(unconnected),
        "parity_violations": len(mismatches),
        "schematic_parity_checked": parity,
        "violations": everything[:MAX_LISTED],
        "violations_truncated": len(everything) > MAX_LISTED,
        "ignored_checks": _ignored(body.get("ignored_checks", [])),
        "degraded": False,
        "reason": None,
    }


def _run(cli: str, files: dict[str, bytes], relative: str, parity: bool) -> bytes | None:
    with private_directory() as directory:
        write_snapshot(directory, files)
        report = directory / "drc-report.json"
        argv = ["pcb", "drc", "--format", "json", "--units", "mm", "--severity-all"]
        argv += ["--refill-zones"] + (["--schematic-parity"] if parity else [])
        argv += ["--output", str(report), str(directory / relative)]
        if not run_cli(cli, argv, DRC_TIMEOUT_S):
            return None
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return read_regular_at(descriptor, report.name, MAX_REPORT_BYTES)
        except (OSError, DevelopmentError):
            return None
        finally:
            os.close(descriptor)


def check_board_drc(board_path: str) -> dict[str, Any]:
    relative = valid_board_path(board_path)
    files = project_files(relative, schematic=True)
    digest = fingerprint(files[relative])
    cli = usable_cli()
    if cli is None:
        return _unchecked(digest, "cli_unavailable")
    parity = relative.removesuffix(".kicad_pcb") + ".kicad_sch" in files
    raw = _run(cli, files, relative, parity)
    if raw is None:
        return _unchecked(digest, "cli_failed")
    if read_board(workspace().resolve(), relative) != files[relative]:
        return _unchecked(digest, "stale_plan")
    try:
        return _summary(json.loads(raw), digest, parity)
    except (ValueError, DevelopmentError):
        return _unchecked(digest, "cli_failed")
