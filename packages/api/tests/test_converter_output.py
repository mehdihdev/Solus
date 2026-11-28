"""SOLUSDEV-330 P6-11: the parent validates the child's output directory as untrusted (P6 spec 1.7).
The child's own output on the plain fixture is made once (in-process, `convert()`), copied for each
test and forged; each forgery is `converter_failed`, logged once with the check's fixed name and no
byte of the forged file (caplog).
"""

from __future__ import annotations

import builtins
import io
import json
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from mcap.reader import SeekingReader
from mcap.writer import CompressionType, Writer
from solus_api.livebench.recordings import convert_child as cc
from solus_api.livebench.recordings import converter as cv
from solus_api.livebench.recordings import import_types as it

_TCVO_FIXTURES = Path(__file__).parent / "fixtures" / "recordings"
_TCVO_BAD_NAMES = ("/a\nb", "/a\x00b", "<script>", "/a b", "/aéb")

_Forged = tuple[Path, UUID]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> _Forged:
    out, run_id = tmp_path_factory.mktemp("tcvo") / "out", uuid4()
    assert cc.convert(_TCVO_FIXTURES / "bench_mcap_plain.mcap", out, run_id, "mcap") == 0
    return out, run_id


@pytest.fixture
def forged(template: _Forged, tmp_path: Path) -> _Forged:
    out = tmp_path / "out"
    shutil.copytree(template[0], out)
    os.chmod(out, 0o700)
    return out, template[1]


def _tcvo_json(out: Path, name: str) -> Any:
    return json.loads((out / name).read_bytes())


def _tcvo_put(out: Path, name: str, data: Any) -> None:
    (out / name).write_text(json.dumps(data))


def _tcvo_edit(out: Path, name: str, change: Callable[[Any], None]) -> None:
    data = _tcvo_json(out, name)
    change(data)
    _tcvo_put(out, name, data)


def _tcvo_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture, check: str, *hidden: str
) -> None:
    caplog.set_level(logging.DEBUG)
    out, run_id = forged
    assert cv._cv_checked(cv._cv_place(out), run_id) is None
    said = [r.getMessage() for r in caplog.records]  # L1b: the check word is in the message
    refused = [m for m in said if m.startswith("recording output refused: ")]
    assert [m.rpartition(" check=")[2] for m in refused] == [check]
    for record in caplog.records:
        for value in hidden:
            assert value not in record.getMessage()
            assert value not in repr(record.__dict__)


def _tcvo_segment(forged: _Forged) -> Path:
    return forged[0] / f"{forged[1]}-00000.mcap"


def _tcvo_sensor(forged: _Forged, kind: str) -> tuple[int, Path]:
    result = _tcvo_json(forged[0], "result.json")
    at = next(i for i, s in enumerate(result["sensors"]) if s["kind"] == kind)
    return at, forged[0] / result["sensors"][at]["segment"]["file"]


# ── what the child wrote ─────────────────────────────────────────────────────────────────────


def test_the_childs_own_output_is_accepted(forged: _Forged) -> None:
    answer = cv._cv_checked(cv._cv_place(forged[0]), forged[1])
    assert isinstance(answer, cv.Converted)
    assert answer.out_dir == forged[0]
    assert answer.result.sensor_devices is not None


def test_sensor_devices_none_is_accepted_with_no_sum_check(forged: _Forged) -> None:
    _tcvo_edit(forged[0], "result.json", lambda r: r.update(sensor_devices=None))
    answer = cv._cv_checked(cv._cv_place(forged[0]), forged[1])
    assert isinstance(answer, cv.Converted)
    assert answer.result.sensor_devices is None


# ── the directory ────────────────────────────────────────────────────────────────────────────


def _tcvo_extra_file(f: _Forged) -> None:
    (f[0] / "notes.txt").write_bytes(b"x")


def _tcvo_unlisted_segment(f: _Forged) -> None:
    shutil.copyfile(_tcvo_segment(f), f[0] / f"{f[1]}-00009.mcap")


def _tcvo_symlink(f: _Forged) -> None:
    segment = _tcvo_segment(f)
    elsewhere = f[0].parent / "elsewhere.mcap"
    segment.rename(elsewhere)
    segment.symlink_to(elsewhere)


def _tcvo_subdirectory(f: _Forged) -> None:
    (f[0] / "sub").mkdir()


def _tcvo_bad_segment_name(f: _Forged) -> None:
    _tcvo_segment(f).rename(f[0] / f"{f[1]}-0000.mcap")


def _tcvo_many_files(f: _Forged) -> None:
    for i in range(it.CHILD_OUTPUT_MAX_FILES + 1 - len(os.listdir(f[0]))):
        (f[0] / f"e{i:05d}").touch()


@pytest.mark.parametrize(
    ("forge", "check"),
    [
        (_tcvo_extra_file, "directory"),
        (_tcvo_unlisted_segment, "listed"),
        (_tcvo_symlink, "directory"),
        (_tcvo_subdirectory, "directory"),
        (_tcvo_bad_segment_name, "directory"),
        (_tcvo_many_files, "files"),
    ],
)
def test_the_directory_holds_only_the_childs_names(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    forge: Callable[[_Forged], None],
    check: str,
) -> None:
    forge(forged)
    _tcvo_refused(forged, caplog, check)


@pytest.mark.skipif(os.getuid() != 0, reason="only root can give a file another owner")
def test_a_file_another_uid_owns_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    os.chown(_tcvo_segment(forged), 65534, 65534)
    _tcvo_refused(forged, caplog, "directory")


def test_a_segment_past_24_mib_is_refused_before_it_is_read(
    forged: _Forged, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    segment = _tcvo_segment(forged)
    os.truncate(segment, it.CHILD_FILE_BYTES + 1)
    opened: list[str] = []
    real_os_open, real_open = os.open, builtins.open

    def os_open(path: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(str(path))
        return real_os_open(path, *args, **kwargs)

    def any_open(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", any_open)
    _tcvo_refused(forged, caplog, "size")
    assert str(segment) not in opened


def test_a_manifest_past_8_mib_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    os.truncate(forged[0] / "manifest.json", it.CHILD_MANIFEST_MAX_BYTES + 1)
    _tcvo_refused(forged, caplog, "size")


def test_a_manifest_parse_manifest_refuses_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    _tcvo_put(forged[0], "manifest.json", {"version": 3, "forged": "<script>"})
    _tcvo_refused(forged, caplog, "manifest", "<script>")


# ── what the files list ──────────────────────────────────────────────────────────────────────


def _tcvo_foreign_id(f: _Forged) -> None:
    _tcvo_edit(f[0], "manifest.json", lambda m: m["segments"][0].update(artifact_id=str(uuid4())))


def _tcvo_foreign_sensor_id(f: _Forged) -> None:
    _tcvo_edit(f[0], "manifest.json", lambda m: m["sensors"][0].update(artifact_id=str(uuid4())))


def _tcvo_listed_twice(f: _Forged) -> None:
    _tcvo_edit(f[0], "result.json", lambda r: r.update(segments=r["segments"] * 2))


def _tcvo_device_unlisted(f: _Forged) -> None:
    _tcvo_edit(f[0], "manifest.json", lambda m: m["devices"].remove("/scan"))


def _tcvo_channels_unlike_devices(f: _Forged) -> None:
    def drop(result: Any) -> None:
        result["channels"] = [c for c in result["channels"] if c["device_id"] != "/cmd_vel"]

    _tcvo_edit(f[0], "result.json", drop)


def _tcvo_kind_of(kind: str, becomes: str) -> Callable[[_Forged], None]:
    """The channel row of the first `kind` sensor's device says `becomes` (a scalar device that
    claims camera or scan frames, the case a parser once made by merging two topics)."""

    def forge(f: _Forged) -> None:
        def change(result: Any) -> None:
            device = next(s["device_id"] for s in result["sensors"] if s["kind"] == kind)
            channel = next(c for c in result["channels"] if c["device_id"] == device)
            channel.update(kind=becomes, reason="undecodable" if becomes == "raw" else None)

        _tcvo_edit(f[0], "result.json", change)

    return forge


def _tcvo_count_differs(f: _Forged) -> None:
    def more(result: Any) -> None:
        result["segments"][0]["message_count"] += 1

    _tcvo_edit(f[0], "result.json", more)


def _tcvo_totals_differ(f: _Forged) -> None:
    def more(result: Any) -> None:
        result["sensor_devices"][0]["bytes"] += 1

    _tcvo_edit(f[0], "result.json", more)


def _tcvo_totals_twice(f: _Forged) -> None:
    def twice(result: Any) -> None:
        first = result["sensor_devices"][0]
        result["sensor_devices"] = [first, {**first, "bytes": 0}, *result["sensor_devices"][1:]]

    _tcvo_edit(f[0], "result.json", twice)


def _tcvo_33_totals(f: _Forged) -> None:
    def many(result: Any) -> None:
        result["sensor_devices"] = [{"device_id": f"/d{i}", "bytes": 0} for i in range(33)]

    _tcvo_edit(f[0], "result.json", many)


def _tcvo_zstd(f: _Forged) -> None:
    at, path = _tcvo_sensor(f, "camera")
    reader = SeekingReader(io.BytesIO(path.read_bytes()))
    messages = [(c.topic, c.message_encoding, m) for _s, c, m in reader.iter_messages()]
    path.unlink()
    with path.open("wb") as stream:
        writer = Writer(stream, compression=CompressionType.ZSTD)
        writer.start()
        channel = writer.register_channel(messages[0][0], messages[0][1], schema_id=0)
        for _topic, _encoding, m in messages:
            writer.add_message(channel, m.log_time, m.data, m.publish_time)
        writer.finish()
    size = path.stat().st_size

    def resize(result: Any) -> None:
        sensor = result["sensors"][at]
        totals = next(d for d in result["sensor_devices"] if d["device_id"] == sensor["device_id"])
        totals["bytes"] += size - sensor["segment"]["bytes"]
        sensor["segment"]["bytes"] = size

    _tcvo_edit(f[0], "result.json", resize)


@pytest.mark.parametrize(
    ("forge", "check"),
    [
        (_tcvo_foreign_id, "ids"),
        (_tcvo_foreign_sensor_id, "ids"),
        (_tcvo_listed_twice, "listed"),
        (_tcvo_device_unlisted, "sensor_device"),
        (_tcvo_channels_unlike_devices, "channels"),
        (_tcvo_kind_of("camera", "scalar"), "sensor_kind"),
        (_tcvo_kind_of("lidar", "camera"), "sensor_kind"),
        (_tcvo_kind_of("camera", "raw"), "sensor_kind"),
        (_tcvo_count_differs, "telemetry"),
        (_tcvo_zstd, "sensor"),
        (_tcvo_totals_differ, "totals"),
        (_tcvo_totals_twice, "totals"),
        (_tcvo_33_totals, "result"),
    ],
)
def test_what_the_files_list_agrees_with_the_files(
    forged: _Forged,
    caplog: pytest.LogCaptureFixture,
    forge: Callable[[_Forged], None],
    check: str,
) -> None:
    forge(forged)
    _tcvo_refused(forged, caplog, check)


# ── the names and codecs the child states ────────────────────────────────────────────────────


@pytest.mark.parametrize("value", _TCVO_BAD_NAMES)
@pytest.mark.parametrize("field", ["topic", "type", "device_id"])
def test_a_forged_channel_name_is_refused_and_never_logged(
    forged: _Forged, caplog: pytest.LogCaptureFixture, field: str, value: str
) -> None:
    _tcvo_edit(forged[0], "result.json", lambda r: r["channels"][0].update({field: value}))
    _tcvo_refused(forged, caplog, "result", value)


def test_a_signal_name_with_a_quote_is_refused(
    forged: _Forged, caplog: pytest.LogCaptureFixture
) -> None:
    def quote(result: Any) -> None:
        channel = next(c for c in result["channels"] if c["signals"])
        channel["signals"][0] = 'volt"age'

    _tcvo_edit(forged[0], "result.json", quote)
    _tcvo_refused(forged, caplog, "result", 'volt"age')


@pytest.mark.parametrize(
    ("kind", "codec"),
    [("camera", "text/html"), ("camera", "avc1.zz0000"), ("lidar", "image/jpeg")],
)
def test_a_forged_codec_is_refused_and_never_logged(
    forged: _Forged, caplog: pytest.LogCaptureFixture, kind: str, codec: str
) -> None:
    at, _ = _tcvo_sensor(forged, kind)
    _tcvo_edit(forged[0], "result.json", lambda r: r["sensors"][at]["sensor"].update(codec=codec))
    _tcvo_refused(forged, caplog, "result", codec)
