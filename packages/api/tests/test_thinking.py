"""SOLUSDEV-326: `ThinkingRelay` — a turn's thought summary as masked, bounded frames."""

from __future__ import annotations

import time
from collections.abc import Sequence

import pytest
from solus_api.agent.stream import THINKING_CHUNK_CAP, THINKING_TURN_CAP, AgentEvent
from solus_api.agent.thinking import _PENDING_MAX, ThinkingRelay

_SECRET = "sk-ant-api03-" + "A" * 40


def _joined_text(events: Sequence[AgentEvent]) -> str:
    return "".join(e.data["text"] for e in events)


def test_relay_holds_text_until_a_sentence_ends_so_a_secret_is_masked_whole() -> None:
    relay = ThinkingRelay()
    half = len(_SECRET) // 2

    early = relay.feed(f"The key is {_SECRET[:half]}")
    late = relay.feed(f"{_SECRET[half:]}. Next I read the netlist and the pin map for U3. ")
    rest = relay.flush()

    assert early == []
    streamed = _joined_text([*late, *rest])
    assert _SECRET not in streamed
    assert streamed.startswith("The key is [REDACTED]")
    assert "netlist" in streamed


def test_relay_stops_at_the_turn_cap() -> None:
    relay = ThinkingRelay()
    sentence = "word " * 40 + ". "
    out: list[AgentEvent] = []
    for _ in range(THINKING_TURN_CAP // len(sentence) + 20):
        out += relay.feed(sentence)
    out += relay.flush()

    assert len(_joined_text(out)) <= THINKING_TURN_CAP
    assert all(len(e.data["text"]) <= THINKING_CHUNK_CAP for e in out)


def test_relay_spans_rounds_against_one_cap() -> None:
    relay = ThinkingRelay()
    relay.feed("a" * 10 + ". ")
    first = relay.flush()
    relay.feed("b" * 10 + ". ")
    second = relay.flush()

    assert _joined_text(first).startswith("a") and _joined_text(second).startswith("b")
    assert relay.used == len(_joined_text(first)) + len(_joined_text(second))


def test_relay_without_a_sentence_end_releases_past_the_force_point_at_whitespace() -> None:
    relay = ThinkingRelay()

    out = relay.feed("word " * 200)

    assert out and _joined_text(out).endswith(" ")
    assert all(len(e.data["text"]) <= THINKING_CHUNK_CAP for e in out)


def test_relay_cuts_one_long_release_into_frames_at_whitespace() -> None:
    relay = ThinkingRelay()

    out = relay.feed("token " * 1000 + ". ")

    assert len(out) > 1
    assert all(not e.data["text"].startswith("oken") for e in out)


def test_spent_relay_ignores_more_input() -> None:
    relay = ThinkingRelay()
    relay.used = THINKING_TURN_CAP

    assert relay.feed("More thinking here, plenty of it. " * 5) == []
    assert relay.flush() == []


# --- security review M1 / L1: a secret's label and value are never split ------------------------


def _streamed(*deltas: str) -> str:
    relay = ThinkingRelay()
    out: list[AgentEvent] = []
    for delta in deltas:
        out += relay.feed(delta)
    out += relay.flush()
    return _joined_text(out)


_PAD = "I am reading the deployment config to see how the service connects. " * 2


@pytest.mark.parametrize(
    "deltas",
    [
        (_PAD + "The db password:\n", "hunter2 is weak. "),
        (_PAD + "It sets api_key = ", "hunter2", " in the env. "),
        ("x " * 330 + "password: ", "hunter2", " and more. "),
        (_PAD + "Authorization: Bearer\n", "abc123lowentropy works. "),
    ],
)
def test_relay_never_splits_assignment_label_from_value(deltas: tuple[str, ...]) -> None:
    streamed = _streamed(*deltas)

    assert "hunter2" not in streamed
    assert "abc123lowentropy" not in streamed
    assert "[REDACTED]" in streamed


def test_relay_long_unbroken_token_never_leaks_a_fragment() -> None:
    token = "".join(chr(ord("a") + (i * 7) % 26) + str(i % 10) for i in range(1_200))
    deltas = [token[i : i + 10] for i in range(0, len(token), 10)]

    streamed = _streamed("The blob is ", *deltas, " end. ")

    assert not any(token[i : i + 8] in streamed for i in range(0, len(token) - 8, 8))


# --- phase review (lane D3): the hold agrees with what `redact_text` treats as a labelled value ---

_LEAD = "Reading the settings from the robot's file now, quoting it exactly as it is written.\n"
_TAIL = "\nThat is all of that file.\n"
_SECRET_VALUE = "hunter2xyz"
_FORMS = [
    f"password: {_SECRET_VALUE}",
    f"password:{_SECRET_VALUE}",
    f"password = {_SECRET_VALUE}",
    f"password := {_SECRET_VALUE}",
    f"pass:={_SECRET_VALUE}",
    f"SSHPASS={_SECRET_VALUE}",
    f"authorization: Bearer {_SECRET_VALUE}",
    f'password="{_SECRET_VALUE}. second2xyz"',
    f"password='{_SECRET_VALUE}? second2xyz'",
    f"password: |\n  {_SECRET_VALUE}\n  second2xyz\nnext: 1",
    f"a:\n  pass: >-\n    {_SECRET_VALUE}\n\n    second2xyz\n  next: 1",
    f"password: |+2 # note\r\n  {_SECRET_VALUE}\r\n  second2xyz\r\nnext: 1",
    f"mysql -uroot \\\n  -p{_SECRET_VALUE} db",
    f"mysql \\\n  -uroot \\\n  -p{_SECRET_VALUE}",
    f"docker exec db mariadb \\\n  -p{_SECRET_VALUE}",
    f"sshpass -p \\\n  {_SECRET_VALUE} ssh pi@robot",
    f"sshpass -v \\\n  -p {_SECRET_VALUE} ssh pi@robot",
    f"mysql \\\n  -e 'done. ' \\\n  -p{_SECRET_VALUE} db",
    f"mysql -e 'select 1. ' -p{_SECRET_VALUE} db",
    f"sshpass -p {_SECRET_VALUE} ssh pi@robot",
    f"sshpass -v -p '{_SECRET_VALUE}. second2xyz' ssh pi@robot",
    f"curl -u bob:{_SECRET_VALUE} http://robot.local",
    f"password : {_SECRET_VALUE}",
    f"password:\n\n{_SECRET_VALUE}",
    f"password:\r\n\r\n{_SECRET_VALUE}",
    f"Enter password:\n\n{_SECRET_VALUE}",
    f"  token:\n  \n  {_SECRET_VALUE}",
    f"password\n: {_SECRET_VALUE}",
    f"password\n\n= {_SECRET_VALUE}",
    f"credentials:\n  password: {_SECRET_VALUE}\nnext: 1",
    f"password =\ndb_password = {_SECRET_VALUE}\nnext: 1",
    f"api_keys:\n  - {_SECRET_VALUE}\n  - second2xyz\nnext: 1",
    f"mysql -u root -p'{_SECRET_VALUE}. second2xyz' db",
    f'{{"password": "{_SECRET_VALUE}\\". second2xyz"}}',
    f"password: !!str {_SECRET_VALUE}",
    f"password: # c\n  {_SECRET_VALUE}\nnext: 1",
]
#: A URL's password is masked once its `@` has arrived, so these are cut, never ended, inside it.
_URL_FORMS = [
    f"REDIS_URL=redis://:{_SECRET_VALUE}@localhost:6379",
    f"mqtt://:{_SECRET_VALUE}@broker:1883/t",
]


def _relay_shown(*pieces: str) -> tuple[str, str]:
    """What the relay showed after the first piece, and after everything (flushed)."""
    relay = ThinkingRelay()
    first = _joined_text(relay.feed(pieces[0]))
    rest = _joined_text([e for piece in pieces[1:] for e in relay.feed(piece)])
    return first, first + rest + _joined_text(relay.flush())


@pytest.mark.parametrize("form", [*_FORMS, *_URL_FORMS])
def test_a_labelled_value_is_masked_whichever_way_the_stream_is_cut(form: str) -> None:
    secrets = (_SECRET_VALUE, "second2xyz")
    for i in range(len(form) + 1):
        first, whole = _relay_shown(_LEAD + form[:i], form[i:] + _TAIL)
        assert not any(s in whole for s in secrets), (form[:i], whole)
        assert not any(s in first for s in secrets), (form[:i], first)
        assert "That is all of that file." in whole


@pytest.mark.parametrize("form", _FORMS)
def test_a_labelled_value_is_masked_when_the_stream_ends_inside_it(form: str) -> None:
    for i in range(len(form) + 1):
        _, whole = _relay_shown(_LEAD + form[:i])
        assert _SECRET_VALUE not in whole, (form[:i], whole)


@pytest.mark.parametrize(
    "form",
    [f"password: |\n  {_SECRET_VALUE}\n  second2xyz\nnext: 1", f"mysql \\\n  -p{_SECRET_VALUE}"],
)
def test_the_hold_goes_on_until_the_block_or_the_command_is_over(form: str) -> None:
    relay = ThinkingRelay()
    shown = _joined_text(relay.feed(_LEAD + form[: form.index("\n") + 1]))
    assert "password" not in shown and "mysql" not in shown
    shown += _joined_text(relay.feed("  more3xyz\n" if "password" in form else "\n"))
    assert "password" not in shown and "mysql" not in shown


def test_text_after_a_closed_block_is_released() -> None:
    relay = ThinkingRelay()
    shown = _joined_text(
        relay.feed(_LEAD + "password: |\n  hunter2xyz\nnext: one two three four\n")
    )
    assert "hunter2xyz" not in shown and "next: one two three four" in shown


def test_a_block_longer_than_the_hold_bound_is_released_masked_and_the_rest_stays_masked() -> None:
    relay = ThinkingRelay()
    out = _joined_text(relay.feed(_LEAD + "password: |\n"))
    lines = [f"  secret-line-{n:04d}-{'x' * 24}\n" for n in range(400)]
    for line in lines:
        out += _joined_text(relay.feed(line))
        assert len(relay._held) < 3000  # the bound on what is held
    out += _joined_text(relay.feed("done: yes\n" + _TAIL))
    out += _joined_text(relay.flush())
    assert "secret-line-" not in out
    assert "done: yes" in out and "That is all of that file." in out


# --- the hold cannot be drifted past: long leads, forced cuts, early releases ---------------------

_LONG_LEAD = (
    "word " * 130
)  # 650 characters with no sentence end: a forced cut will fall in the form
_LONG_FORMS = [
    f"sshpass -p {_SECRET_VALUE} ssh pi@robot",
    f"mysql -u root -p{_SECRET_VALUE} db",
    f"curl -u bob:{_SECRET_VALUE} http://robot.local",
    f"password : {_SECRET_VALUE}",
    f"password: {_SECRET_VALUE}",
]


@pytest.mark.parametrize("form", _LONG_FORMS)
def test_a_forced_cut_never_falls_inside_a_command_or_a_label(form: str) -> None:
    for i in range(len(form) + 1):
        first, whole = _relay_shown(_LONG_LEAD + form[:i], form[i:] + _TAIL)
        assert _SECRET_VALUE not in whole and _SECRET_VALUE not in first, (form[:i], whole)


def test_a_forced_cut_in_minified_json_never_splits_a_key() -> None:
    body = ",".join(f'"k{n}":{n}' for n in range(80))
    text = "{" + body + f',"password":"{_SECRET_VALUE}"}}'
    assert len(body) > 600 and " " not in text
    for i in range(len(body) - 30, len(text) + 1):
        first, whole = _relay_shown(text[:i], text[i:] + _TAIL)
        assert _SECRET_VALUE not in whole and _SECRET_VALUE not in first, text[:i]


_FIVE = ("alpha1", _SECRET_VALUE, "charlie3", "delta4", "echo5", "foxtrot6", "golf7")
_PROPERTY_FORMS = [
    (f'password="alpha1 {_SECRET_VALUE} charlie3 delta4 echo5 foxtrot6 golf7 hotel8"', _FIVE),
    (
        f"password: |\n  alpha1 {_SECRET_VALUE}\n  charlie3\n  delta4 echo5\n  foxtrot6\nnext: 1",
        _FIVE,
    ),
    (f"password: 'alpha1 {_SECRET_VALUE}\n    charlie3 delta4\n    echo5 foxtrot6\nnext: 1", _FIVE),
    (
        f"mysql -uroot \\\n  -e 'a1' \\\n  -e 'c3' \\\n  -p{_SECRET_VALUE} d4\nnext",
        (_SECRET_VALUE,),
    ),
    (
        f"sshpass -v -d 3 -f /x/y -p '{_SECRET_VALUE} charlie3 delta4 echo5' ssh pi@robot\nnext",
        _FIVE,
    ),
    (f"password: [{_SECRET_VALUE}, charlie3, delta4, echo5, foxtrot6]\nnext: 1", _FIVE),
    (f"password: {_SECRET_VALUE}{'x' * 70}\nnext: 1", (_SECRET_VALUE,)),
    (f"curl -u bob:{_SECRET_VALUE}{'y' * 70} http://robot.local", (_SECRET_VALUE,)),
    (f"password{' ' * 60}: {_SECRET_VALUE}", (_SECRET_VALUE,)),
    (f"password:\n\n{_SECRET_VALUE}\nnext: 1", (_SECRET_VALUE,)),
    (f"password:\r\n \r\n  {_SECRET_VALUE}{'z' * 50}\nnext: 1", (_SECRET_VALUE,)),
    (f"password\n: {_SECRET_VALUE}\nnext: 1", (_SECRET_VALUE,)),
    (f"url redis://:{_SECRET_VALUE}{'p' * 50}@localhost:6379/0 next", (_SECRET_VALUE,)),
]


def test_whatever_the_cuts_and_the_bound_no_form_leaks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every form, every way of cutting it in two and (every 4th position) in three, with a hold
    bound small enough that most forms are released early: the shown text never holds a secret."""
    monkeypatch.setattr("solus_api.agent.thinking._PENDING_MAX", 40)
    monkeypatch.setattr("solus_api.agent.thinking._RELEASE_AT", 10)
    for form, marks in _PROPERTY_FORMS:
        text = _LEAD + form + _TAIL
        n = len(text)
        cuts: list[tuple[int, ...]] = [(i,) for i in range(n + 1)]
        cuts += [(i, j) for i in range(0, n, 4) for j in range(i, n + 1, 4)]
        for cut in cuts:
            edges = (0, *cut, n)
            pieces = [text[a:b] for a, b in zip(edges, edges[1:], strict=False)]
            shown = _streamed(*pieces)
            assert not any(m in shown for m in marks), (form, cut, shown)
            assert "That is all of that file." in shown, (form, cut, shown)


@pytest.mark.parametrize("url", _URL_FORMS)
def test_a_url_password_is_masked_when_a_forced_cut_has_no_whitespace_to_fall_on(url: str) -> None:
    """Past the force point with no whitespace, the cut falls on a non-word character: never inside
    a URL's userinfo, wherever the stream is cut."""
    text = "{" + '"k":"v",' * 90 + '"u":"' + url + '"}'
    at = text.index(_SECRET_VALUE)
    for i in range(at - 12, at + len(_SECRET_VALUE) + 12):
        _, whole = _relay_shown(text[:i], text[i:] + _TAIL)
        assert _SECRET_VALUE not in whole, (i, whole[-80:])


def test_a_long_whitespace_free_run_after_a_url_is_held_only_to_the_bound() -> None:
    """Compact JSON after a `scheme://` URL has no whitespace and no `/`: the hold stays bounded
    (and fast), the URL password never shows."""
    relay = ThinkingRelay()
    text = '{"u":"redis://:' + _SECRET_VALUE + '@h:1",' + '"k":"v",' * 10_000
    shown, start = "", time.monotonic()
    for i in range(0, len(text), 20):
        shown += _joined_text(relay.feed(text[i : i + 20]))
        assert len(relay._held) <= _PENDING_MAX + 20 + 40, i  # noqa: SLF001
    assert time.monotonic() - start < 3.0
    assert _SECRET_VALUE not in shown + _joined_text(relay.flush())
