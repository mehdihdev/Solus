"""SOLUSDEV-330 P7-24 (decision 43; spec 1.22): Solus's decode-only ffmpeg.

Two halves. The first always runs and needs no binary and no network: it reads the build recipe
(`scripts/build-look-decoder.sh`) and the API image's stage as text, checks the script parses,
pins the setting `bench_look_decoder_bin`, and runs the recipe only as far as its refusals, with a
local tarball and a `curl` stand-in that records any call (so nothing is fetched and nothing is
built). The second runs the binary the setting names, argv only, and only when it is Solus's build
(its `-version` line carries the `-solus-look` tag); a development binary such as Ubuntu's is
skipped, since these checks describe Solus's build alone."""

import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from solus_api.core.config import Settings

_TLDB_REPO = Path(__file__).resolve().parents[3]
_TLDB_SCRIPT = _TLDB_REPO / "scripts" / "build-look-decoder.sh"
_TLDB_DOCKERFILE = _TLDB_REPO / "infrastructure" / "docker" / "api.Dockerfile"
_TLDB_ENV = "SOLUS_BENCH_LOOK_DECODER_BIN"
_TLDB_IMAGE_BIN = "/opt/solus/look-decoder/bin/ffmpeg"
_TLDB_IMAGE_DIR = "/opt/solus/look-decoder"
_TLDB_URL = "https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"
_TLDB_TIMEOUT_S = 10
_TLDB_LICENCE_SWITCHES = ("--enable-gpl", "--enable-version3", "--enable-nonfree", "--enable-lib")
_TLDB_BUILD_TOOLS = ("cc", "make", "tar", "xz", "sha256sum", "readelf", "strip")
#: The opt-in gate of the real-binary half. conftest removes every ambient `SOLUS_*` variable but
#: the test database and `SOLUS_LIVE_*`, so the setting's own variable never reaches a test.
_TLDB_LIVE_ENV = "SOLUS_LIVE_LOOK_DECODER_BIN"
_TLDB_NO_BINARY = "no decoder binary: SOLUS_LIVE_LOOK_DECODER_BIN is unset or names no file"
_TLDB_DEV_BINARY = (
    "a development binary (no -solus-look tag): these checks apply to Solus's build only"
)

# 1.22's frozen configure line, these arguments in this order.
_TLDB_CONFIGURE = (
    "--extra-version=solus-look",
    "--disable-everything",
    "--disable-autodetect",
    "--disable-network",
    "--disable-doc",
    "--disable-debug",
    "--disable-programs",
    "--enable-ffmpeg",
    "--disable-avdevice",
    "--disable-x86asm",
    "--enable-static",
    "--disable-shared",
    "--enable-decoder=h264",
    "--enable-parser=h264",
    "--enable-demuxer=h264",
    "--enable-encoder=mjpeg",
    "--enable-muxer=image2,image2pipe",
    "--enable-filter=select,scale,format,null,trim",
    "--enable-protocol=file,pipe",
)


# --- the script and the Dockerfile, read as text ------------------------------------------------


def _tldb_text() -> str:
    return _TLDB_SCRIPT.read_text(encoding="utf-8")


def _tldb_constant(name: str) -> str:
    match = re.search(rf'^{name}="?([^"\s]*)"?$', _tldb_text(), re.MULTILINE)
    assert match is not None, f"{name} is not assigned at column 0"
    return match.group(1)


def _tldb_array(name: str) -> list[str]:
    match = re.search(rf"^{name}=\(\n(.*?)^\)$", _tldb_text(), re.MULTILINE | re.DOTALL)
    assert match is not None, f"{name} is not a column-0 array"
    return shlex.split(match.group(1), comments=True)


def _tldb_logical_lines(text: str) -> list[str]:
    return text.replace("\\\n", " ").splitlines()


def _tldb_dockerfile() -> list[str]:
    return _TLDB_DOCKERFILE.read_text(encoding="utf-8").splitlines()


def _tldb_enabled_names() -> set[tuple[str, str]]:
    names: set[tuple[str, str]] = set()
    for arg in _TLDB_CONFIGURE:
        match = re.fullmatch(r"--enable-([a-z]+)=(.+)", arg)
        if match:
            names |= {(match.group(1), name) for name in match.group(2).split(",")}
    return names


def test_the_version_is_one_release_of_the_7_1_line() -> None:
    assert re.fullmatch(r"7\.1\.\d+", _tldb_constant("FFMPEG_VERSION"))


def test_the_hash_is_64_lowercase_hex_or_unpinned() -> None:
    value = _tldb_constant("FFMPEG_SHA256")
    assert value == "UNPINNED" or re.fullmatch(r"[0-9a-f]{64}", value)


def test_one_curl_call_over_https_from_the_one_pinned_url() -> None:
    calls = [
        line for line in _tldb_logical_lines(_tldb_text()) if re.search(r"(^|\s)curl\s+-", line)
    ]
    assert len(calls) == 1
    assert "--proto '=https'" in calls[0]
    assert '"$FFMPEG_URL"' in calls[0]
    assert _tldb_constant("FFMPEG_URL") == _TLDB_URL
    assert len(re.findall(r"https?://", _tldb_text())) == 1


def test_the_configure_array_is_the_frozen_line() -> None:
    assert _tldb_array("CONFIGURE_ARGS") == list(_TLDB_CONFIGURE)
    assert './configure "${CONFIGURE_ARGS[@]}"' in _tldb_text()


def test_no_licence_switch_appears_anywhere_in_the_script() -> None:
    text = _tldb_text()
    assert [switch for switch in _TLDB_LICENCE_SWITCHES if switch in text] == []


def test_the_name_check_looks_up_the_13_enabled_names() -> None:
    checks = [tuple(entry.split(":", 1)) for entry in _tldb_array("NAME_CHECKS")]
    assert len(checks) == 13
    assert set(checks) == _tldb_enabled_names()
    assert '"--list-${kind}s"' in _tldb_text()


def test_the_default_install_path_is_the_image_s_path() -> None:
    lines = _tldb_dockerfile()
    assert _tldb_constant("DEFAULT_DECODER_BIN") == _TLDB_IMAGE_BIN
    assert f"ENV {_TLDB_ENV}={_TLDB_IMAGE_BIN}" in lines
    assert f"COPY --from=look-decoder {_TLDB_IMAGE_DIR} {_TLDB_IMAGE_DIR}" in lines
    assert _TLDB_IMAGE_BIN.startswith(_TLDB_IMAGE_DIR + "/")


def test_the_image_stage_runs_the_recipe_before_the_final_stage() -> None:
    lines = _tldb_dockerfile()
    froms = [i for i, line in enumerate(lines) if line.startswith("FROM ")]
    stage = lines.index("FROM python:3.12-slim AS look-decoder")
    assert stage in froms and stage < froms[-1]
    body = lines[stage : froms[froms.index(stage) + 1]]
    assert "COPY scripts/build-look-decoder.sh /tmp/build-look-decoder.sh" in body
    assert f"RUN {_TLDB_ENV}={_TLDB_IMAGE_BIN} bash /tmp/build-look-decoder.sh" in body


def test_the_image_installs_the_decoder_before_user_solus() -> None:
    lines = _tldb_dockerfile()
    final = max(i for i, line in enumerate(lines) if line.startswith("FROM "))
    user = lines.index("USER solus")
    copy = lines.index(f"COPY --from=look-decoder {_TLDB_IMAGE_DIR} {_TLDB_IMAGE_DIR}")
    env = lines.index(f"ENV {_TLDB_ENV}={_TLDB_IMAGE_BIN}")
    assert final < copy < user and final < env < user


def test_the_script_parses_and_is_strict() -> None:
    text = _tldb_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "\nset -euo pipefail\n" in text and "\numask 022\n" in text
    assert "eval " not in text and "sh -c" not in text
    assert os.access(_TLDB_SCRIPT, os.X_OK)
    result = subprocess.run(  # noqa: S603 - argv only; `-n` reads, it runs nothing
        ["/bin/bash", "-n", str(_TLDB_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=_TLDB_TIMEOUT_S,
        check=False,
    )
    assert result.returncode == 0, result.stderr


# --- the setting -------------------------------------------------------------------------------


def _tldb_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, supabase_jwt_secret="dummy", database_url="sqlite+aiosqlite://"
    )


def test_the_setting_is_unset_until_named_and_a_blank_value_is_unset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(_TLDB_ENV, raising=False)
    assert _tldb_settings().bench_look_decoder_bin is None
    for blank in ("", "   "):
        monkeypatch.setenv(_TLDB_ENV, blank)
        assert _tldb_settings().bench_look_decoder_bin is None
    named = tmp_path / "no-such-binary"
    monkeypatch.setenv(_TLDB_ENV, str(named))
    assert _tldb_settings().bench_look_decoder_bin == named


def test_the_setting_s_name_does_not_name_the_program() -> None:
    assert [name for name in Settings.model_fields if "ffmpeg" in name] == []


# --- the recipe's refusals, run offline (a local tarball, a curl that records any call) ---------


def _tldb_run(script: Path, tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir(exist_ok=True)
    curl = fake_bin / "curl"
    curl.write_text(f'#!/bin/sh\ntouch "{tmp_path}/curl-was-called"\nexit 99\n', encoding="utf-8")
    curl.chmod(0o755)
    work_tmp = tmp_path / "tmpdir"
    work_tmp.mkdir(exist_ok=True)
    tarball = tmp_path / "empty.tar.xz"
    tarball.touch()
    base = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "LC_ALL": "C",
        "TMPDIR": str(work_tmp),
        "FFMPEG_TARBALL": str(tarball),
        _TLDB_ENV: str(tmp_path / "install" / "bin" / "ffmpeg"),
    }
    return subprocess.run(  # noqa: S603 - argv only, the pinned bash, no shell
        ["/bin/bash", str(script)],
        env={**base, **env},
        capture_output=True,
        text=True,
        timeout=_TLDB_TIMEOUT_S * 3,
        check=False,
    )


def _tldb_assert_nothing_done(tmp_path: Path) -> None:
    assert not (tmp_path / "curl-was-called").exists()
    assert not (tmp_path / "install").exists()
    assert list((tmp_path / "tmpdir").iterdir()) == []


@pytest.fixture
def _tldb_pinned_copy(tmp_path: Path) -> Iterator[Path]:
    """The recipe with a well-formed hash that no file has, in a directory outside the checkout."""
    if missing := [tool for tool in _TLDB_BUILD_TOOLS if shutil.which(tool) is None]:
        pytest.skip(f"the recipe's build tools are missing here: {', '.join(missing)}")
    copy = tmp_path / "recipe" / "build-look-decoder.sh"
    copy.parent.mkdir()
    pinned = re.sub(r"^FFMPEG_SHA256=.*$", f'FFMPEG_SHA256="{"0" * 64}"', _tldb_text(), flags=re.M)
    copy.write_text(pinned, encoding="utf-8")
    yield copy


def test_the_recipe_refuses_to_build_while_the_hash_is_unpinned(tmp_path: Path) -> None:
    unpinned = tmp_path / "unpinned.sh"
    text = re.sub(r"^FFMPEG_SHA256=.*$", 'FFMPEG_SHA256="UNPINNED"', _tldb_text(), flags=re.M)
    unpinned.write_text(text, encoding="utf-8")
    for script in (unpinned, _TLDB_SCRIPT):
        if script == _TLDB_SCRIPT and _tldb_constant("FFMPEG_SHA256") != "UNPINNED":
            continue
        result = _tldb_run(script, tmp_path)
        assert result.returncode == 2
        assert "the tarball hash is not pinned" in result.stderr
        _tldb_assert_nothing_done(tmp_path)


def test_a_mismatching_tarball_stops_before_anything_is_unpacked(
    tmp_path: Path, _tldb_pinned_copy: Path
) -> None:
    result = _tldb_run(_tldb_pinned_copy, tmp_path)
    assert result.returncode == 3
    assert "does not match" in result.stderr
    _tldb_assert_nothing_done(tmp_path)


@pytest.mark.parametrize("install", ["relative/bin/ffmpeg", "bin/ffmpeg"])
def test_an_install_path_that_is_not_absolute_is_refused(tmp_path: Path, install: str) -> None:
    result = _tldb_run(_TLDB_SCRIPT, tmp_path, **{_TLDB_ENV: install})
    assert result.returncode == 2
    assert "not absolute" in result.stderr
    _tldb_assert_nothing_done(tmp_path)


def test_an_install_path_inside_the_checkout_is_refused(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("no git here: the checkout cannot be found")
    inside = _TLDB_REPO / "build" / "look-decoder" / "bin" / "ffmpeg"
    result = _tldb_run(_TLDB_SCRIPT, tmp_path, **{_TLDB_ENV: str(inside)})
    assert result.returncode == 2
    assert "inside the git checkout" in result.stderr
    _tldb_assert_nothing_done(tmp_path)
    assert not (_TLDB_REPO / "build" / "look-decoder").exists()


# --- the binary half: Solus's build only -------------------------------------------------------


def _tldb_invoke(binary: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603 - argv only, the binary the setting names, no input
        [str(binary), "-hide_banner", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=_TLDB_TIMEOUT_S,
        check=False,
    )
    assert result.returncode == 0, f"{args} exited {result.returncode}"
    return result.stdout


@pytest.fixture(scope="module")
def _tldb_binary() -> Path:
    named = os.environ.get(_TLDB_LIVE_ENV, "").strip()
    binary = Path(named)
    if not named or not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.skip(_TLDB_NO_BINARY)
    first = _tldb_invoke(binary, "-version").splitlines()[0].split()
    if len(first) < 3 or not first[2].endswith("-solus-look"):
        pytest.skip(_TLDB_DEV_BINARY)
    return binary


def _tldb_after_rule(listing: str) -> list[str]:
    """The names of a `-decoders`/`-encoders`/`-demuxers`/`-muxers` listing: the second word of
    each line after the header's dashed rule."""
    lines = listing.splitlines()
    rule = next(i for i, line in enumerate(lines) if re.fullmatch(r"\s*-+\s*", line))
    return [line.split()[1] for line in lines[rule + 1 :] if len(line.split()) >= 2]


def _tldb_protocols(listing: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] = []
    for line in listing.splitlines():
        word = line.strip()
        if word in ("Input:", "Output:"):
            current = sections.setdefault(word.rstrip(":"), [])
        elif word and not word.endswith(":"):
            current.append(word)
    return sections


def test_the_build_has_no_network_and_no_licence_switch(_tldb_binary: Path) -> None:
    lines = _tldb_invoke(_tldb_binary, "-version").splitlines()
    conf = next(line for line in lines if line.startswith("configuration:"))
    assert "--disable-network" in conf
    assert [switch for switch in _TLDB_LICENCE_SWITCHES if switch in conf] == []


def test_the_build_is_lgpl_2_1_or_later(_tldb_binary: Path) -> None:
    licence = " ".join(_tldb_invoke(_tldb_binary, "-L").split())
    assert "GNU Lesser General Public License" in licence
    assert "version 2.1" in licence and "any later version" in licence


def test_the_build_holds_exactly_its_codecs_and_formats(_tldb_binary: Path) -> None:
    assert _tldb_after_rule(_tldb_invoke(_tldb_binary, "-decoders")) == ["h264"]
    assert _tldb_after_rule(_tldb_invoke(_tldb_binary, "-encoders")) == ["mjpeg"]
    assert _tldb_after_rule(_tldb_invoke(_tldb_binary, "-demuxers")) == ["h264"]
    assert sorted(_tldb_after_rule(_tldb_invoke(_tldb_binary, "-muxers"))) == [
        "image2",
        "image2pipe",
    ]


def test_the_build_reads_and_writes_files_and_pipes_only(_tldb_binary: Path) -> None:
    protocols = _tldb_protocols(_tldb_invoke(_tldb_binary, "-protocols"))
    assert sorted(protocols.get("Input", [])) == ["file", "pipe"]
    assert sorted(protocols.get("Output", [])) == ["file", "pipe"]


def test_the_build_has_select_and_scale_and_no_filter_that_opens_a_file(
    _tldb_binary: Path,
) -> None:
    words = {
        word
        for line in _tldb_invoke(_tldb_binary, "-filters").splitlines()
        for word in line.split()
    }
    assert {"select", "scale"} <= words
    assert not {"movie", "amovie"} & words
