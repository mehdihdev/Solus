"""SOLUSDEV-250 Phase 2: the sketch print-order repo-config parser. A flat print sequence in
`loop()` / `while True:` names the channels of a bare-board float stream; any print under a
branch is a refusal, never a guess."""

from pathlib import Path

import pytest
from livebench.hardware.channel import TransportRegistry
from livebench.hardware.driver import DriverRegistry
from livebench.hardware.interrogator import InterrogatorRegistry
from livebench.hardware.registries import Registries
from livebench.hardware.repo_config import RepoConfigMatch, RepoParserRegistry, scan_repo
from livebench.plugins import load_all
from livebench.plugins.arduino.sketch_parser import SketchConfigParser

FIXTURES = Path(__file__).with_name("fixtures")


def _scan(root: Path) -> list:  # type: ignore[type-arg]
    registry = RepoParserRegistry()
    registry.register(SketchConfigParser)
    return scan_repo(root, registry)


def test_arduino_sketch_names_channels_in_print_order() -> None:
    (match,) = _scan(FIXTURES / "sketch_arduino")
    assert match.config_id == "sketch:car.ino" and match.label == "car.ino"
    assert match.parser_id == "sketch-print-order"
    assert match.protocol_hint == "raw-lines"
    assert [(p.name, p.address) for p in match.parts] == [
        ("motorL", "0"),
        ("motorR", "1"),
        ("dist", "2"),
        ("batt", "3"),
    ]
    assert match.params == {"baud": 115200, "declared_hz": pytest.approx(50.0)}


def test_micropython_sketch_names_channels_in_print_order() -> None:
    (match,) = _scan(FIXTURES / "sketch_micropython")
    assert match.config_id == "sketch:main.py"
    assert [p.name for p in match.parts] == ["motor_l", "motor_r", "dist", "batt"]
    assert match.params["declared_hz"] == pytest.approx(50.0)


def test_a_branch_dependent_print_order_is_refused() -> None:
    assert _scan(FIXTURES / "sketch_arduino_branchy") == []


def test_a_non_identifier_print_argument_is_refused(tmp_path: Path) -> None:
    (tmp_path / "s.ino").write_text(
        "void setup() { Serial.begin(9600); }\n"
        "void loop() { Serial.print(x*2); Serial.print(','); Serial.println(y); delay(10); }\n"
    )
    assert _scan(tmp_path) == []


def test_python_f_string_fields_and_sleep_are_read(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text(
        'while True:\n    print(f"{a},{b}", c)\n    time.sleep(0.1)\n'
    )
    (match,) = _scan(tmp_path)
    assert [p.name for p in match.parts] == ["a", "b", "c"]
    assert match.params["declared_hz"] == pytest.approx(10.0)


def test_printf_identifier_args_are_channels(tmp_path: Path) -> None:
    (tmp_path / "s.cpp").write_text(
        'void loop() { Serial.printf("%d,%d\\n", left, right); delay(50); }\n'
    )
    (match,) = _scan(tmp_path)
    assert [p.name for p in match.parts] == ["left", "right"]
    assert match.params == {"declared_hz": pytest.approx(20.0)}


def test_a_loop_without_prints_is_no_match(tmp_path: Path) -> None:
    (tmp_path / "s.ino").write_text("void loop() { delay(10); }\n")
    assert _scan(tmp_path) == []


def test_the_plugin_roster_registers_the_sketch_parser() -> None:
    registries = Registries(TransportRegistry(), DriverRegistry(), InterrogatorRegistry())
    load_all(registries)
    assert registries.repo_parsers.get("sketch-print-order").parser_id == "sketch-print-order"


# ── review fixes: one hostile file skips only itself; names and ids are bounded ─

GOOD_SKETCH = (
    "void setup() { Serial.begin(9600); }\nvoid loop() { Serial.println(x); delay(10); }\n"
)


def test_a_pathologically_nested_file_is_refused_and_skips_only_itself(tmp_path: Path) -> None:
    (tmp_path / "good.ino").write_text(GOOD_SKETCH)
    # 3000 nested plain blocks: a flat, static print order on paper — past the depth cap the
    # walk refuses the file rather than chew through it, and its neighbour still matches.
    (tmp_path / "hostile.ino").write_text(
        "void loop() { " + "{" * 3000 + "Serial.println(x);" + "}" * 3000 + " }\n"
    )
    assert [m.config_id for m in _scan(tmp_path)] == ["sketch:good.ino"]


def test_a_dangling_symlink_skips_only_itself(tmp_path: Path) -> None:
    good = tmp_path / "good.ino"
    good.write_text(GOOD_SKETCH)
    gone = tmp_path / "gone.ino"
    gone.symlink_to(tmp_path / "missing.ino")
    matches = SketchConfigParser().scan(tmp_path, [gone, good])
    assert [m.config_id for m in matches] == ["sketch:good.ino"]


def test_only_a_serial_begin_sets_the_baud_and_never_unsets_it(tmp_path: Path) -> None:
    (tmp_path / "s.ino").write_text(
        "void setup() { Serial.begin(115200); Wire.begin(); }\nvoid loop() { Serial.println(x); }\n"
    )
    (match,) = _scan(tmp_path)
    assert match.params["baud"] == 115200


def test_an_absurd_identifier_refuses_the_file(tmp_path: Path) -> None:
    (tmp_path / "s.ino").write_text(f"void loop() {{ Serial.println({'a' * 5000}); }}\n")
    assert _scan(tmp_path) == []


def test_a_config_id_past_the_bound_is_refused_not_truncated(tmp_path: Path) -> None:
    deep = tmp_path / ("d" * 100) / ("e" * 100) / ("f" * 100)
    deep.mkdir(parents=True)
    (deep / "s.ino").write_text(GOOD_SKETCH)
    assert _scan(tmp_path) == []


# ── SOLUSDEV-326 P5: supplied bytes (a workspace sketch read through the companion) ──

NANO_SENSORS = (
    b"float temp_c = 0, light = 0, pot = 0;\n"
    b"void setup() { Serial.begin(57600); }\n"
    b"void loop() {\n"
    b"  Serial.print(temp_c); Serial.print(',');\n"
    b"  Serial.print(light); Serial.print(',');\n"
    b"  Serial.println(pot);\n"
    b"  delay(100);\n"
    b"}\n"
)


def _bytes(
    source: bytes, *, suffix: str = ".ino", ref: str = "nano_sensors.ino"
) -> list[RepoConfigMatch]:
    return SketchConfigParser().extract_bytes(source, suffix=suffix, source_ref=ref)


def test_supplied_sketch_bytes_name_the_channels_in_print_order() -> None:
    (match,) = _bytes(NANO_SENSORS)
    assert match.config_id == "sketch:nano_sensors.ino"
    assert match.label == match.source == "nano_sensors.ino"
    assert match.parser_id == "sketch-print-order" and match.names_by_print_order
    assert match.protocol_hint == "raw-lines"
    assert [(p.name, p.address) for p in match.parts] == [
        ("temp_c", "0"),
        ("light", "1"),
        ("pot", "2"),
    ]
    assert match.params == {"baud": 57600, "declared_hz": pytest.approx(10.0)}


def test_the_api_knows_the_parser_by_its_own_id() -> None:
    """The lone-board card says a sketch named the channels by this id on the wire."""
    from solus_api.hardware.sketch_sources import PRINT_ORDER_PARSER

    assert PRINT_ORDER_PARSER == SketchConfigParser.parser_id


def test_supplied_micropython_bytes_are_read_by_their_suffix() -> None:
    (match,) = _bytes(b"while True:\n    print(a, b)\n", suffix=".py", ref="main.py")
    assert [p.name for p in match.parts] == ["a", "b"]


def test_supplied_bytes_that_print_under_a_branch_give_nothing() -> None:
    branchy = b"void loop() { if (x) { Serial.println(x); } Serial.println(y); }\n"
    assert _bytes(branchy) == []


@pytest.mark.parametrize(
    ("source", "suffix"),
    [
        (b"//" + b"x" * (512 * 1024) + b"\n" + NANO_SENSORS, ".ino"),  # past the byte bound
        (b"void loop() { Serial.println(\xff\xfe); }\n", ".ino"),  # not UTF-8
        (NANO_SENSORS, ".json"),  # not a sketch suffix
        (NANO_SENSORS, ".INO"),
        ("void loop() { Serial.println(x); }", ".ino"),  # text, not bytes
        (b"void loop() { " + b"{" * 3000 + b"Serial.println(x);" + b"}" * 3000 + b" }\n", ".ino"),
        (NANO_SENSORS.replace(b"57600", b"1e999"), ".ino"),  # a baud no integer holds
        (NANO_SENSORS.replace(b"57600", b"inf"), ".ino"),
        (NANO_SENSORS.replace(b"57600", b"infinity"), ".ino"),
    ],
    ids=[
        "oversized",
        "undecodable",
        "other suffix",
        "upper suffix",
        "not bytes",
        "nested",
        "1e999 baud",
        "inf baud",
        "infinity baud",
    ],
)
def test_supplied_bytes_the_parser_cannot_read_give_nothing_and_never_raise(
    source: bytes, suffix: str
) -> None:
    assert _bytes(source, suffix=suffix) == []


def test_a_sketch_with_an_infinite_baud_skips_only_itself_on_a_members_inspection() -> None:
    """P5-T11 review: `Serial.begin(inf)` raised OverflowError out of the parser, so one
    workspace sketch failed every inspection of its member."""
    from livebench.hardware.repo_config import parse_repo_sources

    from livebench import local

    registry = RepoParserRegistry()
    registry.register(SketchConfigParser)
    hostile = {
        "source_ref": "hostile.ino",
        "suffix": ".ino",
        "content": NANO_SENSORS.replace(b"57600", b"inf"),
    }
    good = {"source_ref": "nano_sensors.ino", "suffix": ".ino", "content": NANO_SENSORS}

    for matches in (
        parse_repo_sources([hostile, good], registry),
        local._repo_configs(None, [hostile, good], registry, member="member"),
    ):
        assert [match.label for match in matches] == ["nano_sensors.ino"]
        assert [part.name for part in matches[0].parts] == ["temp_c", "light", "pot"]


def test_a_supplied_config_id_past_the_bound_is_refused_not_truncated() -> None:
    assert _bytes(NANO_SENSORS, ref="s" * 250 + ".ino") == []
    assert len(_bytes(NANO_SENSORS, ref="s" * 245 + ".ino")) == 1
