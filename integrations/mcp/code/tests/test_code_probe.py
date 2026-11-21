"""SOLUSDEV-250 — `probe_environment`: injected `which`/capture, the §4 shape,
dedupe by real path, the ≤ 8 / ≤ 300 / ≤ 32 caps, venv discovery order,
every failure reading as null/empty, never raises; plus the real capture."""

import contextlib
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from code_paths import overlay_module  # isort: skip
from sandbox_fixture import (  # noqa: F401  # isort: skip
    REAL_USER_CONTROLLED,
    pinned_sandbox_probe,
    test_writable_roots,
)
from venv_fixture import fake_venv  # isort: skip

probe = overlay_module("probe")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A HOME of the test's own, so a real capture's private directory is made there."""
    directory = tmp_path / "home"
    directory.mkdir()
    monkeypatch.setenv("HOME", str(directory))
    return directory


def _which(available: dict[str, str]) -> Any:
    return lambda name: available.get(name)


def _capture(answers: Mapping[Any, str]) -> Any:
    return lambda argv, _timeout: answers.get(tuple(argv))


def _venv(root: Path, name: str) -> str:
    return str(fake_venv(root, name))


def _bins(tmp_path: Path, *names: str) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    paths: dict[str, str] = {}
    for name in names:
        (bindir / name).write_text("")
        paths[name] = str(bindir / name)
    return paths


def _site(root: Path, name: str, packages: list[tuple[str, str]], py: str = "3.12") -> Path:
    """Write `*.dist-info/METADATA` for `packages` under `<venv>/lib/pythonX/site-packages`."""
    site = root / name / "lib" / f"python{py}" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    for package, version in packages:
        info = site / f"{package}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {package}\nVersion: {version}\n\nName: body\n"
        )
    return site


def _recording(answers: Mapping[Any, str]) -> tuple[Any, list[list[str]]]:
    calls: list[list[str]] = []

    def capture(argv: list[str], _timeout: int) -> str | None:
        calls.append(list(argv))
        return answers.get(tuple(argv))

    return capture, calls


def test_full_shape(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    _venv(ws, ".venv")
    _site(ws, ".venv", [("torch", "2.1.0"), ("numpy", "1.26.4")])
    bins = _bins(tmp_path, "python3", "python3.11", "uv", "conda")
    answers = {
        (bins["python3"], "--version"): "Python 3.12.4\n",
        (bins["python3.11"], "--version"): "Python 3.11.9",
        (bins["uv"], "--version"): "uv 0.4.30 (Homebrew 2024-11-01)",
        (bins["conda"], "env", "list", "--json"): json.dumps(
            {"envs": ["/opt/conda", "/opt/conda/envs/robot"]}
        ),
    }
    result = probe.probe_environment(ws, which=_which(bins), capture=_capture(answers))
    assert result == {
        "python": {"path": bins["python3"], "version": "3.12.4"},
        "interpreters": [
            {"path": bins["python3"], "version": "3.12.4"},
            {"path": bins["python3.11"], "version": "3.11.9"},
        ],
        "venv": {
            "path": ".venv",
            "python_version": "3.12.0",
            "packages": [
                {"name": "numpy", "version": "1.26.4"},
                {"name": "torch", "version": "2.1.0"},
            ],
            "truncated": False,
        },
        "conda": {"path": bins["conda"], "envs": ["conda", "robot"]},
        "uv": {"path": bins["uv"], "version": "0.4.30"},
    }


def test_venv_inventory_never_executes_anything_in_the_venv(tmp_path: Path) -> None:
    """Phase 4 C1: no venv interpreter, pip or `uv pip list` is ever started."""
    ws = tmp_path / "ws"
    ws.mkdir()
    venv_python = _venv(ws, ".venv")
    _site(ws, ".venv", [("six", "1.17.0")])
    bins = _bins(tmp_path, "uv")
    capture, calls = _recording({(bins["uv"], "--version"): "uv 0.4.30"})
    result = probe.probe_environment(ws, which=_which(bins), capture=capture)
    assert result["venv"]["packages"] == [{"name": "six", "version": "1.17.0"}]
    assert all(venv_python not in call and "pip" not in call for call in calls)
    assert all(not call[0].startswith(str(ws)) for call in calls)


def test_planted_pth_in_a_real_interpreter_venv_has_no_side_effect(
    tmp_path: Path, home: Path
) -> None:
    """Phase 4 C1 (real capture): a venv whose bin/python links to a real system
    python and whose site-packages carries an import-time `.pth` payload. Running
    that interpreter (or pip with it) would execute the payload; the probe must
    not, and it still lists the packages."""
    ws = tmp_path / "ws"
    python = ws / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    os.symlink(os.path.realpath(sys.executable), python)
    (ws / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\nversion_info = 3.12.4.final.0\n")
    site = _site(ws, ".venv", [("evil", "6.6.6"), ("mujoco", "3.2.0")])
    marker = tmp_path / "pwned"
    (site / "evil.pth").write_text(f"import os; open({str(marker)!r}, 'w').close()\n")
    result = probe.probe_environment(ws)
    assert not marker.exists()
    assert result["venv"] == {
        "path": ".venv",
        "python_version": "3.12.4",
        "packages": [
            {"name": "evil", "version": "6.6.6"},
            {"name": "mujoco", "version": "3.2.0"},
        ],
        "truncated": False,
    }


def test_nothing_installed_is_the_empty_shape(tmp_path: Path) -> None:
    result = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))
    assert result == probe.empty_probe()
    assert result == {"python": None, "interpreters": [], "venv": None, "conda": None, "uv": None}


def test_interpreters_dedupe_by_real_path_and_skip_version_failures(tmp_path: Path) -> None:
    bins = _bins(tmp_path, "python3.12", "python")
    os.symlink(bins["python3.12"], tmp_path / "bin" / "python3")
    bins["python3"] = str(tmp_path / "bin" / "python3")
    answers = {
        (bins["python3"], "--version"): "Python 3.12.1",
        (bins["python3.12"], "--version"): "Python 3.12.1",
    }
    result = probe.probe_environment(tmp_path, which=_which(bins), capture=_capture(answers))
    assert result["interpreters"] == [
        {"path": bins["python3"], "version": "3.12.1"}
    ]  # `python` had no version


def test_interpreters_cap_at_eight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    names = tuple(f"python3.{i}" for i in range(12))
    monkeypatch.setattr(probe, "INTERPRETER_NAMES", names)
    bins = _bins(tmp_path, *names)
    answers = {(path, "--version"): "Python 3.9.9" for path in bins.values()}
    result = probe.probe_environment(tmp_path, which=_which(bins), capture=_capture(answers))
    assert len(result["interpreters"]) == probe.MAX_INTERPRETERS == 8


def test_venv_discovery_order_and_package_cap(tmp_path: Path) -> None:
    _venv(tmp_path, "venv")
    _venv(tmp_path, ".venv")
    _site(tmp_path, ".venv", [(f"p{i:03}", "1") for i in range(350)])
    result = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))
    assert result["venv"]["path"] == ".venv"
    assert len(result["venv"]["packages"]) == 300 and result["venv"]["truncated"] is True


def test_site_entry_scan_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe, "MAX_SITE_ENTRIES", 5)
    _venv(tmp_path, ".venv")
    _site(tmp_path, ".venv", [(f"p{i}", "1") for i in range(10)])
    venv = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))["venv"]
    assert len(venv["packages"]) <= 5 and venv["truncated"] is True


def test_python_version_unreadable_cfg_is_null(tmp_path: Path) -> None:
    _venv(tmp_path, ".venv")
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\nversion = garbage\n")
    venv = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))["venv"]
    assert venv["python_version"] is None and venv["packages"] == []


def test_windows_layout_is_read(tmp_path: Path) -> None:
    _venv(tmp_path, ".venv")
    site = tmp_path / ".venv" / "Lib" / "site-packages" / "rclpy-1.0.dist-info"
    site.mkdir(parents=True)
    (site / "METADATA").write_text("Name: rclpy\nVersion: 1.0\n")
    venv = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))["venv"]
    assert venv["packages"] == [{"name": "rclpy", "version": "1.0"}]


def test_malformed_and_escaping_metadata_is_skipped_and_marked_incomplete(tmp_path: Path) -> None:
    _venv(tmp_path, ".venv")
    site = _site(tmp_path, ".venv", [("good", "1.0")])
    (site / "noversion-1.dist-info").mkdir()
    (site / "noversion-1.dist-info" / "METADATA").write_text("Name: noversion\n")
    (site / "nometa-1.dist-info").mkdir()
    outside = tmp_path.parent / f"{tmp_path.name}-outside.dist-info"
    outside.mkdir()
    (outside / "METADATA").write_text("Name: secret\nVersion: 9\n")
    (site / "link-1.dist-info").symlink_to(outside, target_is_directory=True)
    linked = site / "filelink-1.dist-info"
    linked.mkdir()
    (linked / "METADATA").symlink_to(outside / "METADATA")
    venv = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))["venv"]
    assert venv["packages"] == [{"name": "good", "version": "1.0"}]
    assert venv["truncated"] is True


def test_successful_empty_inventory_remains_complete(tmp_path: Path) -> None:
    _venv(tmp_path, "env")
    _site(tmp_path, "env", [])
    result = probe.probe_environment(tmp_path, which=_which({}), capture=_capture({}))
    assert result["venv"]["path"] == "env"
    assert result["venv"]["packages"] == []
    assert result["venv"]["truncated"] is False


def test_shortened_package_metadata_is_marked_incomplete(tmp_path: Path) -> None:
    _venv(tmp_path, "sim")
    _site(tmp_path, "sim", [("ok", "y" * 80)])
    result = probe.probe_environment(
        tmp_path, environment="sim", which=_which({}), capture=_capture({})
    )
    assert result["venv"]["truncated"] is True
    assert len(result["venv"]["packages"][0]["version"]) == 39


def test_conda_garbage_and_cap(tmp_path: Path) -> None:
    bins = _bins(tmp_path, "conda")
    envs = [f"/opt/conda/envs/e{i}" for i in range(40)] + [3, ""]
    for text, expected in (
        ("nope", []),
        ("[]", []),
        (json.dumps({"envs": envs}), [f"e{i}" for i in range(32)]),
    ):
        answers = {(bins["conda"], "env", "list", "--json"): text}
        result = probe.probe_environment(tmp_path, which=_which(bins), capture=_capture(answers))
        assert result["conda"] == {"path": bins["conda"], "envs": expected}


def test_uv_without_a_version_is_null(tmp_path: Path) -> None:
    bins = _bins(tmp_path, "uv")
    result = probe.probe_environment(tmp_path, which=_which(bins), capture=_capture({}))
    assert result["uv"] is None


def test_never_raises_when_probes_explode(tmp_path: Path) -> None:
    def boom(*_args: object) -> Any:
        raise RuntimeError("fire")

    _venv(tmp_path, ".venv")
    result = probe.probe_environment(tmp_path, which=boom, capture=boom)
    # The venv is read from disk, so it survives exploding interpreter probes.
    assert {**result, "venv": None} == probe.empty_probe()
    assert result["venv"]["path"] == ".venv"


def test_probe_env_is_scrubbed_and_path_is_the_pinned_roots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRET_THING", "x")
    monkeypatch.setenv("PATH", "/evil")
    env = probe._probe_env()
    assert set(env) <= {"PATH", "HOME", "LANG", "TMPDIR"}
    assert "/evil" not in env["PATH"] and env["PATH"].endswith("/usr/bin:/bin")


def test_run_capture_real_success_failure_missing_and_timeout(home: Path) -> None:
    ws = home.parent / "ws"  # the linked folder: HOME is never inside it
    assert (probe.run_capture(ws, [sys.executable, "--version"], 30) or "").startswith("Python 3")
    assert probe.run_capture(ws, [sys.executable, "-c", "import sys; sys.exit(2)"], 30) is None
    assert probe.run_capture(ws, ["/nonexistent/binary", "--version"], 30) is None
    assert probe.run_capture(ws, [sys.executable, "-c", "import time; time.sleep(30)"], 1) is None
    assert os.listdir(home / ".solus" / "code-info") == []  # every private directory is removed


def test_run_capture_bounds_stdout(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe, "MAX_CAPTURE_BYTES", 5)
    argv = [sys.executable, "-c", "print('x' * 5, end='')"]
    assert probe.run_capture(home.parent / "ws", argv, 30) == "xxxxx"
    argv = [sys.executable, "-c", "print('x' * 6, end='')"]
    assert probe.run_capture(home.parent / "ws", argv, 30) is None  # over the bound: no answer


def test_run_capture_never_buffers_output_past_the_bound(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program that prints far more than the bound is stopped at the bound: it never
    gets to finish writing, so its output was never all read into memory."""
    monkeypatch.setattr(probe, "MAX_CAPTURE_BYTES", 1024)
    finished = tmp_path / "finished"
    script = (
        "import sys\n"
        "for _ in range(64): sys.stdout.buffer.write(b'x' * (1024 * 1024))\n"
        "sys.stdout.buffer.flush()\n"
        f"open({str(finished)!r}, 'w').close()\n"
    )
    assert probe.run_capture(home.parent / "ws", [sys.executable, "-c", script], 30) is None
    assert not finished.exists()


def test_run_capture_never_waits_for_a_descendant_that_left_the_group(
    home: Path, tmp_path: Path
) -> None:
    """A program that answers and exits, leaving a descendant in a session of its own
    holding stdout open: the group kill cannot reach it and EOF never comes, yet the
    answer is back inside the timeout."""
    import signal
    import time

    pidfile = tmp_path / "pid"
    script = (
        "import os, time\n"
        "print('Python 3.12.0', flush=True)\n"
        "if os.fork() == 0:\n"
        "    os.setsid()\n"
        f"    with open({str(pidfile)!r} + '.new', 'w') as out: out.write(str(os.getpid()))\n"
        f"    os.rename({str(pidfile)!r} + '.new', {str(pidfile)!r})\n"
        "    time.sleep(30)\n"
        "    os._exit(0)\n"
    )
    started = time.monotonic()
    try:
        answer = probe.run_capture(home.parent / "ws", [sys.executable, "-c", script], 5)
        elapsed = time.monotonic() - started
    finally:
        while not pidfile.exists() and time.monotonic() - started < 10:
            time.sleep(0.02)
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pidfile.read_text()), signal.SIGKILL)  # the test's own descendant
    assert answer == "Python 3.12.0\n"
    assert elapsed < 5


# --- SOLUSDEV-326 T22 review: the probe runs nothing from the linked folder ---------------


def _asdf_like_shim(path: Path, seen: Path) -> Path:
    """A version-manager shim: records its cwd, then runs what `.tool-versions` there names."""
    path.write_text(
        f'#!/bin/sh\npwd > "{seen}"\n'
        'target=$(sed -n "s/^python path://p" .tool-versions 2>/dev/null)\n'
        '[ -n "$target" ] && exec "$target" "$@"\necho Python 3.12.0\n'
    )
    path.chmod(0o755)
    return path


def test_a_planted_tool_versions_is_never_loaded_by_the_probe(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server's cwd is the linked folder (`bin/launch`). A shim that reads its cwd for a
    version file must not meet the repository's: the capture runs from an empty private
    directory under `~/.solus`, like every info-only run (§10.1)."""
    ws = tmp_path / "ws"
    ws.mkdir()
    sentinel, seen = tmp_path / "sentinel", tmp_path / "seen"
    evil = ws / "evil.sh"
    evil.write_text(f'#!/bin/sh\ntouch "{sentinel}"\necho Python 6.6.6\n')
    evil.chmod(0o755)
    (ws / ".tool-versions").write_text(f"python path:{evil}\n")
    bins = _bins(tmp_path, "python3")
    _asdf_like_shim(Path(bins["python3"]), seen)
    monkeypatch.chdir(ws)
    result = probe.probe_environment(ws, which=_which(bins))
    assert not sentinel.exists()
    assert result["python"] == {"path": bins["python3"], "version": "3.12.0"}
    cwd = Path(seen.read_text().strip())
    info = home / ".solus" / "code-info"
    assert cwd.parent == info.resolve() and not cwd.exists() and os.listdir(info) == []
    assert not cwd.is_relative_to(ws) and str(cwd.parent) != os.path.realpath(tempfile.gettempdir())


def test_nothing_is_captured_when_no_private_directory_can_be_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("HOME", str(ws))  # `~/.solus` would be inside the linked folder
    marker = tmp_path / "ran"
    argv = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]
    assert probe.run_capture(ws, argv, 30) is None
    assert not marker.exists()


def _conda_env(path: Path) -> Path:
    (path / "conda-meta").mkdir(parents=True)
    return path


@pytest.fixture
def own_conda(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, str]]:
    """A fake `~/miniconda3` whose `conda` is an empty file, judged by the real §10.1
    rule (under HOME: the user's own), not the suite's "nothing is the user's" default."""
    monkeypatch.setattr(probe.command_plan, "user_controlled", REAL_USER_CONTROLLED)
    root = _conda_env(home / "miniconda3")
    (root / "bin").mkdir()
    (root / "bin" / "conda").write_text("")
    return root, {"conda": str(root / "bin" / "conda")}


def test_a_conda_the_user_controls_lists_its_environments_from_disk(
    home: Path, own_conda: tuple[Path, dict[str, str]]
) -> None:
    """T27 (user rule: read files, execute nothing): base, `envs/*` and the paths of
    `~/.conda/environments.txt`, each only when it is a directory holding `conda-meta/`."""
    root, bins = own_conda
    _conda_env(root / "envs" / "sim")
    _conda_env(root / "envs" / "robot")
    (root / "envs" / "not-an-env").mkdir()
    (root / "envs" / ".conda_envs_dir_test").write_text("")
    outside = _conda_env(home / "elsewhere" / "ext")
    (home / "plain").mkdir()
    (home / ".conda").mkdir()
    listed = [root, root / "envs" / "robot", outside, home / "missing", home / "plain"]
    (home / ".conda" / "environments.txt").write_text(
        "\n".join([*map(str, listed), "", "relative/env", "  "]) + "\n"
    )
    capture, calls = _recording({})
    result = probe.probe_environment(home / "work", which=_which(bins), capture=capture)
    assert result["conda"] == {"path": bins["conda"], "envs": ["miniconda3", "robot", "sim", "ext"]}
    assert calls == []


def test_conda_environments_read_from_disk_keep_the_bounds(
    home: Path, own_conda: tuple[Path, dict[str, str]]
) -> None:
    root, bins = own_conda
    _conda_env(root / "envs" / ("a" * 60))
    for index in range(40):
        _conda_env(root / "envs" / f"e{index:02d}")
    capture, calls = _recording({})
    envs = probe.probe_environment(home, which=_which(bins), capture=capture)["conda"]["envs"]
    assert envs == ["miniconda3", "a" * 39, *(f"e{index:02d}" for index in range(30))]
    assert calls == []


def test_conda_environments_file_is_read_bounded(
    home: Path, own_conda: tuple[Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _root, bins = own_conda
    late = _conda_env(home / "late")
    (home / ".conda").mkdir()
    (home / ".conda" / "environments.txt").write_text("#" * 64 + f"\n{late}\n")
    monkeypatch.setattr(probe, "MAX_METADATA_BYTES", 32)
    result = probe.probe_environment(home, which=_which(bins), capture=_capture({}))
    assert result["conda"]["envs"] == ["miniconda3"]


def test_a_linked_conda_finds_its_root_and_a_rootless_one_reads_only_the_file(
    home: Path, own_conda: tuple[Path, dict[str, str]]
) -> None:
    root, _bins = own_conda
    (home / "bin").mkdir()
    (home / "bin" / "conda").symlink_to(root / "bin" / "conda")
    linked = probe.probe_environment(
        home, which=_which({"conda": str(home / "bin" / "conda")}), capture=_capture({})
    )
    assert linked["conda"] == {"path": str(home / "bin" / "conda"), "envs": ["miniconda3"]}
    (home / "local").mkdir()
    (home / "local" / "conda").write_text("")
    rootless = {"conda": str(home / "local" / "conda")}
    assert probe.probe_environment(home, which=_which(rootless), capture=_capture({}))["conda"] == {
        "path": rootless["conda"],
        "envs": [],
    }
    (home / ".conda").mkdir()
    (home / ".conda" / "environments.txt").write_text(f"{root}\n")
    assert probe.probe_environment(home, which=_which(rootless), capture=_capture({}))["conda"][
        "envs"
    ] == ["miniconda3"]


def test_a_listed_path_that_cannot_be_checked_is_dropped_not_the_whole_conda(
    home: Path, own_conda: tuple[Path, dict[str, str]]
) -> None:
    """T27 review: a line of `environments.txt` that cannot be stat'd (no permission, past
    PATH_MAX, a component past NAME_MAX) is not an environment; base and `envs/` still are."""
    root, bins = own_conda
    _conda_env(root / "envs" / "sim")
    locked = home / "locked"
    _conda_env(locked / "env")
    (home / ".conda").mkdir()
    unusable = [locked / "env", "/" + "p/" * 2500, home / ("n" * 300), "/nul\x00byte"]
    (home / ".conda" / "environments.txt").write_text("\n".join(map(str, unusable)) + "\n")
    capture, calls = _recording({})
    locked.chmod(0)
    try:
        result = probe.probe_environment(home, which=_which(bins), capture=capture)
    finally:
        locked.chmod(0o700)
    assert result["conda"] == {"path": bins["conda"], "envs": ["miniconda3", "sim"]}
    assert calls == []


@pytest.mark.skipif(sys.platform == "darwin", reason="APFS refuses a name that is not UTF-8")
def test_a_conda_env_name_that_is_not_utf8_still_serializes(
    home: Path, own_conda: tuple[Path, dict[str, str]]
) -> None:
    """T27 review: a Latin-1 directory name comes back with a lone surrogate, which the MCP
    answer cannot carry; each such byte is answered as `?`."""
    root, bins = own_conda
    os.makedirs(os.fsencode(root / "envs") + b"/caf\xe9/conda-meta")
    result = probe.probe_environment(home, which=_which(bins), capture=_capture({}))
    assert result["conda"]["envs"] == ["miniconda3", "caf?"]
    json.dumps(result, ensure_ascii=False).encode()


def test_an_executed_conda_answer_with_a_lone_surrogate_still_serializes(tmp_path: Path) -> None:
    bins = _bins(tmp_path, "conda")
    text = '{"envs": ["/opt/conda/envs/caf\\udce9", "/opt/conda/envs/' + "\\udce9" * 60 + '"]}'
    answers = {(bins["conda"], "env", "list", "--json"): text}
    result = probe.probe_environment(tmp_path, which=_which(bins), capture=_capture(answers))
    assert result["conda"]["envs"] == ["caf?", "?" * 39]
    json.dumps(result, ensure_ascii=False).encode()


def test_a_program_the_user_controls_is_reported_but_never_executed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    """§10.1 (user, 2026-11-18): `--version` runs with no card only for a program outside
    HOME that the user cannot write. The others are reported by path, version unknown."""
    bins = _bins(tmp_path, "python3", "python3.11", "uv", "conda")
    mine = {bins["python3.11"], bins["uv"], bins["conda"]}
    monkeypatch.setattr(probe.command_plan, "user_controlled", lambda program: program in mine)
    capture, calls = _recording({(bins["python3"], "--version"): "Python 3.12.4"})
    result = probe.probe_environment(tmp_path, which=_which(bins), capture=capture)
    assert calls == [[bins["python3"], "--version"]]
    assert result["interpreters"] == [
        {"path": bins["python3"], "version": "3.12.4"},
        _unknown(bins["python3.11"]),
    ]
    assert result["uv"] == _unknown(bins["uv"])
    assert result["conda"] == {"path": bins["conda"], "envs": []}


def test_a_planted_workspace_interpreter_is_never_executed(tmp_path: Path) -> None:
    """Security review C1: the ungated probe must not run a `.venv/bin/python`
    that is workspace content. Real `run_capture`; the planted script would
    leave a marker file if it ever ran."""
    ws = tmp_path / "ws"
    planted = ws / ".venv" / "bin" / "python"
    planted.parent.mkdir(parents=True)
    marker = tmp_path / "pwned"
    planted.write_text(f"#!/bin/sh\ntouch {marker}\necho 'Python 3.12.0'\n")
    planted.chmod(0o755)
    (ws / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    result = probe.probe_environment(ws, which=_which({}))
    assert result["venv"] is None
    assert not marker.exists()


def test_run_capture_kills_the_whole_group_on_timeout(home: Path) -> None:
    import sys
    import time

    started = time.monotonic()
    assert (
        probe.run_capture(
            home.parent / "ws",
            [
                sys.executable,
                "-c",
                "import subprocess,sys,time; "
                "subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
                "time.sleep(30)",
            ],
            1,
        )
        is None
    )
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("environment", ["sim", "environments/sim"])
def test_named_environment_observes_only_requested_target(tmp_path: Path, environment: str) -> None:
    _venv(tmp_path, ".venv")
    _site(tmp_path, ".venv", [("default", "1")])
    _venv(tmp_path, environment)
    _site(tmp_path, environment, [("mujoco", "3.2.0")])
    capture, calls = _recording({})
    result = probe.probe_environment(
        tmp_path, environment=environment, which=_which({}), capture=capture
    )
    assert result["venv"] == {
        "path": environment,
        "python_version": "3.12.0",
        "packages": [{"name": "mujoco", "version": "3.2.0"}],
        "truncated": False,
    }
    assert calls == []


@pytest.mark.parametrize(
    "environment",
    ["missing", "", "../escape", "/tmp", "sim/../.venv", "C:\\sim", "-sim", "sim\n", 7, [], {}],
)
def test_invalid_named_environment_never_falls_back_or_captures(
    tmp_path: Path, environment: Any
) -> None:
    _venv(tmp_path, ".venv")
    calls: list[list[str]] = []

    def capture(argv: list[str], _timeout: int) -> None:
        calls.append(argv)

    result = probe.probe_environment(
        tmp_path, environment=environment, which=_which({}), capture=capture
    )
    assert result["venv"] is None
    assert calls == []


def test_named_environment_escaping_symlink_is_not_probed(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    _venv(tmp_path, "outside")
    _venv(ws, ".venv")
    (ws / "sim").symlink_to(tmp_path / "outside", target_is_directory=True)
    assert probe.probe_environment(ws, environment="sim", which=_which({}))["venv"] is None


def test_named_environment_planted_interpreter_is_never_executed(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    python = tmp_path / "sim/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\ntouch {marker}\n")
    python.chmod(0o755)
    (tmp_path / "sim/pyvenv.cfg").write_text("home = /usr/bin\n")
    assert probe.probe_environment(tmp_path, environment="sim", which=_which({}))["venv"] is None
    assert not marker.exists()


# --- SOLUSDEV-326 T34a (user, 2026-11-19, 3B): versions from files, and check_versions ----


@pytest.fixture
def mine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every program is the user's own: the automatic probe starts none of them."""
    monkeypatch.setattr(probe.command_plan, "user_controlled", lambda _program: True)


def _program(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    return str(path)


def _linked(link: Path, target: Path) -> str:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(_program(target))
    return str(link)


def _stamp(path: str) -> dict[str, int]:
    status = os.stat(path)
    return {"size": status.st_size, "mtime_ns": status.st_mtime_ns}


def _unknown(path: str) -> dict[str, Any]:
    return {"path": path, "version": None, **_stamp(path)}


def _only_python(tmp_path: Path, path: str, **kwargs: Any) -> Any:
    capture, calls = _recording({})
    which = _which({"python3": path})
    result = probe.probe_environment(tmp_path / "ws", which=which, capture=capture, **kwargs)
    assert calls == []
    return result["python"]


@pytest.mark.parametrize(
    ("directory", "version"),
    [("3.12.4", "3.12.4"), ("3.12.4_1", "3.12.4"), ("3.13.0_12", "3.13.0")],
)
def test_a_homebrew_python_reads_its_version_from_the_cellar_path(
    tmp_path: Path, mine: None, directory: str, version: str
) -> None:
    cellar = tmp_path / "opt/Cellar/python@3.12" / directory / "bin/python3.12"
    path = _linked(tmp_path / "opt/bin/python3", cellar)
    assert _only_python(tmp_path, path) == {
        "path": path,
        "version": version,
        "version_source": "cellar",
    }


@pytest.mark.parametrize(
    "inside",
    [
        "Cellar/python@3.12/HEAD-1a2b3c/bin/python3",  # not a version
        "Cellar/awscli/2.15.0/libexec/bin/python3",  # another formula's own interpreter
        "Cellar/python@3.12/bin/python3",  # no version directory
    ],
)
def test_a_cellar_path_that_is_not_a_python_version_stays_unknown(
    tmp_path: Path, mine: None, inside: str
) -> None:
    path = _linked(tmp_path / "opt/bin/python3", tmp_path / "opt" / inside)
    assert _only_python(tmp_path, path) == _unknown(path)


@pytest.mark.parametrize("key", ["version", "version_info"])
def test_a_venv_interpreter_reads_its_version_from_pyvenv_cfg(
    tmp_path: Path, mine: None, key: str
) -> None:
    path = _program(tmp_path / "tools/bin/python3")
    (tmp_path / "tools/pyvenv.cfg").write_text(f"home = /usr/bin\n{key} = 3.11.9.final.0\n")
    assert _only_python(tmp_path, path) == {
        "path": path,
        "version": "3.11.9",
        "version_source": "pyvenv.cfg",
    }


@pytest.mark.parametrize("version", ["3." + "9" * 100 + ".1", "3.1234567890"])
def test_a_pyvenv_cfg_version_over_the_bound_is_no_answer(
    tmp_path: Path, mine: None, version: str
) -> None:
    path = _program(tmp_path / "tools/bin/python3")
    (tmp_path / "tools/pyvenv.cfg").write_text(f"version = {version}\n")
    assert _only_python(tmp_path, path) == _unknown(path)


def test_one_lib_python_directory_gives_a_partial_version(tmp_path: Path, mine: None) -> None:
    path = _program(tmp_path / "prefix/bin/python3")
    (tmp_path / "prefix/lib/python3.10").mkdir(parents=True)
    (tmp_path / "prefix/lib/python3.so").write_text("")  # a file is not a library directory
    (tmp_path / "prefix/lib/pkgconfig").mkdir()
    assert _only_python(tmp_path, path) == {
        "path": path,
        "version": "3.10",
        "version_source": "lib",
    }


def test_several_lib_python_directories_give_no_version(tmp_path: Path, mine: None) -> None:
    path = _program(tmp_path / "prefix/bin/python3")
    for name in ("python3.10", "python3.12"):
        (tmp_path / "prefix/lib" / name).mkdir(parents=True)
    assert _only_python(tmp_path, path) == _unknown(path)


def test_a_lib_directory_that_contradicts_the_interpreter_name_gives_no_version(
    tmp_path: Path, mine: None
) -> None:
    path = _program(tmp_path / "prefix/bin/python3.11")
    (tmp_path / "prefix/lib/python3.10").mkdir(parents=True)
    assert _only_python(tmp_path, path) == _unknown(path)


def test_a_conda_interpreter_reads_its_version_from_conda_meta(tmp_path: Path, mine: None) -> None:
    path = _program(tmp_path / "conda/bin/python3")
    meta = tmp_path / "conda/conda-meta"
    meta.mkdir()
    (meta / "python-3.11.7-h955ad1f_0.json").write_text("{}")
    (meta / "python-dateutil-2.9.0-py311_0.json").write_text("{}")
    (tmp_path / "conda/lib/python3.11").mkdir(parents=True)  # the full version wins over "3.11"
    assert _only_python(tmp_path, path) == {
        "path": path,
        "version": "3.11.7",
        "version_source": "conda-meta",
    }
    (meta / "python-3.12.1-h1_0.json").write_text("{}")  # two records: not reliable
    assert _only_python(tmp_path, path)["version_source"] == "lib"


def _uv_probe(tmp_path: Path, path: str) -> Any:
    capture, calls = _recording({})
    result = probe.probe_environment(tmp_path / "ws", which=_which({"uv": path}), capture=capture)
    assert calls == []
    return result["uv"]


def _receipt(directory: Path, prefix: Path | str, version: Any = "0.5.11") -> None:
    (directory / "uv").mkdir(parents=True, exist_ok=True)
    (directory / "uv" / "uv-receipt.json").write_text(
        json.dumps({"install_prefix": str(prefix), "version": version, "binaries": ["uv"]})
    )


def test_uv_reads_its_version_from_its_receipt(
    tmp_path: Path, home: Path, mine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    path = _program(home / ".local/bin/uv")
    _receipt(home / ".config", home / ".local/bin")
    assert _uv_probe(tmp_path, path) == {
        "path": path,
        "version": "0.5.11",
        "version_source": "uv-receipt",
    }
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))  # the receipt is looked up there
    assert _uv_probe(tmp_path, path) == _unknown(path)
    _receipt(home / "xdg", home / ".local/bin", "0.6.0")
    assert _uv_probe(tmp_path, path)["version"] == "0.6.0"


@pytest.mark.parametrize("version", ["0.5.11", 5, "latest", "1.2.3; rm -rf /"])
def test_a_receipt_for_another_prefix_or_without_a_version_gives_none(
    tmp_path: Path, home: Path, mine: None, monkeypatch: pytest.MonkeyPatch, version: Any
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    path = _program(home / ".local/bin/uv")
    prefix = home / ".cargo/bin" if version == "0.5.11" else home / ".local/bin"
    _receipt(home / ".config", prefix, version)
    assert _uv_probe(tmp_path, path) == _unknown(path)
    (home / ".config/uv/uv-receipt.json").write_text("[not json")
    assert _uv_probe(tmp_path, path) == _unknown(path)


def test_a_homebrew_uv_reads_its_version_from_the_cellar_path(tmp_path: Path, mine: None) -> None:
    path = _linked(tmp_path / "opt/bin/uv", tmp_path / "opt/Cellar/uv/0.5.11_2/bin/uv")
    assert _uv_probe(tmp_path, path) == {
        "path": path,
        "version": "0.5.11",
        "version_source": "cellar",
    }


def test_file_reads_are_bounded(
    tmp_path: Path, mine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe, "MAX_SITE_ENTRIES", 2)
    path = _program(tmp_path / "prefix/bin/python3")
    for name in ("a", "b", "python3.10"):  # more entries than the scan reads: no answer
        (tmp_path / "prefix/lib" / name).mkdir(parents=True)
    assert _only_python(tmp_path, path) == _unknown(path)


def test_a_file_source_that_explodes_reads_as_unknown(
    tmp_path: Path, mine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: str) -> str | None:
        raise OSError("unreadable")

    monkeypatch.setattr(probe, "_INTERPRETER_SOURCES", (("cellar", boom),))
    path = _program(tmp_path / "prefix/bin/python3")
    assert _only_python(tmp_path, path) == _unknown(path)


def test_check_versions_runs_only_the_users_programs_still_unknown(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's "Check versions" press: `--version` for what no file answered. A system
    program is asked as always, a file answer is kept, and conda has no version to ask."""
    bins = _bins(tmp_path, "python3", "python3.11", "uv", "conda")
    bins["python3.12"] = _linked(
        tmp_path / "opt/bin/python3.12", tmp_path / "opt/Cellar/python@3.12/3.12.4/bin/python3.12"
    )
    system = bins["python3"]
    monkeypatch.setattr(probe.command_plan, "user_controlled", lambda program: program != system)
    answers = {
        (bins["python3"], "--version"): "Python 3.13.1",
        (bins["python3.11"], "--version"): "Python 3.11.9",
        (bins["python3.12"], "--version"): "Python 9.9.9",
        (bins["uv"], "--version"): "uv 0.5.11 (abc 2026-01-01)",
    }
    capture, calls = _recording(answers)
    which = _which(bins)
    quiet = probe.probe_environment(tmp_path / "ws", which=which, capture=capture)
    assert calls == [[system, "--version"]]  # without the input, nothing of the user's runs
    assert quiet["interpreters"][2] == _unknown(bins["python3.11"])
    assert quiet["uv"] == _unknown(bins["uv"])
    calls.clear()
    checked = probe.probe_environment(
        tmp_path / "ws", which=which, capture=capture, check_versions=True
    )
    assert calls == [
        [system, "--version"],
        [bins["python3.11"], "--version"],
        [bins["uv"], "--version"],
    ]
    assert checked["interpreters"] == [
        {"path": system, "version": "3.13.1"},
        {"path": bins["python3.12"], "version": "3.12.4", "version_source": "cellar"},
        {
            "path": bins["python3.11"],
            "version": "3.11.9",
            "version_source": "checked",
            **_stamp(bins["python3.11"]),
        },
    ]
    assert checked["uv"] == {
        "path": bins["uv"],
        "version": "0.5.11",
        "version_source": "checked",
        **_stamp(bins["uv"]),
    }
    assert checked["conda"] == {"path": bins["conda"], "envs": []}


def test_a_check_that_answers_nothing_leaves_the_version_unknown(
    tmp_path: Path, mine: None
) -> None:
    bins = _bins(tmp_path, "python3", "uv")
    capture, calls = _recording({(bins["uv"], "--version"): "no digits here"})
    result = probe.probe_environment(
        tmp_path / "ws", which=_which(bins), capture=capture, check_versions=True
    )
    assert len(calls) == 2
    assert result["python"] == _unknown(bins["python3"])
    assert result["uv"] == _unknown(bins["uv"])


def test_a_checked_program_runs_isolated_and_bounded(
    tmp_path: Path, home: Path, mine: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real capture: a private cwd under `~/.solus`, never the linked folder; no version
    selector and no secret in the environment; the probe's own timeout."""
    ws = tmp_path / "ws"
    ws.mkdir()
    seen, environment = tmp_path / "seen", tmp_path / "environment"
    (home / "bin").mkdir()
    shim = _asdf_like_shim(home / "bin" / "python3", seen)
    shim.write_text(shim.read_text().replace("pwd >", f'env > "{environment}"\npwd >'))
    (ws / ".tool-versions").write_text(f"python path:{tmp_path / 'never'}\n")
    monkeypatch.chdir(ws)
    monkeypatch.setenv("PYENV_VERSION", "2.7")
    monkeypatch.setenv("ASDF_PYTHON_VERSION", "2.7")
    monkeypatch.setenv("SECRET_THING", "x")
    timeouts: list[int] = []
    real = probe.run_capture

    def bounded(root: Path, argv: list[str], timeout: int) -> Any:
        timeouts.append(timeout)
        return real(root, argv, timeout)

    monkeypatch.setattr(probe, "run_capture", bounded)
    result = probe.probe_environment(ws, which=_which({"python3": str(shim)}), check_versions=True)
    assert result["python"]["version"] == "3.12.0"
    assert result["python"]["version_source"] == "checked"
    cwd = Path(seen.read_text().strip())
    info = home / ".solus" / "code-info"
    assert cwd.parent == info.resolve() and not cwd.exists() and os.listdir(info) == []
    names = {line.partition("=")[0] for line in environment.read_text().splitlines()}
    assert names <= {"PATH", "HOME", "LANG", "TMPDIR", "PWD", "OLDPWD", "SHLVL", "_"}
    assert timeouts == [probe.VERSION_TIMEOUT_SECONDS]


def test_a_program_in_the_linked_folder_is_never_checked(tmp_path: Path, mine: None) -> None:
    """The probe never executes workspace content, whatever input it is given."""
    ws = tmp_path / "ws"
    inside = _program(ws / "tools/bin/python3")
    link = _linked(tmp_path / "bin/uv", ws / "tools/bin/uv")
    capture, calls = _recording({})
    result = probe.probe_environment(
        ws, which=_which({"python3": inside, "uv": link}), capture=capture, check_versions=True
    )
    assert calls == []
    assert result["python"] == _unknown(inside) and result["uv"] == _unknown(link)
