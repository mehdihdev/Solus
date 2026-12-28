"""Unit tests for the shared untrusted-input gates (extracted from mcp_tool)."""

import re

import pytest
from solus_api.agent.thinking import ThinkingRelay
from solus_api.agent.tools import untrusted
from solus_api.agent.tools.untrusted import (
    REDACTED,
    SAFE_REMOTE_NAME,
    SCHEMA_BYTES_CAP,
    UNTRUSTED_TEXT_CAP,
    contains_ref,
    pending_secret_start,
    redact_project_listing,
    redact_text,
    redact_value,
    schema_oversized,
    unsafe_schema_reason,
)


def test_safe_remote_name_accepts_composed_names() -> None:
    assert SAFE_REMOTE_NAME.fullmatch("mock.echo")
    assert SAFE_REMOTE_NAME.fullmatch("kicad_export-v2")


def test_safe_remote_name_rejects_hostile_shapes() -> None:
    assert SAFE_REMOTE_NAME.fullmatch("") is None
    assert SAFE_REMOTE_NAME.fullmatch("rm -rf /") is None
    assert SAFE_REMOTE_NAME.fullmatch("a" * 129) is None


def test_contains_ref_finds_nested_refs() -> None:
    assert contains_ref({"properties": {"x": {"$ref": "#/defs/x"}}})
    assert contains_ref([{"anyOf": [{"$ref": "#"}]}])
    assert not contains_ref({"type": "object", "properties": {"x": {"type": "string"}}})


def test_schema_oversized_bounds_serialized_size() -> None:
    assert not schema_oversized({"type": "object"})
    assert schema_oversized({"blob": "x" * (SCHEMA_BYTES_CAP + 1)})
    assert schema_oversized({"bad": object()})  # unserializable ⇒ rejected


def test_unsafe_schema_reason_pass_and_fail_modes() -> None:
    assert unsafe_schema_reason({"type": "object"}) is None
    assert unsafe_schema_reason({"blob": "x" * (SCHEMA_BYTES_CAP + 1)}) == (
        "advertises an oversized schema"
    )
    assert unsafe_schema_reason({"$ref": "#/nope"}) == "advertises a $ref-bearing input schema"
    assert unsafe_schema_reason({"type": "not-a-real-type"}) == (
        "advertises a malformed input schema"
    )


def test_text_cap_is_the_mcp01_value() -> None:
    assert UNTRUSTED_TEXT_CAP == 500


# A long absolute path satisfies the entropy heuristic on every count — length,
# charset (`/` is in it), and distinct characters — so whole paths were being
# redacted. The consent card renders `cwd` and `path` rows from a companion
# dry-run plan, and a card that says the command runs in "[REDACTED]" is not
# consent (SOLUSDEV-252, found live on machine.run_command).
_LONG_PATH = "/home/beeboss/projects/solus/packages/companion/src/solus_companion/machine"


def test_a_filesystem_path_is_not_a_secret() -> None:
    assert redact_value({"cwd": _LONG_PATH}) == {"cwd": _LONG_PATH}
    assert redact_value(["C:\\Users\\pratham\\AppData\\Local\\Programs\\solus\\resources"]) == [
        "C:\\Users\\pratham\\AppData\\Local\\Programs\\solus\\resources"
    ]
    assert redact_text(f"running in {_LONG_PATH} now") == f"running in {_LONG_PATH} now"


def test_a_secret_inside_a_path_still_goes() -> None:
    """Per-segment, not blanket: one high-entropy component is still redacted."""
    secret = "sk-proj-Ab3Kd9Xz2Qw7Rt5Yu8Io1Pl4Mn6Bv0Cx9Zs3Ed7Fg2Hj5Kl8"
    assert redact_value({"path": f"/var/run/{secret}/socket"}) == {"path": REDACTED}


def test_a_bare_secret_is_still_redacted() -> None:
    assert redact_value("ghp_1a2B3c4D5e6F7g8H9i0JkLmNoPqRsTuVwXyZ01") == REDACTED
    assert redact_value({"api_key": "short"}) == {"api_key": REDACTED}


def test_a_base64_blob_that_starts_like_a_path_is_still_a_secret() -> None:
    """The per-segment relaxation must not become the way to smuggle one out.

    Every `/`-delimited run here is UNDER the 40-character bar, so the per-segment
    test alone would pass it; only the `+`/`=` guard catches it. A blob with one
    long run would be caught either way and would not test this at all.
    """
    blob = "/aB3kD9xZ2qW7rT5yU/8iO1pL4mN6bV0cX9zS3/eD7fG2hJ5kL8mP+q="
    assert max(len(part) for part in blob.split("/")) < 40  # the guard is what fires
    assert redact_value({"note": blob}) == {"note": REDACTED}


def test_a_secret_next_to_punctuation_is_redacted() -> None:
    """Where secrets actually sit: quoted in a shell trace, on its own line."""
    line = "curl -H 'authorization: Bearer ghp_16C7e42F292c6912E7710c838347Ae178B4a'\nmake: Error 2"
    masked = redact_text(line)
    assert "ghp_16C7e42F292c6912E7710c838347Ae178B4a" not in masked
    assert "make: Error 2" in masked  # the useful part survives


def test_redaction_keeps_the_shape_of_the_text() -> None:
    assert redact_text("line one\nline two") == "line one\nline two"


def test_authorization_scheme_does_not_leave_credential_visible() -> None:
    assert "short-token" not in redact_text("Authorization: Bearer short-token")
    assert "short-token" not in redact_text("authorization=Basic short-token")


# One sample per provider shape, built at test time (a literal key-shaped string is a secret to
# every scanner) and kept under the 40-character entropy floor with few distinct characters, so
# only the provider-prefix denylist can be what masks it.
_PROVIDER_KEYS = {
    "aws access key": "AKIA" + "AB12" * 4,
    "aws session key": "ASIA" + "AB12" * 4,
    "openai": "sk-" + "ab12" * 6,
    "github": "ghp_" + "ab12" * 9,
    "gitlab": "glpat-" + "ab12" * 5,
    "slack": "xoxb-" + "12" * 6,
    "google": "AIza" + "ab12" * 8 + "abc",
    "stripe": "sk_live_" + "ab12" * 6,
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
}


@pytest.mark.parametrize("shape", _PROVIDER_KEYS)
def test_a_provider_prefixed_key_is_redacted_wherever_it_sits(shape: str) -> None:
    key = _PROVIDER_KEYS[shape]
    # Below the entropy heuristic's floor (40 characters, 16 distinct): only the denylist masks it.
    assert len(key) < 40 or len(set(key)) < 16
    assert redact_text(f"use {key} now") == f"use {REDACTED} now"
    assert redact_text(key) == REDACTED
    # A scalar inside a structure is judged whole, like an entropic one: prose that carries a key
    # is masked, not passed through because it has spaces in it.
    assert redact_value(f"rotate {key} soon") == REDACTED
    assert redact_value({"title": f"rotate {key} soon", "n": 1}) == {"title": REDACTED, "n": 1}


@pytest.mark.parametrize(
    "text",
    [
        "AKIA" + "AB12X",  # too short for an AWS access key id
        "disk-" + "ab12" * 6,  # `sk-` inside a word is not an OpenAI key
        "task_live_" + "ab12" * 6,  # nor is `sk_live_` inside one a Stripe key
        "ASIAN" + "ab12",  # a word that merely starts like an AWS prefix
        # Round 4: the same look-alikes behind an accent, which puts them on the folded path. The
        # word rule holds there too — anchored at a raw word start, never searched anywhere.
        "café" + "disk-" + "ab12" * 6,
        "café" + "x" + "AKIA" + "QZ7X" * 4,
    ],
)
def test_text_that_only_resembles_a_provider_key_is_left_alone(text: str) -> None:
    assert redact_text(f"see {text} here") == f"see {text} here"
    assert redact_value(text) == text


#: Code points that render as nothing (or blank) inside a token: a combining grapheme joiner, a
#: variation selector, a combining accent, two Hangul fillers, a blank braille cell, a zero-width
#: space (M35). Built at run time, so no key-shaped literal sits in the source.
_INVISIBLES = ("͏", "️", "́", "ㅤ", "ᅟ", "⠀", "​")
_OPENAI_SHAPED = "sk-" + "Zq9" * 8
_AWS_SHAPED = "AKIA" + "QZ7X" * 4


@pytest.mark.parametrize("mark", _INVISIBLES)
@pytest.mark.parametrize("key", [_OPENAI_SHAPED, _AWS_SHAPED])
def test_an_invisible_code_point_inside_a_key_does_not_hide_it(key: str, mark: str) -> None:
    hidden = key[:6] + mark + key[6:]
    assert REDACTED in redact_text(f"the key is {hidden} ok")
    assert redact_text(f"the key is {hidden} ok").startswith("the key is ")
    assert redact_value(hidden) == REDACTED
    assert redact_value({"note": f"use {hidden}"}) == {"note": REDACTED}


_ACCENTED_E, _ZWSP = chr(0xE9), chr(0x200B)


@pytest.mark.parametrize(
    "hidden",
    [
        _ACCENTED_E + _AWS_SHAPED,  # stripping the accent's mark would merge `e` into `AKIA…`
        _ZWSP + _AWS_SHAPED,
        "x" + _ZWSP + _AWS_SHAPED,
        _OPENAI_SHAPED[:6] + _ACCENTED_E + _OPENAI_SHAPED[6:],
        _OPENAI_SHAPED[:6] + _ZWSP + _OPENAI_SHAPED[6:],
        # Round 2, new issue 6: a merge on one side AND a split inside, in one token.
        _ACCENTED_E + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        # Round 3 (R160): an invisible NFKC keeps out of every letter, before a key that also
        # hides one inside it — deleting merges the `x`/`q`, separating splits the key.
        "x" + _ZWSP + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        "x" + _ZWSP + _OPENAI_SHAPED[:6] + _ZWSP + _OPENAI_SHAPED[6:],
        "q" + chr(0x301) + _AWS_SHAPED,
        "q" + chr(0x301) + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        # Round 4: a symbol whose compatibility fold is ASCII letters (™ → TM, № → No, ｘ → x)
        # before a key split by an invisible — the fold must not merge the symbol into the key.
        chr(0x2122) + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        chr(0x2116) + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        chr(0xFF58) + _AWS_SHAPED[:6] + _ZWSP + _AWS_SHAPED[6:],
        chr(0x2122) + _OPENAI_SHAPED[:6] + _ZWSP + _OPENAI_SHAPED[6:],
        # Round 5 (R164): a key that starts partway through ONE code point's fold — U+33B2 folds
        # to `μs`, U+3382 to `μA` — so the folded text reads `μsk-…` / `μAKIA…`, split or not.
        chr(0x33B2) + _OPENAI_SHAPED[1:],
        chr(0x33B2) + _OPENAI_SHAPED[1:6] + _ZWSP + _OPENAI_SHAPED[6:],
        chr(0x3382) + _AWS_SHAPED[1:],
        chr(0x3382) + _AWS_SHAPED[1:6] + _ZWSP + _AWS_SHAPED[6:],
    ],
)
def test_a_mark_next_to_or_inside_a_key_never_hides_it(hidden: str) -> None:
    """R154: the detectors judge the raw text AND the stripped forms (a stripped mark is never
    allowed to merge its neighbours), so a key that matched before the fix still matches."""
    assert redact_value(hidden) == REDACTED
    assert REDACTED in redact_text(f"key {hidden} end")


def test_an_invisible_inside_a_pem_header_does_not_hide_it() -> None:
    """R162: the PEM header has no word rule, so it is searched in the folded form, not anchored.
    Judged whole: `redact_text` splits on the header's own spaces before the folded pass runs."""
    hidden = "-----BEGIN " + _ZWSP + "PRIVATE KEY-----"
    assert redact_value(hidden) == REDACTED
    assert redact_value({"pem": hidden}) == {"pem": REDACTED}
    # Round 5, item 3: straight after a letter, so no raw word start falls on the header — only a
    # whole-form SEARCH of the folded text finds it (a `\n` between them would be a start itself).
    assert redact_value("x" + hidden) == REDACTED
    assert redact_value(_PROVIDER_KEYS["pem"]) == REDACTED


def test_ordinary_accented_text_is_left_alone() -> None:
    for text in (
        "café naïve résumé",
        "café résumé",
        "the e" + chr(0x301) + "lan of AKIA-free prose",
    ):
        assert redact_text(text) == text and redact_value(text) == text


# --- SOLUSDEV-326 P6-T8 review: secret shapes the redactor missed ------------------------------

_PEM_BODY = "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('{"password": "hunter2", "user": "pi"}', "hunter2"),
        ("{'api_key': 'k1x9Q', 'n': 1}", "k1x9Q"),
        ('network={\n  ssid="lab"\n  psk="Abc12345!"\n}', "Abc12345!"),
        ("pass: hunter2", "hunter2"),
        ("passphrase=correct-horse", "correct-horse"),
        ("curl -u admin:s3cr3tpw https://h.example/x", "s3cr3tpw"),
        ("curl --user=admin:s3cr3tpw https://h.example/x", "s3cr3tpw"),
        ("url = https://bob:hunter2@gitlab.example/r.git", "hunter2"),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\n" + _PEM_BODY + "\nAAAA\n"
            "-----END OPENSSH PRIVATE KEY-----\n",
            _PEM_BODY,
        ),
        (
            '{"k": "-----BEGIN RSA PRIVATE KEY-----\\n'
            + _PEM_BODY
            + '\\n-----END RSA PRIVATE KEY-----\\n"}',
            _PEM_BODY,
        ),
        ("-----BEGIN EC PRIVATE KEY-----\n" + _PEM_BODY + "\n(truncated", _PEM_BODY),
    ],
)
def test_secret_shapes_found_in_robot_files_are_masked(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "The pass rate is 99% and two tests passes: 3",
        "bypass=1 and upskill=2 stay",
        "see the password reset docs at https://h.example/docs",
        "clone ssh://git@host.example/o/r.git or https://user@host.example/r",
        "curl -u admin https://h.example/x",
    ],
)
def test_ordinary_text_near_those_shapes_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize("size", [300, 5000])
def test_a_long_secret_is_masked_whole_however_long(size: int) -> None:
    """Automated review 2026-11-20: a length cap on the secret part let a long one through."""
    secret = "Zq9" * (size // 3)
    for text in (
        f"url = https://u:{secret}@h.example/r.git",
        f"curl -u admin:{secret} https://h/x",
    ):
        masked = redact_text(text)
        assert secret[:40] not in masked and secret[-40:] not in masked


def test_secret_assignments_stay_linear_and_keep_their_coverage() -> None:
    """P6-T8 review: a run of label words (`tokentoken...`) made the assignment rule quadratic.
    Uncapped and linear now, and every key that carries a label anywhere still masks."""
    import time

    for body in ("token" * 52429, "password" * 32768, "a_token-" * 32768, "pass " * 52429):
        start = time.monotonic()
        redact_text(body)
        assert time.monotonic() - start < 1.0
    long_key = "token_for_the_production_database_on_the_rover_in_the_robotics_lab_basement"
    for text, secret in (
        ("mytoken=abc123xyz", "abc123xyz"),
        ("export GITHUB_TOKEN=ghx9q2", "ghx9q2"),
        ('{"password": "hunter2"}', "hunter2"),
        (f"{long_key} = s3cr3tvalue", "s3cr3tvalue"),
        ("db.password: hunter2", "hunter2"),
    ):
        assert secret not in redact_text(text), text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ('{"a":"1","password":"hunter2"}', "hunter2"),
        ("a=1&token=abc123xyz", "abc123xyz"),
        ("x=1,password=s3cr3t", "s3cr3t"),
        ("name: robot secret_key: k3y9", "k3y9"),
        ('cfg={"user":"pi","api_key":"k1x9Q"}', "k1x9Q"),
    ],
)
def test_a_secret_inside_another_keys_value_is_still_masked(text: str, secret: str) -> None:
    """Automated review 2026-11-20: a non-secret key's value must not hide the secret after it."""
    assert secret not in redact_text(text)


def test_the_new_rules_stay_linear_on_long_hostile_lines() -> None:
    import time

    pem = "-----BEGIN RSA PRIVATE KEY-----"
    for text in ("a" * 524288, "a:" * 262144, "x://" + "a" * 524288, pem + "A" * 524288):
        start = time.monotonic()
        redact_text(text)
        assert time.monotonic() - start < 2.0


_FILTER_SETTINGS = [
    "low_pass: 20",
    "high_pass_hz=0.5",
    "low_pass_cutoff: 20.0",
    "low_pass_filter_coeff: 2.0",
    "pass_through: true",
    "first_pass: false",
    "pass_count: 3",
    "band_pass = 3.5",
    "LOW_PASS_HZ=30",
    "LOW_PASS_HZ=1e-3,",
    "by-pass: 1",
    "notch_pass: 2",
    "all_pass: -4",
    "second_pass: On;",
    "multi_pass: 'yes'",
    '"low_pass": 12',
    '"low_pass": "12"',
    "'single_pass': NO",
    "two_pass:\n  7",
    "--ros-args -p low_pass_cutoff:=20.0",
    "-DENABLE_LOW_PASS=ON",
    "last_pass=+.5",
    "wifi_low_pass: 5",
    "low_pass_filter_order: 4",
    "high_pass_freq=0.5",
    "band_pass_width: 3",
    "first_pass_enabled: true",
    "notch_pass_gain: -3.5",
]


@pytest.mark.parametrize("text", _FILTER_SETTINGS)
def test_a_filter_setting_with_a_numeric_or_boolean_value_stays_visible(text: str) -> None:
    """Phase review (transport #1): the ONE exception to the fail-closed `pass` label."""
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("low_pass: hunter2", "hunter2"),
        ("first_pass: s3cret", "s3cret"),
        ("pass_through: abc123", "abc123"),
        ("low_pass_filter: butterworth", "butterworth"),  # known over-masking
        ("low_pass: 2x0", "2x0"),
        ("low_pass: 20.0.1", "20.0.1"),
        ("low_pass: truely", "truely"),
        ("low_pass: 123456789012:abc", "abc"),
        ("low_pass=-p", "-p"),
        ("-p low_pass:=hunter2", "hunter2"),
        ("pass_through_password: 5", "5"),
        ("low_pass_token=5", "5"),
        ("low_pass_pass: 5", "5"),
        ("pass_through: 5\nlow_pass_x_pass: 6", "6"),
        ("pass: 5", "5"),
        ("db_pass_count_pass: 5", "5"),
        ("pass_word: 5", "5"),
        ("pass_count_password: 5", "5"),
        ("low_pass: ${SECRET}", "${SECRET}"),
        ("low_pass: 20.0}", "20.0}"),
        ("FIRST_PASS_CODE=482913", "482913"),
        ("SINGLE_PASS_WORD=839201", "839201"),
        ("ALL_PASS_PIN=4821", "4821"),
        ("BY_PASS_KEY=1234", "1234"),
        ("low_pass_phrase: 5", "5"),
        ("two_pass_hash=5", "5"),
        ("by_pass_enc: 5", "5"),
        ("by_pass_b64: 5", "5"),
        ("by_pass_wd: 5", "5"),
        ("first_pass_secret: 5", "5"),
        ("first_pass_pwd: 1234", "1234"),
        ("low_pass_otp=123456", "123456"),
        ("all_pass_num: 42", "42"),
        ("low_pass_key: 5", "5"),
        ("by_pass_pass: 1", "1"),
        ("low_pass_user_pin: 5", "5"),
        ("first_pass1: 5", "5"),
        ("two_pass_filter_pwd=7", "7"),
        ("pass_through_pwd: 5", "5"),
    ],
)
def test_a_filter_key_with_any_other_value_is_still_masked(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("pass: hunter2", "hunter2"),
        ("PASS=hunter2", "hunter2"),
        ("db_pass = hunter2", "hunter2"),
        ("SMTP-PASS: hunter2", "hunter2"),
        ('{"pass": "hunter2"}', "hunter2"),
        ("'db_pass': 'hunter2'", "hunter2"),
        ("wifi_passphrase=hunter2", "hunter2"),
        ("passphrase: hunter2", "hunter2"),
        ("psk=hunter2", "hunter2"),
        ("low_pass_password: hunter2", "hunter2"),
        ("pass_word: hunter2", "hunter2"),
        ("pass_phrase: hunter2", "hunter2"),
        ("pass_key: hunter2", "hunter2"),
        ("pass_code=hunter2", "hunter2"),
        ("pass_hash: hunter2", "hunter2"),
        ("pass_enc: hunter2", "hunter2"),
        ("ROOT_PASS_B64=aHVudGVyMg==", "aHVudGVyMg=="),
        ("pass1: hunter2", "hunter2"),
        ("pass2: hunter2", "hunter2"),
        ("wifi_pass2=hunter2", "hunter2"),
        ("pass_2: hunter2", "hunter2"),
        ("pass_1:=hunter2", "hunter2"),
        ("DB_PASS_1=hunter2", "hunter2"),
        ("SMTP_PASS_2: hunter2", "hunter2"),
        ("MQTT_PASS_2=hunter2", "hunter2"),
        ("pass1:\n  hunter2", "hunter2"),
        ('{"PASS": "hunter2"}', "hunter2"),
        ("'PASS': 'hunter2'", "hunter2"),
        ("PASS : hunter2", "hunter2"),
        ("PASS:hunter2", "hunter2"),
        ("environment:\n  PASS: hunter2", "hunter2"),
        ("--- PASS: hunter2 (0.00s)", "hunter2"),
        ("SSHPASS=hunter2", "hunter2"),
        ("export SSHPASS=hunter2", "hunter2"),
        ("MYSQL_PWD=hunter2", "hunter2"),
        ("password := hunter2", "hunter2"),
        ("pass := hunter2", "hunter2"),
        ("pass:=hunter2", "hunter2"),
        ("password: |\n  hunter2", "hunter2"),
        ("pass: >-\n  hunter2\n  more2", "more2"),
        ("a:\n  password: |+\n    hunter2\n\n    blank3\nnext: 1", "blank3"),
    ],
)
def test_bare_pass_in_a_key_is_a_secret_label_as_at_9b9c31da(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize("text", ["PASS: test_motor_limits", "--- PASS: TestX (0.00s)"])
def test_test_runner_result_lines_are_masked_a_known_over_masking(text: str) -> None:
    assert redact_text(text) != text


# The `9b9c31da` rule for bare `pass`, copied as the oracle for the differential test below.
_OLD_LABEL = re.compile(
    r"(?:token|secret|passw(?:or)?d|api[_-]?key|authorization|cookie|private[_-]?key|credential"
    r"|(?<![A-Za-z])psk|(?<![A-Za-z])pass(?:phrase)?(?![A-Za-z]))",
    re.IGNORECASE,
)
_CORPUS = [
    *[(t, True) for t in _FILTER_SETTINGS],
    ("pass: hunter2", False),
    ("db_pass_1=hunter2", False),
    ("pass_word: x", False),
    ("PASS: name", False),
    ("low_pass: hunter2", False),
    ("pass_through: abc", False),
    ("low_pass_filter: butterworth", False),
    ("rate: 5\nname: robot\ntoken: abc", False),
    ("password=x", False),
    ("a=1&low_pass=3&pass=4", False),
]


@pytest.mark.parametrize(("text", "exempt"), _CORPUS)
def test_only_the_exempt_filter_settings_differ_from_the_9b9c31da_rule(
    monkeypatch: pytest.MonkeyPatch, text: str, exempt: bool
) -> None:
    new = redact_text(text)
    with monkeypatch.context() as patch:
        patch.setattr(untrusted, "_key_has_secret_label", lambda key: bool(_OLD_LABEL.search(key)))
        patch.setattr(untrusted, "_is_filter_setting", lambda key, value: False)
        old = redact_text(text)
    assert (new != old) is (exempt and old != text)
    if exempt:
        assert new == text


def test_a_filter_key_waits_for_its_value_in_the_stream() -> None:
    """Streaming hold (fail closed): any `pass` label is held until the value arrives."""
    for key, value in (
        ("low_pass_cutoff: ", "20.0"),
        ("wifi_pass2=", "hunter2"),
        ("pass_through: ", "abc"),
    ):
        relay = ThinkingRelay()
        first = relay.feed("Reading the robot's settings from the file now, it says " + key)
        shown = "".join(e.data["text"] for e in first)
        assert key.strip() not in shown
        rest = "".join(e.data["text"] for e in relay.feed(value + "\n") + relay.flush())
        whole = shown + rest
        assert (value in whole) is (value == "20.0")


def test_one_exempt_value_does_not_unmask_a_later_pass_key() -> None:
    assert redact_text("pass_count: 3 and pass: x") == "pass_count: 3 and pass: [REDACTED]"


@pytest.mark.parametrize(
    "text",
    [
        "low_pass_cutoff:",
        "wifi_pass2 =",
        "PASS:",
        "pass_through: ",
        "DB_PASS_1=",
        "password :=",
        "pass:= ",
        "the token = ",
        "authorization: Bearer ",
        'password="abc. def',
        "password: abc",
        "password: |\n  a\n",
        "password: |",
        "password: >-\n  a\n\n",
        "mysql -uroot \\\n",
        "mysql -uroot \\",
        "a \\\n  b \\\r\n",
    ],
)
def test_text_ending_inside_a_secret_value_is_pending(text: str) -> None:
    assert pending_secret_start(text) is not None, text


@pytest.mark.parametrize(
    "text",
    [
        "hello there.\n",
        "password: abc \n",
        'password="abc def" and so on. ',
        "password: |\n  a\nnext: 1\n",
        "  password: >\n    a\n  next: 1",
        "mysql -uroot db\n",
        "a \\\n\n",
        "a = 1. ",
    ],
)
def test_text_that_is_whole_is_not_pending(text: str) -> None:
    assert pending_secret_start(text) is None, text


def test_pending_reports_where_the_value_begins() -> None:
    text = "see\nthe db:\n  password: |\n    a\n"
    pending = pending_secret_start(text)
    assert pending is not None and text[pending.start :].startswith("password")
    assert text[: pending.value].endswith("password: ") and pending.kind == "block"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("sshpass -p secretx ssh h", "secretx"),
        ("sshpass -psecretx ssh h", "secretx"),
        ("sshpass -v -p secretx ssh h", "secretx"),
        ("sshpass -vp secretx ssh h", "secretx"),
        ("sshpass -vpsecretx ssh h", "secretx"),
        ("sshpass -P assword -p secretx ssh h", "secretx"),
        ("sshpass -Password -p secretx ssh h", "secretx"),
        ("sshpass -f /tmp/f -p secretx ssh h", "secretx"),
        ("sshpass -d 3 -vp secretx ssh h", "secretx"),
        ("sshpass -ep secretx ssh h", "secretx"),
        ("sudo sshpass -p secretx scp a b:", "secretx"),
        ("sshpass -p sshpass -p secretx ssh h", "secretx"),
        ("sshpass -v \\\n  -p secretx ssh h", "secretx"),
        ("sshpass -p \\\n  secretx ssh h", "secretx"),
        ("sshpass '-p' secretx ssh h", "secretx"),
        ("sshpass -v '-psecretx' ssh h", "secretx"),
        ('sshpass -p "secret x2" ssh h', "x2"),
    ],
)
def test_sshpass_masks_p_among_its_own_options(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "sshpass -e ssh -p 2222 pi@robot",
        "sshpass -v ssh -p 2222 pi@robot",
        "sshpass -f /tmp/pw ssh -p 2222 pi@robot",
        "sshpass -P assword -e ssh pi@robot",
        "sshpass -d 3 ssh pi@robot",
        "sshpass --help",
    ],
)
def test_sshpass_leaves_the_wrapped_commands_own_options_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("mysql -p1234:5678", "1234:5678"),
        ("mysql -u root -p3306:3306 db", "3306:3306"),
        ("sudo mysqldump -uroot -phunter2 db", "hunter2"),
        ("exec mariadb -phunter2", "hunter2"),
        ("/usr/bin/mysql -phunter2", "hunter2"),
        ("cd /x; mysql -phunter2", "hunter2"),
        ("cat a | mysql -phunter2", "hunter2"),
        ("a && mysqldump -phunter2 db", "hunter2"),
        ("(mysql -phunter2)", "hunter2"),
        ("echo hi\nmysql -phunter2", "hunter2"),
        ("docker exec db mysql -uroot -pS3cret", "S3cret"),
        ("docker exec db mysql -phunter2", "hunter2"),
        ("docker exec -it db mysql -uroot -phunter2", "hunter2"),
        ("docker exec db mysql -p3306:3306", "3306:3306"),
        ("kubectl exec pod -- mysql -phunter2", "hunter2"),
        ("kubectl exec x -- run mysql -p3306:3306", "3306:3306"),
        ("sudo -u app mysql -phunter2", "hunter2"),
        ("env X=1 mysql -phunter2", "hunter2"),
        ("time mysql -phunter2", "hunter2"),
        ("nohup mysql -phunter2", "hunter2"),
        ("watch mysql -phunter2", "hunter2"),
        ("xargs mysql -phunter2", "hunter2"),
        ('bash -c "mysql -phunter2"', "hunter2"),
        ("`mysql -phunter2`", "hunter2"),
        ("ssh h mysql -phunter2", "hunter2"),
        ("ssh h 'mysql -phunter2'", "hunter2"),
        ("MYSQL=1 mysql -phunter2", "hunter2"),
        ("mysql -uroot -pone -ptwo99", "two99"),
        ("docker run mysql -phunter2", "hunter2"),
        ("docker run -d mysql -p3306:3306x", "3306:3306x"),
        ("docker exec x mysql -p3306:3306 run", "3306:3306"),
    ],
)
def test_an_attached_p_after_mysql_is_masked_wherever_it_stands(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "docker run --name mysql -p3306:3306 mysql:8",
        "docker run -d --name mysql -p3306:3306 mysql:8",
        "docker run --name mysql -p 3306:3306 mysql:8",
        "podman run --name mariadb -p3306:3306 mariadb",
        "podman create --name mariadb -p3306:3306 mariadb",
        "podman create --name mysql -p 127.0.0.1:3306:3306/tcp mysql",
        "docker run --name mysql -p127:3306:3306/tcp mysql:8",
    ],
)
def test_a_container_named_mysql_with_a_port_mapping_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("curl -uadmin:hunter2x https://h/x", "hunter2x"),
        ("curl --user=admin:hunter2x https://h/x", "hunter2x"),
        ("sshpass -p hunter2x ssh pi@robot", "hunter2x"),
        ("sshpass -phunter2x ssh pi@robot", "hunter2x"),
        ("mysql -u root -phunter2x db", "hunter2x"),
        ("mysqldump -phunter2x db", "hunter2x"),
        ("mariadb -phunter2x", "hunter2x"),
        ("https://user:pa@ss@host/x", "ss@"),
        ("https://user:pa@ss@host/x", "pa@"),
        ("url = https://u:p@a@b@host/r.git", "p@a"),
    ],
)
def test_credential_bypass_shapes_are_masked(text: str, secret: str) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "mysql -u root db",
        "ssh -p 2222 pi@robot",
        "scp -P 22 a b",
        "curl -u admin https://h/x",
        "https://h.example/a@b",
        "https://user@host.example/r",
    ],
)
def test_ordinary_commands_near_the_bypass_shapes_are_left_alone(text: str) -> None:
    assert redact_text(text) == text


def test_the_bypass_rules_stay_linear_on_crafted_input() -> None:
    import time

    for text in (
        "curl -u" + "a" * 200_000,
        "curl -u" + "a:" * 100_000,
        "sshpass -p" + " " * 200_000,
        "mysql -p" + "a" * 200_000,
        "x://u:" + "@" * 200_000,
        "x://u:" + "a@" * 100_000,
        "-u " * 70_000,
        "low_pass:" + "1" * 200_000,
        "pass_" * 40_000 + ":",
        "low_pass: 1 " * 18_000,
        "low_pass:" * 22_000,
        "pass:1 " * 30_000,
        "sshpass -" + "v" * 200_000,
        "sshpass " + "-v " * 70_000,
        "sshpass -p " * 18_000,
        "sudo mysql " * 18_000,
        "mysql " + "-x " * 70_000,
        ";" * 200_000 + "mysql",
        "sshpass -f " * 18_000,
        "sshpass -d " * 18_000,
        "sshpass -P " * 18_000,
        "sshpass" + " --x-sshpass" * 18_000,
        "mysql" + " -p1:1" * 40_000,
        "docker run mysql" + " -p1:1" * 40_000,
        "pass: |\n" * 20_000,
    ):
        start = time.monotonic()
        redact_text(text)
        pending_secret_start(text)
        assert time.monotonic() - start < 1.0


@pytest.mark.parametrize(
    ("path", "kept"),
    [
        ("robotics-projects/arm-v2/SensorBoards/bme280-qwiic/bme280-qwiic.kicad_pro", True),
        ("boards/a8Kq2ZxW9vLm4Rt7Yp1Nc6Bd3Fg5Hj0QsUeTiOwX.kicad_pro", False),
        ("boards/../a8Kq2ZxW9vLm4Rt7Yp1Nc6Bd3Fg5Hj0Q/x.kicad_pro", False),
        ("robotics-projects/arm-v2/SensorBoards/bme280-qwiic/bme280-qwiic.env", False),
        ("robotics-projects/arm-v2/SecretBoards/bme280-qwiic/bme280-qwiic.kicad_pro", False),
    ],
)
def test_only_a_plain_project_path_is_spared_in_a_project_listing(path: str, kept: bool) -> None:
    row = {"relative_path": path, "note": path, "api_key": "x"}
    listed = redact_project_listing({"result": [row, "other"]})
    assert listed["result"][0]["relative_path"] == (path if kept else REDACTED)
    assert listed["result"][0]["note"] == REDACTED
    assert listed["result"][0]["api_key"] == REDACTED and listed["result"][1] == "other"


def test_a_listing_that_is_no_listing_is_redacted_as_anything_else() -> None:
    values: tuple[object, ...] = (None, [], {"result": "x"}, {"other": 1})
    for value in values:
        assert redact_project_listing(value) == redact_value(value)
