"""SOLUSDEV-326 phase review (lane D3): the redactor's last gaps. Quoted values, continued mysql
commands, YAML block scalars; all linear. Split from test_untrusted.py (800-line cap)."""

import itertools
import re
import time

import pytest
from solus_api.agent.tools.untrusted import REDACTED, pending_secret_start, redact_text


@pytest.mark.parametrize(
    ("text", "secret", "kept"),
    [
        ('password="hunter2 two"', "two", ""),
        ("password='hunter2 two three'", "three", ""),
        ('token = "a b c" and more', "c", "and more"),
        ('{"password": "my secret phrase", "user": "pi"}', "phrase", '"user": "pi"}'),
        ('password="abc def\nnext line', "def", "next line"),
        ('password="abc def', "def", ""),
        ("secret: 'x y' tail", "y", "tail"),
        ('sshpass -p"my secret" ssh pi@robot', "secret", "ssh pi@robot"),
        ("sshpass -vp'a b' ssh pi@robot", "b'", "ssh pi@robot"),
        ('sshpass -p "my secret" ssh pi@robot', "secret", "ssh pi@robot"),
    ],
)
def test_a_quoted_secret_is_masked_to_its_closing_quote(text: str, secret: str, kept: str) -> None:
    masked = redact_text(text)
    assert secret not in masked.replace(REDACTED, "")
    assert kept in masked


def test_the_refused_key_card_command_is_unchanged() -> None:
    uuid = "3f2b8c1e-9d4a-4e57-8b1c-2a6f0d7e5c91"
    command = (
        "ssh-copy-id -o UserKnownHostsFile=~/.solus/ssh/known_hosts "
        f'-o HostKeyAlias="{uuid}" -o StrictHostKeyChecking=yes '
        "-i ~/.ssh/id_ed25519.pub -p 22 pi@10.0.0.5"
    )
    assert redact_text(command) == command


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("mysql -uroot \\\n  -phunter2 db", "hunter2"),
        ("mysql \\\n  -uroot \\\n  -phunter2 db", "hunter2"),
        ("mysqldump \\\r\n  -phunter2 db", "hunter2"),
        ("docker exec db mariadb \\\n  -uroot \\\n  -phunter2", "hunter2"),
        ("docker run \\\n  mysql \\\n  -p3306:3306x", "3306:3306x"),
        ("docker exec db mysql \\\n -p3306:3306", "3306:3306"),
    ],
)
def test_a_mysql_command_continued_over_lines_keeps_its_attached_p_masked(
    text: str, secret: str
) -> None:
    assert secret not in redact_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "docker run \\\n  --name mysql \\\n  -p3306:3306 mysql:8",
        "docker run --name mysql \\\r\n  -p 3306:3306 mysql:8",
        "mysql \\\n  -u root db",
    ],
)
def test_a_continued_container_with_a_port_mapping_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    ("indicator", "newline"),
    [
        ("|", "\n"),
        (">-", "\n"),
        ("|+2", "\n"),
        (">2-", "\n"),
        ("|-", "\r\n"),
        ("> ", "\n"),
        ("|  # the secret", "\n"),
        (">+3 # c", "\r\n"),
    ],
)
def test_a_yaml_block_scalar_under_a_secret_key_is_masked_whole(
    indicator: str, newline: str
) -> None:
    text = (
        f"a:\n  password: {indicator}{newline}    hunter2{newline}{newline}"
        f"    blank3{newline}  next: 1{newline}top: 2"
    )
    masked = redact_text(text)
    assert "hunter2" not in masked and "blank3" not in masked
    assert "next: 1" in masked and "top: 2" in masked


def test_a_block_scalar_ends_at_a_line_indented_no_deeper_than_its_key() -> None:
    assert redact_text("pass: |\n  a1\nb: 2") == "pass: [REDACTED]\nb: 2"


@pytest.mark.parametrize(
    "text",
    [
        "credentials:\n  password: hunter2xyz",
        "secret:\n  password: hunter2xyz",
        "password =\ndb_password = hunter2xyz",
        "api_keys:\n  - hunter2xyz\n  - second2xyz\nnext: 1",
        "token:\n  hunter2xyz\nnext: 1",
        "mysql -u root -p'hunter2xyz two' db",
        'mysql -u root -p"hunter2xyz two" db',
        '{"password": "hunter2xyz\\"q two"}',
        'password="hunter2xyz\\" two" tail',
        "password='hunter2xyz'\\''s two'",
        "password: 'hunter2xyz\n  two2xyz'\nnext: 1",
        'password: "a""hunter2xyz two"',
        "password: [hunter2xyz, two2xyz]",
        "password: {value: hunter2xyz two2xyz}",
        "password: !!str 123456",
        "password: &anchor hunter2xyz",
        "password: !tag |\n  hunter2xyz\nnext: 1",
        "password: # c\n  hunter2xyz\nnext: 1",
        # a blank or whitespace-only line, however many, between the label and its value
        "password:\n\nhunter2xyz",
        "password:\r\n\r\nhunter2xyz",
        "  token:\n  \n  hunter2xyz",
        "Enter password:\n\nhunter2xyz",
        "psk:\n\n  hunter2xyz",
        "password:\nhttps://hunter2xyz",
        "token:\n\nuser:hunter2xyz",
        "password:\n  a:hunter2xyz\nnext: 1",
        "PASSWORD=\n\nhunter2xyz",
        "  - password:\n  \n  hunter2xyz",
        "api_key:\n\n\n   hunter2xyz\nnext: 1",
        "wifi:\n  psk:\n\n  hunter2xyz",
        "password:\n\n  hunter2xyz\n  two2xyz\nnext: 1",
        # a value on a later line that holds a bare `=` is a value, not the next key
        "psk:\n  hunter2xyz==",
        "Password:\nhunter2xyz=",
        "password:\na=hunter2xyz",
        "password=\n\nhunter2xyz==",
        "password:\r\nhunter2xyz=",
        # one line break between the key and its separator (as at 9b9c31da)
        "password\n: hunter2xyz",
        "password\n= hunter2xyz",
        "password \r\n : hunter2xyz",
        "password\n\n: hunter2xyz",
        "? password\n: hunter2xyz",
        # a URL with no user name
        "redis://:hunter2xyz@localhost:6379",
        "mqtt://:hunter2xyz@broker:1883/topic",
        "REDIS_URL=redis://:hunter2xyz@localhost:6379",
    ],
)
def test_a_secret_is_masked_whatever_stands_between_its_label_and_its_value(text: str) -> None:
    masked = redact_text(text)
    assert not any(s in masked for s in ("hunter2xyz", "two2xyz", "123456", "two", '"q'))


def test_masking_keeps_what_is_not_under_the_label() -> None:
    assert redact_text("credentials:\n  user: pi\n  password: x1\nnext: 1") == (
        "credentials:\n  user: pi\n  password: [REDACTED]\nnext: 1"
    )
    assert redact_text("password =\nname = robot") == "password =\nname = robot"
    assert redact_text("password:\n\nname = robot") == "password:\n\nname = robot"
    assert redact_text("credentials:\n\n  user: pi\n  password: x1") == (
        "credentials:\n\n  user: pi\n  password: [REDACTED]"
    )
    assert redact_text("Enter password:\n\nhunter2xyz\nnext line") == (
        "Enter password:\n\n[REDACTED]\nnext line"
    )
    assert redact_text("redis://:s3@host/0") == "redis://[REDACTED]@host/0"
    assert redact_text("http://host:8080/x") == "http://host:8080/x"
    assert redact_text("low_pass_cutoff: \"20'") != "low_pass_cutoff: \"20'"


@pytest.mark.parametrize(
    ("text", "start", "kind"),
    [
        ("run sshpass", 4, "line"),
        ("run sshpass -p ", 4, "line"),
        ("sshpass -v -p 'abc", 0, "line"),
        ("sshpass -p abc", 0, "line"),
        ("the password ", 4, "line"),
        ("the password", 4, "line"),
        ('say "password" ', 5, "line"),
        ("curl -u ", 4, "word"),
        ("curl -u bob:abc", 4, "word"),
        ("mysql -e 'a. ' -pabc", 0, "line"),
        ("x\nmysql -u root ", 2, "line"),
        ("password: |\n  a\n", 0, "block"),
        ("  password: 'abc\n    def", 2, "block"),
        ("password: abc", 0, "word"),
        ("password: [a, b", 0, "line"),
    ],
)
def test_text_ending_inside_a_command_or_a_label_is_pending(
    text: str, start: int, kind: str
) -> None:
    pending = pending_secret_start(text)
    assert pending is not None and (pending.start, pending.kind) == (start, kind), text
    assert pending.value >= pending.start


@pytest.mark.parametrize(
    "text",
    [
        "I would use sshpass. Then ",
        "sshpass -p abc ssh pi@robot",
        "the password.\n",
        "I run mysql to look. ",
        "curl -u bob:abc http://x",
        "mysql -u root db\n",
    ],
)
def test_text_that_has_left_the_command_or_the_label_is_not_pending(text: str) -> None:
    assert pending_secret_start(text) is None, text


def test_the_last_gap_rules_stay_linear_at_200_kb() -> None:
    for text in (
        'password="' * 20_000,
        'password=" ' * 20_000,
        "password='\n" * 20_000,
        'password="a' * 20_000,
        "password: | \r\n" * 14_000,
        "pass: |" + " " * 200_000 + "x",
        "pass: |\n" + "  x\n" * 50_000,
        "mysql \\\n" * 25_000,
        "mysql \\\n -p1 " * 15_000,
        'sshpass -p"' * 18_000,
        "sshpass -vp'a b' " * 12_000,
        'sshpass -p "' * 18_000,
        "first_pass_x: 1 " * 12_000,
        "low_pass_cutoff:" + "1" * 200_000,
        "".join(f"{' ' * n}secret:\n" for n in range(0, 600)),
        "secret:\n  a\n" * 30_000,
        "password: !a &b " * 12_000,
        "password: [" * 20_000 + "[" * 100_000,
        'password: "' + "\\" * 200_000 + '"',
        'password: "\\"' * 40_000,
        "password: '\\''" * 30_000,
        "password: # c\n" * 14_000,
        "curl -u " * 25_000,
        "mysql -x " + "-p'a " * 30_000,
        "password " * 25_000,
        "password:\n\n" * 30_000,
        "password:" + "\n  " * 60_000 + "x",
        "password" + "\n" * 100_000 + ": x",
        "password\n" * 40_000,
        "password" + " \n" * 60_000,
        "redis://:" * 30_000,
        "redis://" + ":" * 100_000 + "@" * 5_000,
        "a://" * 40_000,
    ):
        start = time.monotonic()
        redact_text(text)
        pending_secret_start(text)
        assert time.monotonic() - start < 1.0, text[:40]


# The `9b9c31da` assignment rule, as the oracle for the differential test below: a key, any
# whitespace, the separator, any whitespace, then the first word is the value.
_OLD_ASSIGNMENT = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]++[\"']?\s*+[=:]\s*+")
_OLD_LABEL = re.compile(
    r"token|passw(?:or)?d|api[_-]?key|(?<![A-Za-z])psk|(?<![A-Za-z])pass(?![A-Za-z])"
)
_VALUE = "hunter2xyz"
# value shapes: the old rule masked the first word whatever it held
_SHAPES = ("{v}", "{v}=", "{v}==", "a={v}", "{v}:y")


def _old_masks_the_value(text: str, word: str) -> bool:
    pos = 0
    while (key := _OLD_ASSIGNMENT.search(text, pos)) is not None:
        pos = key.end()
        if _OLD_LABEL.search(key.group(0).lower()) and text.startswith(word, pos):
            return True
    return False


_LAYOUTS = itertools.product(
    (
        "password",
        "token",
        "api_key",
        "PASSWORD",
        "psk",
        "db_pass",
        "Enter password",
        "  - password",
    ),
    ("", " ", "\n", "\r\n", "\n\n", " \n "),  # between the key and its separator
    (":", "=", ":="),
    ("", " ", "\n", "\n\n", "\r\n\r\n", "\n  \n  ", "\n\n  ", "\n   \r\n"),  # then the value
    _SHAPES,
)


def test_everything_the_9b9c31da_rule_masked_in_a_plain_layout_is_masked_still() -> None:
    """Differential: wherever the old whitespace-tolerant rule masked the value word, the walk
    does too (blank or whitespace-only lines, LF or CRLF, any indentation)."""
    checked = 0
    for label, before, sep, after, shape in _LAYOUTS:
        text = f"{label}{before}{sep}{after}{shape.format(v=_VALUE)}\nnext: 1"
        if _old_masks_the_value(text, shape.format(v=_VALUE)):
            checked += 1
            assert _VALUE not in redact_text(text), repr(text)
    assert checked > 3500


@pytest.mark.parametrize(
    "url",
    ["redis://:hunter2xyz@h:6379/0", "mqtt://:hunter2xyz@broker:1883", "amqp://:hunter2xyz@h"],
)
def test_a_url_with_no_user_name_loses_its_password_whatever_stands_around_it(url: str) -> None:
    for text in (url, f"a {url} b", f"u='{url}'", f"{url}/x@y", f"x://u:{_VALUE}@h {url}"):
        assert _VALUE not in redact_text(text), text
