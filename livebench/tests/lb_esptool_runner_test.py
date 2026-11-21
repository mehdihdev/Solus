"""SOLUSDEV-326 P5-T16: the ESP32 flash runner, on fixtures only.

`fixtures/esptool/esptool` is a fake that records its argument list and replays an output and
an exit code. No real esptool runs and no port is opened: the port below is a name in an
argument list, never a node anything touches.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Final

import pytest
from livebench.deploy.flash import FlashError, FlashPhase, flash
from livebench.plugins import PLUGIN_MODULES
from livebench.plugins.arduino.arduino_flash import run_cli
from livebench.plugins.espressif.esptool_runner import EsptoolRunner

FAKE_ESPTOOL: Final = str(Path(__file__).parent / "fixtures" / "esptool" / "esptool")
ESP_PORT: Final = "/dev/serial/by-id/fixture-esp32"  # never opened: the fake only records it
ESP_PREFIX: Final = [
    FAKE_ESPTOOL,
    "--chip",
    "esp32",
    "--port",
    ESP_PORT,
    "--baud",
    "460800",
    "--before",
    "default_reset",
    "--after",
    "hard_reset",
]
ESP_KEEP: Final = ["--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep"]


@pytest.fixture
def esptool_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FAKE_ESPTOOL_STATE", str(tmp_path))
    return tmp_path


def _esp_artifact(state: Path) -> Path:
    artifact = state / "esp32_sensors.bin"
    artifact.write_bytes(b"\xe9" + b"\x00" * 1023)
    return artifact


def _esptool_calls(state: Path) -> list[list[str]]:
    log = state / "calls.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _esptool_runner(**changes: object) -> EsptoolRunner:
    values = {"binary": FAKE_ESPTOOL, "port": ESP_PORT, **changes}
    return EsptoolRunner(**values)  # type: ignore[arg-type]


async def test_a_flash_probes_writes_the_application_and_verifies(esptool_state: Path) -> None:
    artifact = _esp_artifact(esptool_state)
    seen: list[FlashPhase] = []

    result = await flash(
        "usb:A1B2C3D4E5",
        artifact,
        runner=_esptool_runner(),
        on_progress=lambda phase, _: seen.append(phase),
    )

    assert (result.ok, result.device_state, result.error) == (True, "flashed", None)
    assert result.artifact_sha256 == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert seen[-1] is FlashPhase.DONE
    assert _esptool_calls(esptool_state) == [
        [*ESP_PREFIX[1:], "chip_id"],
        [*ESP_PREFIX[1:], "write_flash", *ESP_KEEP, "0x10000", str(artifact)],
        [*ESP_PREFIX[1:], "verify_flash", "0x10000", str(artifact)],
    ]


@pytest.mark.parametrize(
    ("failing", "device_state", "ran"),
    [
        ("chip_id", "unchanged", ["chip_id"]),  # nothing answered: no write was attempted
        ("write_flash", "unknown", ["chip_id", "write_flash"]),
        ("verify_flash", "unknown", ["chip_id", "write_flash", "verify_flash"]),
    ],
)
async def test_a_failure_reports_where_it_left_the_chip(
    esptool_state: Path, failing: str, device_state: str, ran: list[str]
) -> None:
    leak = "A fatal error occurred: /home/someone/project could not be read"
    (esptool_state / "replay.json").write_text(json.dumps({failing: [2, leak]}))

    result = await flash("usb:A1B2C3D4E5", _esp_artifact(esptool_state), runner=_esptool_runner())

    assert (result.ok, result.device_state) == (False, device_state)
    commands = [next(arg for arg in call if arg in ran) for call in _esptool_calls(esptool_state)]
    assert commands == ran
    assert result.error is not None and "esptool exited 2" in result.error
    assert "arduino" not in result.error and "/home" not in result.error


def test_every_argument_list_is_pinned_and_writes_only_the_application() -> None:
    runner = _esptool_runner(chip="esp32s3", baud=115200, app_offset="0x20000")
    artifact, out = Path("/tmp/app.bin"), Path("/tmp/saved.bin")
    prefix = [
        FAKE_ESPTOOL,
        "--chip",
        "esp32s3",
        "--port",
        ESP_PORT,
        "--baud",
        "115200",
        *ESP_PREFIX[7:],
    ]
    lists = [
        runner.chip_id_argv(),
        runner.write_argv(artifact),
        runner.verify_argv(artifact),
        runner.read_argv(out, 262144),
    ]
    assert lists == [
        [*prefix, "chip_id"],
        [*prefix, "write_flash", *ESP_KEEP, "0x20000", "/tmp/app.bin"],
        [*prefix, "verify_flash", "0x20000", "/tmp/app.bin"],
        [*prefix, "read_flash", "0x20000", "262144", "/tmp/saved.bin"],
    ]
    for argv in lists:
        assert not {"erase_flash", "erase_region", "--force", "--erase-all", "-e"} & set(argv)
        assert not {"0x0", "0x1000", "0x8000"} & set(argv)
    # A relative artifact becomes absolute, so it can never be read as an option.
    assert Path(runner.write_argv(Path("-x.bin"))[-1]).is_absolute()


@pytest.mark.parametrize(
    "binary", [None, "", "esptool", "bin/esptool", "/nonexistent/esptool", __file__, "/usr/bin"]
)
def test_a_binary_that_is_not_an_absolute_existing_executable_is_refused(
    binary: str | None,
) -> None:
    with pytest.raises(FlashError):
        _esptool_runner(binary=binary)


@pytest.mark.parametrize(
    "bad",
    [
        {"app_offset": "0x0"},  # the whole chip
        {"app_offset": "0x1000"},  # the bootloader
        {"app_offset": "0x8000"},  # the partition table
        {"app_offset": "65536"},
        {"app_offset": "0x10000 --force"},
        {"app_offset": "0x10001"},  # not on a flash sector
        {"chip": "auto"},
        {"chip": "esp32 --force"},
        {"chip": "--force"},
        {"port": "ttyUSB0"},
        {"port": "--force"},
        {"port": ""},
        {"baud": 0},
        {"baud": -1},
        {"baud": True},
        {"baud": "115200"},
    ],
)
def test_a_value_that_could_widen_the_write_is_refused(bad: dict[str, object]) -> None:
    with pytest.raises(FlashError):
        _esptool_runner(**bad)


@pytest.mark.parametrize(("out", "size"), [("saved.bin", 4096), ("/tmp/saved.bin", 0)])
def test_a_read_needs_an_absolute_file_and_a_positive_size(out: str, size: int) -> None:
    with pytest.raises(FlashError):
        _esptool_runner().read_argv(Path(out), size)


async def test_the_saving_read_and_the_chip_id_run_through_the_supervisor(
    esptool_state: Path,
) -> None:
    runner = _esptool_runner()
    out = esptool_state / "saved.bin"
    assert b"Read 262144 bytes" in await run_cli(runner.read_argv(out, 262144), tool="esptool")
    assert b"Chip ID" in await run_cli(runner.chip_id_argv(), tool="esptool")
    assert [call[-1] for call in _esptool_calls(esptool_state)] == [str(out), "chip_id"]


async def test_the_supervisor_names_the_tool_it_ran() -> None:
    python = "/usr/bin/python3"
    with pytest.raises(FlashError, match="^esptool exited 3$"):
        await run_cli([python, "-c", "raise SystemExit(3)"], tool="esptool")
    with pytest.raises(FlashError, match="^esptool exceeded output limit$"):
        await run_cli([python, "-c", "print('x'*10000)"], tool="esptool", output_limit=100)
    with pytest.raises(FlashError, match="^esptool timed out"):
        await run_cli([python, "-c", "import time;time.sleep(10)"], tool="esptool", timeout=0.05)
    with pytest.raises(FlashError, match="^esptool binary must be"):
        await run_cli(["esptool"], tool="esptool")
    with pytest.raises(FlashError, match="^arduino-cli exited 3$"):  # callers are unchanged
        await run_cli([python, "-c", "raise SystemExit(3)"])


def test_nothing_registers_or_names_the_runner_outside_its_plugin() -> None:
    import livebench

    assert not [name for name in PLUGIN_MODULES if "espressif" in name]
    src = Path(livebench.__file__).resolve().parent
    packages = src.parents[2] / "packages"
    reaching = [
        str(path)
        for root in (src, packages / "api" / "src", packages / "companion" / "src")
        for path in root.rglob("*.py")
        if "espressif" not in path.parts
        and re.search(r"plugins\.espressif|esptool_runner|EsptoolRunner", path.read_text())
    ]
    assert reaching == []
