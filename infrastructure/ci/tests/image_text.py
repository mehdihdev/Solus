"""Text checks over the API image's Dockerfile and its runbooks (SOLUSDEV-330).

Plain functions that read text and answer lists; the cases live in test_api_image.py. They are
tripwires for the common regressions, not a proof (that module's docstring says what is). No
function here raises on any input: a line that cannot be parsed as shell is still read word by
word by the checks that look for a tool anywhere (chown, chgrp, chmod, setfacl)."""

import json
import posixpath
import re
import shlex
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import NamedTuple

APP = "/app"  # the image's WORKDIR, and the directory assumed whenever one cannot be told
# The trees that stay root-owned: the code and its environment, and the pinned decoder.
GUARDED_ROOTS = (APP, "/opt/solus")
COMPILE_STEP = (
    "RUN /app/.venv/bin/python -m compileall -q packages/api/src packages/contracts/python"
)
# ECS replaces a variable, it cannot prepend: the image's own PATH (python:3.12-slim's
# `/usr/local/bin:$PATH` over Docker's default; the Dockerfile sets none) with the venv first.
WORKER_PATH = "/app/.venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
BARE_WORKER_COMMAND = "/app/.venv/bin/arq solus_api.worker_main.WorkerSettings"

Command = tuple[list[str], str]  # a simple command's words, and the directory it runs in

_SHELL_PREFIXES = {"do", "then", "else", "!", "{", "exec", "time", "nohup"}


class _Runner(NamedTuple):
    """A command that runs the next one: its letters and long names that take the next word,
    its fixed operands (`timeout`'s duration), the letters after which it runs nothing (a
    lookup: `command -v`), and the options that set the directory the command runs in."""

    valued: str = ""
    long_valued: frozenset[str] = frozenset()
    positional: int = 0
    lookups: str = ""
    chdir: tuple[str, ...] = ()


_RUNNERS = {
    "sudo": _Runner(
        "ughpCDrtUTR",
        frozenset({"user", "group", "host", "prompt", "chdir", "role", "type", "other-user"}),
        chdir=("D", "chdir"),
    ),
    "env": _Runner("uCS", frozenset({"unset", "chdir", "split-string"}), chdir=("C", "chdir")),
    "xargs": _Runner(
        "aEdILnPs",
        frozenset({"max-args", "max-lines", "max-procs", "arg-file", "delimiter", "replace"}),
    ),
    "timeout": _Runner("ks", frozenset({"signal", "kill-after"}), positional=1),
    "command": _Runner(lookups="vV"),
    "nice": _Runner("n", frozenset({"adjustment"})),
    "ionice": _Runner("cnp", frozenset({"class", "classdata", "pid"})),
    "stdbuf": _Runner("ioe", frozenset({"input", "output", "error"})),
    "setsid": _Runner(),
}
_COMPOUND = {"if", "then", "else", "elif", "for", "while", "until", "do", "case", "{", "}"}
_SHELLS = {"sh", "bash", "dash", "ash", "zsh"}
_SEPARATOR_CHARS = set(";&|()")
_ROOT_IDS = {"root", "0", ""}
_PYTHON_REDIRECTS = (
    "PYTHONPATH|PYTHONPYCACHEPREFIX|PYTHONUSERBASE|PYTHONSTARTUP|PYTHONHOME|PYTHONPLATLIBDIR"
    "|PYTHONEXECUTABLE"
)
_PTH_WRITERS = {"tee", "cp", "mv", "install", "ln", "dd"}
_ARCHIVE = re.compile(r"\.(tar|tar\.\w+|tgz|tbz2?|txz)$")
_HEREDOC_MARK = re.compile(r"(?<![<\w])<<(-?)(['\"]?)([A-Za-z_][\w.-]*)\2")
_RUN_FLAGS = re.compile(r"^(?:--\S+\s+)+")
_SHELL_WORDS = r"(?:\S*/)?(?:sh|bash|dash|ash|zsh)(?:\s+-\S+)*"
# `<<EOS`, `sh <<EOS` or `<<EOS sh -e`: the heredoc is the RUN's own script.
_OWN_SCRIPT = re.compile(rf"^(?:{_SHELL_WORDS}\s+)?<<\S+(?:\s+{_SHELL_WORDS})?\s*$")
_FROM = re.compile(r"(?i)FROM(\s|$)")


# --- Dockerfile instructions, as Docker reads them -------------------------------------------


def _continued(lines: list[str], index: int) -> tuple[str, int]:
    """One instruction line with its `\\` continuations joined. A comment line is dropped before
    continuation is read (a commented-out `# RUN a \\` continues nothing); a comment line (or an
    empty line) inside a continuation is dropped and the continuation goes on, as Docker does."""
    joined = lines[index].strip()
    index += 1
    while joined.endswith("\\") and not joined.startswith("#") and index < len(lines):
        following = lines[index].strip()
        index += 1
        if following and not following.startswith("#"):
            joined = f"{joined[:-1].rstrip()} {following}"
    return joined, index


def _heredoc_bodies(line: str, lines: list[str], index: int) -> tuple[list[list[str]], int]:
    if line.split(" ", 1)[0].upper() not in ("RUN", "COPY", "ADD"):
        return [], index
    bodies = []
    for dash, _, name in _HEREDOC_MARK.findall(line):
        body = []
        while index < len(lines) and (lines[index].lstrip("\t") if dash else lines[index]) != name:
            body.append(lines[index])
            index += 1
        bodies.append(body)
        index += 1
    return bodies, index


def _folded(line: str, bodies: list[list[str]]) -> str:
    """A RUN whose own script is its one heredoc (`RUN <<EOS`, `RUN bash <<EOS`) becomes `RUN`
    and the script's lines, newlines kept, so a `#` comment ends at the end of its own line. Any
    other heredoc (a COPY or ADD writing a file, a `cat > f <<EOF` in a RUN) is the content of
    a file, not a step: only the instruction line stays."""
    keyword, _, rest = line.partition(" ")
    script = _RUN_FLAGS.sub("", rest.strip())
    is_script = keyword.upper() == "RUN" and len(bodies) == 1 and _OWN_SCRIPT.match(script)
    if not is_script or _foreign_shebang(bodies[0]):
        return line
    return "RUN " + "\n".join(bodies[0])


def _foreign_shebang(body: list[str]) -> bool:
    """`#!/usr/bin/env python3` (any interpreter but a shell) makes the body not shell; `env`
    and its options (`env -S bash -e`) are passed over."""
    words = body[0][2:].split() if body and body[0].startswith("#!") else []
    names = [
        PurePosixPath(w).name for w in words if w[:1] != "-" and PurePosixPath(w).name != "env"
    ]
    return bool(names) and names[0] not in _SHELLS


def _instructions(text: str) -> list[str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    instructions = []
    index = 0
    while index < len(lines):
        line, index = _continued(lines, index)
        if line and not line.startswith("#"):
            bodies, index = _heredoc_bodies(line, lines, index)
            instructions.append(_folded(line, bodies))
    return instructions


def final_stage(text: str) -> list[str]:
    """The last stage's instructions (after the last FROM, any case), heredocs folded."""
    instructions = _instructions(text)
    starts = [index for index, line in enumerate(instructions) if _FROM.match(line)]
    return instructions[starts[-1] + 1 :] if starts else instructions


def users_before_compile(instructions: list[str]) -> list[str]:
    if COMPILE_STEP not in instructions:
        return ["no bytecode compile step"]
    compiled = instructions.index(COMPILE_STEP)
    return [line for line in instructions[:compiled] if line.split(" ", 1)[0].upper() == "USER"]


# --- Shell commands, and the directory each runs in ------------------------------------------


def _runner_options(rest: list[str], runner: _Runner) -> dict[str, str]:
    """A runner's options, taken off the front of `rest` (its words after the runner's name):
    `--name=value`, `--name value` for a long name that takes a word, and short clusters."""
    options: dict[str, str] = {}
    while rest and rest[0][:1] == "-" and rest[0] != "-":
        word = rest.pop(0)
        if word == "--":
            break
        if word.startswith("--"):
            name, eq, value = word[2:].partition("=")
            takes_next = not eq and name in runner.long_valued and rest
            options[name] = rest.pop(0) if takes_next else value
        else:
            _cluster(word, runner.valued, rest, options)
    return options


def _runner_cwd(options: dict[str, str], runner: _Runner, cwd: str) -> str:
    """`env -C <dir>` and `sudo -D <dir>` run the command there; a directory that cannot be
    told is /app, the refusing side."""
    dirs = [options[name] for name in runner.chdir if name in options]
    return (_resolved(dirs[-1], cwd) or APP) if dirs else cwd


def _command_at(words: list[str], cwd: str) -> tuple[int | None, str]:
    """The index of the command's own name, past `exec`, `time`, assignments, a flag, and a
    command runner with its options (`sudo -u root`, `timeout 300`, `xargs -n1`, `nice -n 10`),
    and the directory it runs in. None after a lookup (`command -v x` runs nothing)."""
    index = 0
    while index < len(words):
        word = words[index]
        runner = _RUNNERS.get(PurePosixPath(word).name)
        if runner is not None:
            rest = words[index + 1 :]
            options = _runner_options(rest, runner)
            if set(runner.lookups) & options.keys():
                return None, cwd
            cwd = _runner_cwd(options, runner, cwd)
            index = len(words) - len(rest) + runner.positional
        elif word in _SHELL_PREFIXES or re.match(r"\w+=", word) or word[:1] == "-":
            index += 1
        else:
            return index, cwd
    return None, cwd


def _head(words: list[str]) -> int | None:
    return _command_at(words, APP)[0]


def _resolved(path: str, cwd: str) -> str | None:
    """An absolute, normalised path; None when it cannot be told (a variable, `~`, a command)."""
    if not path or path[0] == "~" or "$" in path or "`" in path:
        return None
    return "/" + posixpath.normpath(posixpath.join(cwd, path)).lstrip("/")


def _within_guarded(full: str) -> bool:
    return any(full == root or full.startswith(root + "/") for root in GUARDED_ROOTS)


def _guarded(path: str, cwd: str = APP) -> bool:
    """A path resolved against the directory the command runs in is a guarded root, under one,
    or `/`; a path that cannot be resolved counts as guarded."""
    full = _resolved(path, cwd)
    return full is None or full == "/" or _within_guarded(full)


def _next_cwd(words: list[str], cwd: str, separator: str, plain: bool) -> str:
    """After `cd <dir>` joined by `;` or `&&` at the top level, the commands run in <dir>. A
    `cd` in a subshell, a pipe, a branch, a loop or the background, or to a directory that
    cannot be told, leaves the directory unknown: /app, the refusing side."""
    head = _head(words)
    if head is None or words[head] != "cd":
        return cwd
    operands = [word for word in words[head + 1 :] if word not in ("-L", "-P", "-e", "-@")]
    if not plain or separator not in (";", "&&") or len(operands) != 1 or operands[0] == "-":
        return APP
    return _resolved(operands[0], cwd) or APP


def _tokens(script: str) -> list[str] | None:
    """The shell words and separators; a line break separates commands (so a `#` comment ends
    at the end of its own line). None when the text is not shell (an unclosed quote...)."""
    lexer = shlex.shlex(
        script.replace("\\\n", " ").replace("\n", "\n;"), posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return None


def _sequence(tokens: list[str], cwd: str) -> list[Command]:
    commands: list[Command] = []
    words: list[str] = []
    depth = 0
    plain = not _COMPOUND & set(tokens)
    for token in [*tokens, ";"]:
        if not token or not set(token) <= _SEPARATOR_CHARS:
            words.append(token)
            continue
        if words:
            commands.extend(_expanded(words, cwd))
            cwd = _next_cwd(words, cwd, token, plain and depth == 0)
            words = []
        depth += token.count("(") - token.count(")")
    return commands


def _exec_form(script: str) -> list[str] | None:
    if not script.startswith("["):
        return None
    try:
        argv = json.loads(script)
    except (ValueError, RecursionError):
        return None  # `[ -d x ] || ...` is the shell's test (and `[[[...` too deep), not argv
    is_argv = isinstance(argv, list) and all(isinstance(word, str) for word in argv)
    return argv if is_argv else None


def shell_commands(script: str, cwd: str = APP) -> list[Command]:
    """The simple commands of a script, split at `;`, `&&`, `||`, `|`, `&`, parentheses and line
    breaks, every `sh -c` string opened, each with the directory it runs in. Text that is not
    shell is split at those characters into plain words, run in an unknown directory."""
    argv = _exec_form(script.strip())
    if argv is not None:
        return _expanded(argv, cwd)
    tokens = _tokens(script)
    if tokens is None:
        parts = re.split(r"[;&|()\n]+", script)
        return [(part.split(), APP) for part in parts if part.split()]
    return _sequence(tokens, cwd)


def _expanded(words: list[str], cwd: str) -> list[Command]:
    """`sh -c '<script>'` (any shell, `-c` alone or in a cluster) is its script's commands; a
    `cd` inside it does not move the commands after it."""
    head = _head(words)
    if head is None or PurePosixPath(words[head]).name not in _SHELLS:
        return [(words, cwd)]
    flags = [i for i, w in enumerate(words) if i > head and re.fullmatch(r"-[a-z]*c[a-z]*", w)]
    if not flags or flags[0] + 1 >= len(words):
        return [(words, cwd)]
    return shell_commands(words[flags[0] + 1], cwd)


def _run_commands(line: str, cwd: str = APP) -> list[Command]:
    keyword, _, rest = line.partition(" ")
    if keyword.upper() != "RUN":
        return []
    return shell_commands(_RUN_FLAGS.sub("", rest.strip() + " ").strip(), cwd)


# --- Grants of ownership or shared write under /app --------------------------------------------


def _cluster(word: str, valued: str, rest: list[str], options: dict[str, str]) -> None:
    for index, letter in enumerate(word[1:], start=2):
        if letter in valued:
            options[letter] = word[index:] or (rest.pop(0) if rest else "")
            return
        options[letter] = ""


def _options(
    args: list[str], valued: str, long_valued: frozenset[str] = frozenset()
) -> tuple[dict[str, str], list[str]]:
    """Short options (a letter in `valued` takes the rest of its cluster or the next word), long
    options (`--name=value`, or the next word for a name in `long_valued`), and the operands."""
    options: dict[str, str] = {}
    operands: list[str] = []
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return options, operands + rest
        if word.startswith("--"):
            name, eq, value = word[2:].partition("=")
            takes_next = not eq and name in long_valued and rest
            options[name] = rest.pop(0) if takes_next else value
        elif word.startswith("-") and len(word) > 1:
            _cluster(word, valued, rest, options)
        else:
            operands.append(word)
    return options, operands


def _clause_grants(clause: str) -> bool:
    match = re.fullmatch(r"([ugoa]*)([-+=])([rwxXst]*|[ugo])", clause)
    if match is None:
        return True  # a mode this check cannot read is refused, not guessed
    who, op, perms = match.groups()
    shared = not who or bool(set(who) & set("goa"))
    return shared and op != "-" and ("w" in perms or perms in ("u", "g", "o"))


def _mode_grants_shared_write(mode: str) -> bool:
    """True when the mode gives write to group or other: octal 0o022 bits, or a symbolic clause
    adding/setting `w` (or copying a class) for g, o, a or nobody named. `+x` and `go-w` do not."""
    if re.fullmatch(r"[0-7]{1,4}", mode):
        return bool(int(mode, 8) & 0o022)
    return any(_clause_grants(clause) for clause in mode.split(","))


def _chmod_grants(args: list[str], cwd: str) -> bool:
    """`--reference=<file>` copies a mode this check cannot read: it is read as the mode
    (unreadable, so refused) and refused only on a guarded operand, as any mode is."""
    operands = [arg for arg in args if not re.fullmatch(r"-[RcfvH]+|--\w[\w-]*", arg)]
    if not operands:
        return True
    mode, paths = operands[0], operands[1:]
    under = not paths or any(_guarded(path, cwd) for path in paths)
    return _mode_grants_shared_write(mode) and under


def _gives_away(spec: str) -> bool:
    """An owner spec (`user`, `user:group`, `user.group`, `:group`) naming anyone but root."""
    return any(part not in _ROOT_IDS for part in re.split(r"[:.]", spec, maxsplit=1))


def _owner_change_grants(args: list[str], cwd: str, gives_away: Callable[[str], bool]) -> bool:
    """Refused unless it gives the paths to root or every path is outside /app."""
    if any(arg.startswith("--reference") for arg in args):
        return True
    _, operands = _options(args, valued="")
    if not operands:
        return True
    paths = operands[1:]
    return gives_away(operands[0]) and (not paths or any(_guarded(p, cwd) for p in paths))


def _chown_grants(args: list[str], cwd: str) -> bool:
    return _owner_change_grants(args, cwd, _gives_away)


def _chgrp_grants(args: list[str], cwd: str) -> bool:
    return _owner_change_grants(args, cwd, lambda group: group not in _ROOT_IDS)


def _install_grants(args: list[str], cwd: str) -> bool:
    long_valued = frozenset({"owner", "group", "mode", "target-directory", "suffix"})
    options, operands = _options(args, valued="ogmtS", long_valued=long_valued)
    owners = [options[key] for key in ("o", "g", "owner", "group") if key in options]
    mode = options.get("m", options.get("mode"))
    target = options.get("t") or options.get("target-directory") or (operands or ["/"])[-1]
    shared = mode is not None and _mode_grants_shared_write(mode)
    return (any(map(_gives_away, owners)) or shared) and _guarded(target, cwd)


def _mkdir_grants(args: list[str], cwd: str) -> bool:
    options, paths = _options(args, valued="mZ", long_valued=frozenset({"mode", "context"}))
    mode = options.get("m", options.get("mode"))
    granted = mode is not None and _mode_grants_shared_write(mode)
    return granted and any(_guarded(path, cwd) for path in paths or ["."])


def _tar_grants(args: list[str], cwd: str) -> bool:
    """Extraction (any spelling: `x`, `-xzf`, `--extract`, `--get`) restores the archive's own
    modes (and, as root, owners): refused into /app, resolved against the command's directory."""
    if args and re.fullmatch(r"[A-Za-z]+", args[0]):
        args = [f"-{args[0]}", *args[1:]]  # the old style: `tar xvf a.tar`
    long_valued = frozenset({"file", "directory"})
    options, _ = _options(args, valued="fCbHKLNTVXgI", long_valued=long_valued)
    extracting = bool({"x", "extract", "get"} & options.keys())
    target = options.get("C") or options.get("directory") or "."
    return extracting and _guarded(target, cwd)


def _unzip_grants(args: list[str], cwd: str) -> bool:
    """Extraction of an archive operand (restores the stored Unix modes) into `-d <dir>`, or the
    command's directory. No archive, a listing or test (`-l -v -t -z -Z`), a stdout form (`-p`,
    `-c`) or help (`-h`, `--help`, `--version`) writes nothing."""
    options, operands = _options(args, valued="d")
    writes_nothing = set("lvtzZpch") | {"help", "version"}
    if not operands or writes_nothing & options.keys():
        return False
    return _guarded(options.get("d") or ".", cwd)


def _umask_grants(args: list[str], cwd: str) -> bool:
    """An octal mask that does not mask 022, or a symbolic one (`u=rwx,g=rx,o=` names what is
    allowed) that allows group or other write: every later file of the step is shared-writable."""
    values = [arg for arg in args if not arg.startswith("-")]
    if not values:
        return False  # prints the mask
    if re.fullmatch(r"[0-7]{1,4}", values[0]):
        return int(values[0], 8) & 0o022 != 0o022
    return _mode_grants_shared_write(values[0])


def _setfacl_grants(args: list[str], cwd: str) -> bool:
    return True


# Looked for anywhere in a command (`find ... -exec chmod`, `xargs chown`); the second set only
# as the command itself, past any runner (`apt-get install` is not `install`, `xargs tar` is
# `tar`).
_ANYWHERE: dict[str, Callable[[list[str], str], bool]] = {
    "chmod": _chmod_grants,
    "chown": _chown_grants,
    "chgrp": _chgrp_grants,
    "setfacl": _setfacl_grants,
}
_AT_HEAD: dict[str, Callable[[list[str], str], bool]] = {
    "install": _install_grants,
    "mkdir": _mkdir_grants,
    "tar": _tar_grants,
    "unzip": _unzip_grants,
    "umask": _umask_grants,
}


def _command_grants(words: list[str], cwd: str) -> bool:
    names = [PurePosixPath(word).name for word in words]
    head, cwd = _command_at(words, cwd)
    if head is None:
        return False  # nothing runs: only prefixes, or a lookup (`command -v chmod`)
    for tool, grants in _ANYWHERE.items():
        if tool in names and grants(words[names.index(tool) + 1 :], cwd):
            return True
    check = _AT_HEAD.get(names[head])
    return check is not None and check(words[head + 1 :], cwd)


def _split_words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _copy_grants(keyword: str, rest: str, workdir: str) -> bool:
    """`--chown` to anyone but root, a `--chmod` that grants shared write, or an ADD of a local
    archive (unpacked with its own modes), when the destination is guarded. The paths are read
    from the JSON form (`ADD ["a.tgz", "/app/"]`) when it is one."""
    stripped = rest.strip()
    body = _RUN_FLAGS.sub("", stripped + " ").strip()
    words = _split_words(stripped[: len(stripped) - len(body)])
    flags = dict(word[2:].partition("=")[::2] for word in words if word.startswith("--"))
    argv = _exec_form(body)
    paths = _split_words(body) if argv is None else argv
    owner, mode = flags.get("chown"), flags.get("chmod")
    unpacks = keyword == "ADD" and any(
        _ARCHIVE.search(src) and "://" not in src for src in paths[:-1]
    )
    granted = (owner is not None and _gives_away(owner)) or unpacks
    granted = granted or (mode is not None and _mode_grants_shared_write(mode))
    return granted and _guarded((paths or ["."])[-1], workdir)


def _workdir(rest: str, workdir: str) -> str | None:
    """A WORKDIR operand as Docker reads it: one shell word, quotes removed. Anything else (two
    words, a variable, `~`) cannot be told: None."""
    words = _split_words(rest)
    return _resolved(words[0], workdir) if len(words) == 1 else None


def ownership_or_write_grants(instructions: list[str]) -> list[str]:
    """The instructions that hand a guarded path to a user other than root (`chown`, `chgrp`,
    `COPY/ADD --chown`, `install -o/-g`, `setfacl`), grant group/other write there (`chmod`,
    `--chmod`, `install -m`, `mkdir -m`, an open `umask`), or unpack an archive there (`tar x`,
    ADD of a local archive). A relative path resolves against the last WORKDIR (from /app) and
    any `cd` before it in the same RUN. A WORKDIR on or under a guarded root after a USER that
    is not root is refused too: the builder creates a missing WORKDIR owned by that user. The
    guarded roots are GUARDED_ROOTS (and `/`, and any path that cannot be resolved)."""
    refused = []
    workdir, user = APP, "root"
    for line in instructions:
        keyword, _, rest = line.partition(" ")
        keyword = keyword.upper()
        if keyword == "USER":
            user = rest.strip().split(":", 1)[0]
        elif keyword == "WORKDIR":
            full = _workdir(rest, workdir)
            if user not in _ROOT_IDS and (full is None or _within_guarded(full)):
                refused.append(line)
            workdir = full or APP
        elif keyword in ("COPY", "ADD") and _copy_grants(keyword, rest, workdir):
            refused.append(line)
        elif any(_command_grants(words, cwd) for words, cwd in _run_commands(line, workdir)):
            refused.append(line)
    return refused


# --- Python search-path redirects -------------------------------------------------------------


def _writes_pth(words: list[str]) -> bool:
    """A `.pth` path redirected into (`>`, `>>`) or handed to tee, cp, mv, install, ln or dd:
    site-packages runs every `.pth` line at interpreter start, `-I` included."""
    pairs = zip(words, words[1:], strict=False)
    redirected = [after for before, after in pairs if before.endswith(">")]
    head = _head(words)
    writer = head is not None and PurePosixPath(words[head]).name in _PTH_WRITERS
    operands = words[head + 1 :] if writer and head is not None else []
    return any(word.endswith(".pth") for word in redirected + operands)


def python_path_overrides(text: str) -> list[str]:
    """Any assignment (ENV, ARG default, an export in the entrypoint) or legacy `ENV NAME value`
    of a variable that points Python at another import, bytecode, home or startup tree, and
    any RUN step that writes a `.pth` file. Comment lines are not settings."""
    lines = text.replace("\r\n", "\n").splitlines()
    live = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    assigned = re.findall(rf"\b({_PYTHON_REDIRECTS})\s*=", live)
    legacy = re.findall(rf"(?mi)^\s*ENV\s+({_PYTHON_REDIRECTS})\s", live)
    stage = final_stage(text)
    pth = [line for line in stage if any(_writes_pth(words) for words, _ in _run_commands(line))]
    return assigned + legacy + pth


# --- The worker's start in the runbooks and task definitions -----------------------------------

# `uv`, up to 8 global options (`--directory /app`, `--no-cache`, `-q`), then `run`. The option
# loop is bounded and there is no `.*` tail, so one try costs at most 9 words; whether arq or
# uvicorn follows is told from the last server word's position (_uv_reaches_server).
_UV_START = re.compile(
    r"\buv\b(?:[\"',\s]+-[^\s\"',]+(?:[\"',\s]+[^\s\"',-][^\s\"',]*)?){0,8}[\"',\s]+run\b"
)
_SERVER = re.compile(r"\b(?:arq|uvicorn)\b")
_JSON_ARRAY = re.compile(r"\[\s*\"[^\[\]]*\]")
_ARGV_KEYS = ("entryPoint", "command")
_WORKER_ENTRY_POINT = re.compile(r'"?entryPoint"?\s*:\s*\[\s*"/app/\.venv/bin/arq"\s*\]')
_WORKER_COMMAND = re.compile(
    r'"?command"?\s*:\s*\[\s*"solus_api\.worker_main\.WorkerSettings"\s*\]'
)
_API_FIRST_WORDS = re.compile(r"runs no migrations.*API task first", re.S)


def _argv_part(node: object) -> list[str]:
    if isinstance(node, str):
        return [node]
    return [item for item in node if isinstance(item, str)] if isinstance(node, list) else []


def _json_argvs(document: object) -> list[list[str]]:
    """Every object's `entryPoint` + `command`, joined in that order, anywhere in the document;
    walked with an explicit stack, so no nesting depth the parser accepts can overflow it."""
    argvs: list[list[str]] = []
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            own = [word for key in _ARGV_KEYS for word in _argv_part(node.get(key))]
            argvs.extend([own] if own else [])
            node = list(node.values())
        if isinstance(node, list):
            stack.extend(reversed(node))
    return argvs


def _uv_reaches_server(text: str) -> bool:
    """A `uv ... run` start with arq or uvicorn after it. Text with no server word is passed
    over by one cheap search; otherwise the first start is found once and compared with the
    last server word, so no start rescans the rest of the text."""
    servers = [match.start() for match in _SERVER.finditer(text)]
    start = _UV_START.search(text) if servers else None
    return start is not None and servers[-1] >= start.end()


def _split_text_argv(text: str) -> list[str]:
    """In prose or partial JSON: the first `entryPoint` array followed by the first `command`
    array, so `["uv"]` + `["run", "arq", ...]` reads as one argv."""
    arrays = [re.search(rf'"?{key}"?\s*:\s*\[([^\]]*)\]', text) for key in _ARGV_KEYS]
    argv = " ".join(" ".join(re.findall(r'"([^"]*)"', m.group(1))) for m in arrays if m)
    return [argv] if all(arrays) and _uv_reaches_server(argv) else []


def uv_wrapped_starts(text: str) -> list[str]:
    """Where `uv run` (any flags, a continued line, a JSON argv on one line or many, an
    entryPoint of `uv` with a command of `run ...`) reaches arq or uvicorn. A JSON document is
    walked as parsed JSON; any other text is read with its JSON arrays put on one line."""
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        joined = _JSON_ARRAY.sub(lambda m: " ".join(m.group(0).split()), text.replace("\\\n", " "))
        lines = [line for line in joined.splitlines() if _uv_reaches_server(line)]
        return lines + _split_text_argv(joined)
    return [" ".join(argv) for argv in _json_argvs(document) if _uv_reaches_server(" ".join(argv))]


def worker_start_problems(text: str) -> list[str]:
    """What a worker-start instruction lacks: the entry point override to the environment's own
    arq, the command naming WorkerSettings, VIRTUAL_ENV, the whole PATH, the API deployed first;
    and no bare one-string command left."""
    checks = {
        "entryPoint override": _WORKER_ENTRY_POINT.search(text) is None,
        "command": _WORKER_COMMAND.search(text) is None,
        "VIRTUAL_ENV": "VIRTUAL_ENV=/app/.venv" not in text,
        "bare command": BARE_WORKER_COMMAND in text,
        "whole PATH": f"PATH={WORKER_PATH}" not in text,
        "API first": _API_FIRST_WORDS.search(text) is None,
    }
    return [name for name, failed in checks.items() if failed]
