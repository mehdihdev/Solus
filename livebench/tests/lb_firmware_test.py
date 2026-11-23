"""RBT-02: firmware idiom extraction — provenance-exact, medium confidence, no hardware."""

import os
from pathlib import Path

import pytest
from livebench.recognition.firmware import FirmwareFinding, extract_firmware_findings
from solus_api.fingerprint.contract import MatchState, Modality

ARDUINO_SKETCH = """\
#include <Servo.h>

#define WRIST_PIN 5
const int basePin = 3;
const float MOTOR_KV = 920.0;

Servo servo_elbow;
Servo gripper;

void setup() {
  servo_elbow.attach(9);
  gripper.attach(WRIST_PIN);  // symbolic arg: the attach is recorded without a pin number
}
"""

MICROPYTHON = """\
from machine import Pin, PWM

ELBOW_PIN = 7
servo_wrist = PWM(Pin(12))
lift_motor = Servo(Pin(4))
"""


def write_repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "arm.ino").write_text(ARDUINO_SKETCH)
    (tmp_path / "src" / "boot.py").write_text(MICROPYTHON)
    (tmp_path / "README.md").write_text("# not firmware")
    return tmp_path


class TestExtraction:
    def test_attach_calls_with_numeric_pins_and_provenance(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))

        attach = [f for f in findings if f.kind == "attach_call" and f.pin is not None]
        elbow = next(f for f in attach if f.name == "servo_elbow")
        assert elbow.pin == 9
        assert elbow.file.endswith("src/arm.ino")
        assert elbow.line == 11
        assert elbow.language == "cpp"
        assert elbow.name_hint == "elbow"

    def test_symbolic_attach_recorded_without_a_guessed_pin(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))

        gripper = next(f for f in findings if f.name == "gripper" and f.kind == "attach_call")
        assert gripper.pin is None  # WRIST_PIN is a symbol; resolving it is not guessing

    def test_pin_constants_from_both_languages(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))
        constants = {f.name: f.pin for f in findings if f.kind == "pin_constant"}

        assert constants["WRIST_PIN"] == 5
        assert constants["basePin"] == 3
        assert constants["ELBOW_PIN"] == 7

    def test_micropython_pwm_and_servo_attachments(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))
        attach = {f.name: f.pin for f in findings if f.kind == "attach_call"}

        assert attach["servo_wrist"] == 12
        assert attach["lift_motor"] == 4

    def test_motor_constants_are_captured(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))

        kv = next(f for f in findings if f.name == "MOTOR_KV")
        assert kv.kind == "motor_constant"
        assert kv.value == 920.0

    def test_evidence_is_firmware_symbol_at_medium_confidence(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))

        for finding in findings:
            match = finding.evidence
            assert match.modality is Modality.FIRMWARE_SYMBOL
            assert match.state is MatchState.LOW_CONFIDENCE
            assert match.confidence == 0.55
            assert "line" in match.evidence
            assert "code intent" in match.evidence["note"]

    def test_repo_with_no_firmware_returns_empty_not_error(self, tmp_path: Path) -> None:
        (tmp_path / "README.md").write_text("# docs only")
        assert extract_firmware_findings(tmp_path) == []

    def test_malformed_cpp_is_skipped_never_fatal(self, tmp_path: Path) -> None:
        (tmp_path / "broken.cpp").write_text("void { {{{ ??? ")
        (tmp_path / "ok.ino").write_text("Servo s;\nvoid setup() { s.attach(2); }\n")

        findings = extract_firmware_findings(tmp_path)

        assert [f.pin for f in findings if f.kind == "attach_call"] == [2]

    def test_oversized_files_are_skipped(self, tmp_path: Path) -> None:
        (tmp_path / "huge.cpp").write_text("// " + "x" * 3_000_000)
        assert extract_firmware_findings(tmp_path) == []


class TestTenancyBoundary:
    """RBT-02's hard line: the IDIOM is tool knowledge; the INSTANCE is customer content.

    The emission half is deferred until LANE 0 amends CTR-05 (ToolFamily has no firmware
    value today) — these tests prove the boundary is structurally closed meanwhile.
    """

    def test_ctr05_cannot_name_a_firmware_tool_family_today(self) -> None:
        from solus_api.contracts.tool_knowledge import ToolFamily

        with pytest.raises(ValueError):
            ToolFamily("arduino_servo_library")
        assert all("firmware" not in member.value for member in ToolFamily)

    def test_this_module_has_no_path_to_the_knowledge_store(self) -> None:
        # No import, no emission API: an instance-level fact (pin 9 → elbow) cannot
        # leave this module as a pattern, because no code path exists to carry it.
        import livebench.recognition.firmware as firmware_module

        source = Path(firmware_module.__file__).read_text()
        imports = [
            line for line in source.splitlines() if line.strip().startswith(("import ", "from "))
        ]
        assert not any("tool_knowledge" in line for line in imports), (
            "the firmware extractor must never import the knowledge-store boundary"
        )

    def test_findings_are_instance_shaped_not_pattern_shaped(self, tmp_path: Path) -> None:
        findings = extract_firmware_findings(write_repo(tmp_path))

        # Every finding names a concrete file in a concrete repo — customer content
        # by construction, which is exactly what CTR-05's vendor-text rules reject.
        assert all(isinstance(f, FirmwareFinding) and f.file for f in findings)


class TestPathTraversal:
    """Security (both reviews, CRITICAL): a connector-supplied checkout is untrusted;
    a symlink must never read a file outside the scanned root."""

    def test_symlinked_file_pointing_outside_root_is_not_read(self, tmp_path: Path) -> None:
        secret = tmp_path / "secret_outside.cpp"
        secret.write_text("const int AWS_SECRET_PIN = 133742;\n")
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "real.ino").write_text("Servo s;\nvoid setup() { s.attach(2); }\n")
        os.symlink(secret, repo / "looks_like_firmware.cpp")

        findings = extract_firmware_findings(repo)

        assert all("AWS_SECRET_PIN" != f.name for f in findings)
        assert [f.pin for f in findings if f.kind == "attach_call"] == [2]

    def test_symlinked_directory_is_not_followed(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "leak.cpp").write_text("const int LEAK_PIN = 999;\n")
        repo = tmp_path / "repo2"
        repo.mkdir()
        os.symlink(outside, repo / "linked")

        findings = extract_firmware_findings(repo)

        assert findings == []


def test_bus_analog_and_include_ast_findings_preserve_intent_only() -> None:
    root = Path(__file__).parent / "fixtures" / "topology_firmware"
    findings = extract_firmware_findings(root)
    assert {f.name for f in findings if f.kind == "library_include"} == {"Wire.h", "Servo.h"}
    buses = [f for f in findings if f.kind == "bus_begin"]
    assert len(buses) == 1 and buses[0].name == "Wire"
    analog = [f for f in findings if f.kind == "analog_read"]
    assert {f.pin_ref for f in analog} == {"A0", "2"}
    assert {f.pin for f in analog} == {None, 2}
    attach = next(f for f in findings if f.kind == "attach_call")
    assert attach.pin is None and attach.pin_ref == "ELBOW_PIN"


def test_firmware_bytes_are_pure_and_source_is_opaque(monkeypatch: pytest.MonkeyPatch) -> None:
    from livebench.recognition.firmware import extract_firmware_bytes

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("bytes parser attempted I/O")

    monkeypatch.setattr(Path, "read_bytes", refuse)
    monkeypatch.setattr(Path, "read_text", refuse)
    monkeypatch.setattr("subprocess.run", refuse)
    found = extract_firmware_bytes(ARDUINO_SKETCH.encode(), suffix=".ino", source_ref="review:abc")
    assert found and all(f.file == "review:abc" for f in found)
    assert next(f for f in found if f.name == "servo_elbow").pin == 9
    assert extract_firmware_bytes(b"// empty\n", suffix=".ino", source_ref="review:abc") == []


GOAL_SKETCH = """\
void setGoalPositionDeg(int address, int goal);

void loop() {
  setGoalPositionDeg(3, 200);
  bus.setTargetDeg(0x05, -90);
  writePosition(2, 2.5f);
  setGoal(4, target);
  Wire.write(0x01);
  digitalWrite(13, 1);
  // setGoalPositionDeg(3, 90);
}
"""


def test_goal_calls_carry_the_bus_address_and_the_literal_goal() -> None:
    """SOLUSDEV-321 P3-T2: `write*` / `setGoal*` / `setTarget*` with a numeric first argument is a
    goal call — the address, and the literal after it (None when the goal is not a literal)."""
    from livebench.recognition.firmware import extract_firmware_bytes

    found = extract_firmware_bytes(GOAL_SKETCH.encode(), suffix=".ino", source_ref="review:goal")

    goals = {(f.name, f.pin, f.value, f.line, f.pin_ref) for f in found if f.kind == "goal_call"}
    assert goals == {
        ("setGoalPositionDeg", 3, 200.0, 4, "3"),
        ("setTargetDeg", 5, -90.0, 5, "0x05"),
        ("writePosition", 2, 2.5, 6, "2"),
        ("setGoal", 4, None, 7, "4"),
    }
    assert all(f.language == "cpp" and f.file == "review:goal" for f in found)


def test_a_goal_past_the_address_bounds_is_no_goal_and_never_fails_the_file() -> None:
    from livebench.recognition.firmware import extract_firmware_bytes

    source = b"void f() { setGoal(0x1FFFFFFFFF, 5); setTarget(1, 1e400); writeByte(7); }\n"
    found = extract_firmware_bytes(source, suffix=".ino", source_ref="review:goal")

    assert [(f.pin, f.value) for f in found if f.kind == "goal_call"] == [(1, None)]


def test_a_file_full_of_goal_calls_still_yields_its_attach_calls() -> None:
    """M11: goal calls have their own cap and never count toward the file's finding budget, so a
    register-heavy sketch keeps its attach calls; goals fill only the room the other findings
    leave, so the rows stay within the review's row cap."""
    from livebench.recognition.firmware import (
        MAX_EXTRACTION_FINDINGS,
        MAX_GOAL_FINDINGS,
        extract_firmware_bytes,
    )

    goals = "".join(f"setGoal(1, {n}); " for n in range(300))
    source = f"void f() {{ a.attach(3); {goals}b.attach(5); }}\n".encode()
    crowded = f"void f() {{ {'s.attach(1); ' * 250}{goals}}}\n".encode()

    found = extract_firmware_bytes(source, suffix=".ino", source_ref="review:goal")
    full = extract_firmware_bytes(crowded, suffix=".ino", source_ref="review:goal")

    assert [f.pin for f in found if f.kind == "attach_call"] == [3, 5]
    assert sum(f.kind == "goal_call" for f in found) == MAX_GOAL_FINDINGS
    assert len(full) == MAX_EXTRACTION_FINDINGS
    assert sum(f.kind == "attach_call" for f in full) == 250


@pytest.mark.parametrize(
    "source,suffix,ref",
    [
        (b"x" * (256 * 1024 + 1), ".ino", "review:abc"),
        (bytes([255]), ".ino", "review:abc"),
        (b"void { ???", ".ino", "review:abc"),
        (b"", ".exe", "review:abc"),
        (b"", ".ino", "/home/private/sketch.ino"),
        (b"", ".ino", "x" * 513),
        (b"void setup(){" + b"s.attach(1);" * 257 + b"}", ".ino", "review:abc"),
    ],
    ids=lambda value: f"bytes-{len(value)}" if isinstance(value, bytes) else str(value)[:40],
)
def test_firmware_bytes_refuse_invalid_inputs(source: bytes, suffix: str, ref: str) -> None:
    from livebench.recognition.firmware import extract_firmware_bytes

    with pytest.raises(ValueError):
        extract_firmware_bytes(source, suffix=suffix, source_ref=ref)


BOARD_SKETCH = """\
#include <STM32_CAN.h>
#define ISENSE_PIN PB1  // shunt amplifier output
const int TEMP_PIN = PA3;
#define ISENSE_GAIN 20
STM32_CAN Can;

void setup() {
  Can.begin(1000000);
  FDCAN1.begin(500000);
}
"""


def _bytes(text: str) -> list[FirmwareFinding]:
    from livebench.recognition.firmware import extract_firmware_bytes

    return extract_firmware_bytes((text + "\n").encode(), suffix=".ino", source_ref="review:abc")


def _kind(found: list[FirmwareFinding], kind: str) -> list[FirmwareFinding]:
    return [f for f in found if f.kind == kind]


class TestBoardIdioms:
    def test_pin_name_constants_keep_the_name_with_no_number(self) -> None:
        pins = {f.name: f for f in _kind(_bytes(BOARD_SKETCH), "pin_constant")}
        isense = pins["ISENSE_PIN"]
        assert (isense.pin, isense.pin_ref, isense.line) == (None, "PB1", 2)
        assert (pins["TEMP_PIN"].pin_ref, pins["TEMP_PIN"].line) == ("PA3", 3)

    def test_can_bitrate_is_a_bus_bitrate_with_the_literal(self) -> None:
        rates = {(f.name, f.value, f.line) for f in _kind(_bytes(BOARD_SKETCH), "bus_bitrate")}
        assert rates == {("Can", 1000000.0, 8), ("FDCAN1", 500000.0, 9)}

    def test_gain_constant_carries_its_value(self) -> None:
        (gain,) = _kind(_bytes(BOARD_SKETCH), "gain_constant")
        assert (gain.name, gain.value, gain.line) == ("ISENSE_GAIN", 20.0, 4)

    @pytest.mark.parametrize("name", ["gain", "senseGain", "SENSE_GAIN", "kGain"])
    def test_gain_as_a_word_or_camel_segment(self, name: str) -> None:
        (gain,) = _kind(_bytes(f"const float {name} = 2;"), "gain_constant")
        assert gain.value == 2.0

    def test_wire_begin_stays_bus_begin(self) -> None:
        (found,) = _bytes("void s(){ Wire.begin(); }")
        assert found.kind == "bus_begin"

    @pytest.mark.parametrize(
        "src",
        [
            "#define X_PIN PB16",
            "#define X_PIN PZ1",
            "#define X_PIN PB",
            "void s(){ CANbus.begin(); }",
            "void s(){ CANbus.begin(rate); }",
            "void s(){ scan.begin(9600); }",
            "void s(){ Canvas.begin(9600); }",
            "void s(){ candle.begin(9600); }",
            "const float AGAINST_X = 2;",
            "const float again = 2;",
            '#define ISENSE_GAIN "20"',
            "#define ISENSE_GAIN twenty",
        ],
    )
    def test_negatives_yield_nothing(self, src: str) -> None:
        assert _bytes(src) == []

    def test_long_name_is_clipped_to_one_line(self) -> None:
        long = "X" * 600 + "_GAIN"
        (gain,) = _kind(_bytes(f"const float {long} = 2;"), "gain_constant")
        assert "\n" not in gain.name and len(gain.name) <= 128


def test_pathological_input_is_bounded_in_time() -> None:
    import time

    src = "#define A_PIN " + "P" * 200_000 + "\n" + "const int GAIN" + "=(" * 20_000 + "\n"
    start = time.monotonic()
    try:
        _bytes(src)
    except ValueError:
        pass  # malformed syntax is refused, not hung on
    assert time.monotonic() - start < 5
