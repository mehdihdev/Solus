"""The command-line rules of the redactor (`untrusted.redact_text`): `curl -u`, `sshpass -p`, the
attached `-p<secret>` of mysql, mysqldump and mariadb, the quoted-value end finders they share with
the assignment walk, and the `Pending` shapes that say a stream is cut inside one of them.

Moved out of `untrusted.py` unchanged (SOLUSDEV-326 phase review); `untrusted` re-exports what other
modules import. Nothing here imports `untrusted` (that would be a cycle)."""

import re
from collections import deque
from typing import Final, Literal, NamedTuple

REDACTED = "[REDACTED]"

#: `curl -u user:secret` / `-uuser:secret` / `--user user:secret` / `--user=user:secret`: the whole
#: secret goes. `sshpass -p secret` / `-psecret` and the attached `-p<secret>` of mysql, mysqldump
#: and mariadb (a spaced `-p` there is a prompt or a port, not a secret). All possessive or bounded.
_CURL_USER = re.compile(r"((?:^|\s)(?:-u|--user)[\s=]*+[^\s:]++:)(\S+)")
#: `mysql`, `mysqldump` and `mariadb` count wherever they stand as a word on a line (`docker exec
#: db mysql -pX`, `bash -c "mysql -pX"`): every attached `-p<value>` after one goes. The ONE
#: exemption: a `docker`/`podman` line where `run`/`create` precedes a port-mapping-shaped `-p`.
_MYSQL_WORD = re.compile(r"\b(?:mysql|mysqldump|mariadb)\b")
_ATTACHED_P = re.compile(r"(?<=\s)-p(?=\S)(\S++)")
_CONTAINER_TOOL = re.compile(r"\b(?:docker|podman)\b")
_CONTAINER_RUN = re.compile(r"\b(?:run|create)\b")
_PORT_MAPPING = re.compile(r"\d++:\d++(?::\d++)?(?:/\w++)?")
_SSHPASS = re.compile(r"\bsshpass\b")
_OPTION = re.compile(r"\s-\w")  # an option-looking word: `mysql -e`, not `mysql is`
_OPEN_TAIL = re.compile(r"(?:[ \t]|\\\r?\n)*+\Z")  # only blanks (or continuations) to the end
_CURL_OPEN = re.compile(r"(?:^|\s)(?:-u|--user)[\s=]*+(\S*+)\Z")
_NEXT_WORD = re.compile(r"(?:[ \t]|\\\r?\n)++(\S++)")
_SSHPASS_VALUE_OPTIONS: Final = frozenset("dfP")  # sshpass options that take a value
_QUOTES: Final = "'\""


def _mask_mysql_line(line: str) -> str:
    word = _MYSQL_WORD.search(line)
    if word is None:
        return line
    tool = _CONTAINER_TOOL.search(line)
    run = _CONTAINER_RUN.search(line, tool.end()) if tool else None
    out: list[str] = []
    last = pos = word.end()
    out.append(line[:last])
    while (found := _ATTACHED_P.search(line, pos)) is not None:
        pos = found.end()
        value = found.group(1)
        if run is not None and run.end() <= found.start() and _PORT_MAPPING.fullmatch(value):
            continue
        end = _quoted_value_end(line, found.start(1)) if value[0] in _QUOTES else pos
        out.extend((line[last : found.start(1)], REDACTED))
        last = pos = max(end, pos)
    out.append(line[last:])
    return "".join(out)


#: A newline that ends a command: one not escaped by a backslash (`\\`+newline or CRLF continues).
_COMMAND_END = re.compile(r"(?<!\\)(?<!\\\r)\n")


def _mask_mysql(text: str) -> str:
    """Mask the attached `-p<secret>` of mysql, mysqldump and mariadb, one logical line (a command
    with its backslash continuations) at a time."""
    return "\n".join(_mask_mysql_line(line) for line in _COMMAND_END.split(text))


def _eol(text: str, start: int) -> int:
    """The index of the newline that ends the line `start` is on (`len(text)` for the last line)."""
    end = text.find("\n", start + 1)
    return len(text) if end == -1 else end


_CLOSE: Final = {'"': re.compile(r'["\n]'), "'": re.compile(r"['\n]")}  # the quote, or the line end
_QUOTE_OR_END = re.compile(r"\s|(?<!\\)[\"']|\Z")


def _closing_quote(text: str, start: int) -> int:
    """The closing quote of the one that opens at `start`, on the same line, or -1. A `"` closes
    only unescaped (an even run of backslashes before it); `'` has no escapes."""
    quote, i = text[start], start + 1
    while (found := _CLOSE[quote].search(text, i)) is not None and found.group() == quote:
        j = found.start()
        k = j
        while text[k - 1] == "\\":
            k -= 1
        if quote == "'" or (j - k) % 2 == 0:
            return j
        i = j + 1
    return -1


def _quoted_value_end(text: str, start: int) -> int:
    """Where the value opening at the quote `start` ends: past its closing quote and glued text (a
    quote opening again there, `"a""b c"` or `'it'\\''s x'`, goes on); else the line end."""
    while (close := _closing_quote(text, start)) != -1:
        found = _QUOTE_OR_END.search(text, close + 1)
        assert found is not None  # `\Z` always matches
        if not found.group().strip():  # blank or the end of the text: the glued run is over
            return found.start()
        start = found.start()
    end = text.find("\n", start + 1)
    return len(text) if end == -1 else end


def _sshpass_secret(text: str, pos: int) -> tuple[tuple[int, int] | None, int]:
    """The password span among sshpass's OWN options (they end at the first non-option word) and
    where the walk stopped. A cluster ending in `p` takes the next word, one with `p` before its end
    the rest of that word; `-d`/`-f`/`-P` consume their value; quotes and `\\`+newline continuations
    are read through. Linear."""
    while (word := _NEXT_WORD.match(text, pos)) is not None:
        arg = word.group(1)
        body = arg.strip(_QUOTES)
        base = word.start(1) + len(arg) - len(arg.lstrip(_QUOTES))
        if not body.startswith("-") or body in ("-", "--"):
            return None, word.start(1)
        pos = word.end()
        if body.startswith("--"):
            continue
        for i, flag in enumerate(body[1:], 1):
            if flag != "p" and flag not in _SSHPASS_VALUE_OPTIONS:
                continue
            if i + 1 < len(body):  # the value is attached
                if flag == "p":
                    return _password_span(text, base + i + 1, pos)
            elif (nxt := _NEXT_WORD.match(text, pos)) is None:
                return None, pos
            elif flag == "p":
                return _password_span(text, nxt.start(1), nxt.end())
            else:
                pos = nxt.end()
            break
    return None, pos


def _password_span(text: str, start: int, word_end: int) -> tuple[tuple[int, int], int]:
    """The password at `start` and where the walk stops: a quoted one to its closing quote."""
    end = _quoted_value_end(text, start) if text[start] in _QUOTES else word_end
    end = max(end, word_end)
    return (start, end), end


def _mask_sshpass(text: str) -> str:
    """Mask the password of every `sshpass` invocation (`-p secret`, `-psecret`, `-vp secret`)."""
    out: list[str] = []
    last = 0
    walked = 0  # where the last walk stopped: an `sshpass` inside it starts no walk of its own
    for found in _SSHPASS.finditer(text):
        if found.start() < walked:
            continue
        span, walked = _sshpass_secret(
            text, max(found.end(), last)
        )  # past a password already masked
        if span is not None:
            out.extend((text[last : span[0]], REDACTED))
            last, walked = span[1], span[0]  # the password word may itself start a walk
    out.append(text[last:])
    return "".join(out)


class Pending(NamedTuple):
    """Where text that ends inside a secret value begins: cut after `start`, the label and the rest
    of its value are masked apart and neither half matches. `value` is where the secret itself
    begins; `kind` is how far it runs: its `word`, its `line` (a command, continued by a trailing
    backslash) or its `block` (the lines deeper than `indent`, the key's)."""

    start: int
    value: int
    kind: Literal["word", "line", "block"]
    indent: int = 0


def _command_open(text: str) -> Pending | None:
    """The last logical line, when more of it could still bring a secret: a backslash continuation,
    or a mysql command not over (`-p<secret>` may follow wherever the stream is cut)."""
    last = deque(_COMMAND_END.finditer(text), maxlen=1)
    start = last[0].end() if last else 0
    line = text[start:]
    word = _MYSQL_WORD.search(line)
    options = word and (_OPTION.search(line, word.end()) or not line[word.end() :].strip(" \t"))
    if line.endswith(("\\", "\\\n", "\\\r\n")) or options:
        return Pending(start, len(text), "line")
    return None


def _sshpass_open(text: str) -> Pending | None:
    """The last `sshpass`, when the text ends inside its own options or its password."""
    last = deque(_SSHPASS.finditer(text), maxlen=1)
    if not last:
        return None
    span, stop = _sshpass_secret(text, last[0].end())
    if (span is not None and span[1] == len(text)) or (
        span is None and _OPEN_TAIL.match(text, stop)
    ):
        return Pending(last[0].start(), last[0].end(), "line")
    return None


def _curl_open(text: str) -> Pending | None:
    """Text that ends in `curl -u` / `--user`, whose `user:secret` is not all here."""
    found = _CURL_OPEN.search(text)
    return Pending(found.start(), found.start(1), "word") if found else None
