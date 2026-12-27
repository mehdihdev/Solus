"""Shared untrusted-input gates for externally-advertised tools (CLAUDE.md §7).

Extracted from `mcp_tool.py` (MCP-01) so the bridge ingress (SOLUSDEV-154) can
apply the SAME gates to a companion's advertised inventory without importing the
`mcp` SDK — the reasoning layer's import graph must stay MCP-free.

Redaction (SOLUS-RUN-01): ONE gate for every untrusted result — bridge frame or
agent tool result alike (`onshape.get_variables` returns raw Onshape variables,
so a variable named `api_key` holding a token would otherwise go straight into
model context and into the persisted turn). The implementation lives HERE and
`bridge/frames.py` re-exports it, so its own callers are unchanged. LANE C
carried the pre-SOLUSDEV-60 direction (implementation in `frames.py`, this
module re-exporting); the SOLUSDEV-68 merge flipped it back, which is the flip
this docstring always anticipated. Keep exactly one implementation: making both
modules re-export from each other is an import cycle, not a re-export.
"""

import json
import re
import unicodedata
from collections import deque
from collections.abc import Iterator
from typing import Any, Final, Literal, NamedTuple

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from solus_api.agent.tools.command_redaction import (
    _CURL_USER,
    _QUOTES,
    _closing_quote,
    _command_open,
    _curl_open,
    _eol,
    _mask_mysql,
    _mask_sshpass,
    _quoted_value_end,
    _sshpass_open,
)
from solus_api.agent.tools.command_redaction import (
    REDACTED as REDACTED,  # re-exported: other modules import it from here
)
from solus_api.agent.tools.command_redaction import (
    Pending as Pending,  # re-exported
)

# Server-authored text (tool descriptions, error text) is UNTRUSTED ingested
# content — length-cap it before it reaches a descriptor or an error message
# the model will read.
UNTRUSTED_TEXT_CAP = 500
# Remote tool names become descriptor names the model reads — constrain them to
# a safe shape instead of trusting server-authored text.
SAFE_REMOTE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
# A server-authored JSON Schema is untrusted too: bound its serialized size so a
# schema-bomb can't bloat the model context or the registry.
SCHEMA_BYTES_CAP = 64_000


def contains_ref(node: object) -> bool:
    if isinstance(node, dict):
        return any(key == "$ref" or contains_ref(value) for key, value in node.items())
    if isinstance(node, list):
        return any(contains_ref(item) for item in node)
    return False


def schema_oversized(schema: dict[str, Any]) -> bool:
    try:
        return len(json.dumps(schema)) > SCHEMA_BYTES_CAP
    except (TypeError, ValueError):
        return True  # unserializable ⇒ not a schema we accept


def unsafe_schema_reason(schema: dict[str, Any]) -> str | None:
    """Why an advertised input schema is rejected, or None if it passes.

    A `$ref` passes `check_schema` yet explodes at VALIDATION time (unresolvable
    reference) — rejecting it keeps a foreign schema from ever breaking the
    registry's never-raises path.
    """
    if schema_oversized(schema):
        return "advertises an oversized schema"
    if contains_ref(schema):
        return "advertises a $ref-bearing input schema"
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return "advertises a malformed input schema"
    return None


# --------------------------------------------------------------- redaction
#
# Moved here from `bridge/frames.py` (SOLUS-RUN-01). It guarded only the bridge
# path, but a tool RESULT is the same kind of untrusted content wherever it came
# from: `onshape.get_variables` returns raw Onshape variables, so a variable
# named `api_key` holding a token would otherwise go straight into model context
# and into the persisted turn. Both sides import it from here; `bridge/frames.py`
# re-exports so its own callers are unchanged.

_SECRET_KEY = re.compile(
    r"token|secret|passw(or)?d|api[_-]?key|authorization|cookie|private[_-]?key|credential",
    re.IGNORECASE,
)
_ENTROPIC_CHARSET = re.compile(r"^[A-Za-z0-9+/=_.-]+$")
# ponytail: length/charset/distinct-chars heuristic — ≥40 spares uuid4().hex
# call-id-shaped values; a base64 secret under 40 chars slips through. Tighten
# with a real detector (e.g. detect-secrets) if field data shows leaks.
_ENTROPIC_MIN_LEN = 40
_ENTROPIC_MIN_DISTINCT = 16

#: Provider-prefixed credentials, by their public shapes. Most are shorter than the entropy
#: floor above (an AWS access key id is 20 characters), so the length/charset heuristic never
#: sees them. A prefix must start a word: `disk-…` is not an OpenAI key. A denylist of shapes
#: sure enough to mask on sight is a floor under the heuristic, not a replacement for it.
_KEY_SHAPES: Final = (
    r"(?:AKIA|ASIA)[A-Z0-9]{16}"  # AWS access key id
    r"|sk-[A-Za-z0-9_-]{20,}"  # OpenAI
    r"|gh[pousr]_[A-Za-z0-9]{36,}"  # GitHub
    r"|glpat-[A-Za-z0-9_-]{20,}"  # GitLab
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|AIza[0-9A-Za-z_-]{35}"  # Google
    r"|[sr]k_(?:live|test)_[A-Za-z0-9]{20,}"  # Stripe
)
#: A PEM private key's header line — no word rule, so it is searched, never anchored (R162).
_PEM_HEADER: Final = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_PROVIDER_KEY = re.compile(rf"(?<![A-Za-z0-9])(?:{_KEY_SHAPES})|{_PEM_HEADER.pattern}")
#: A key shape anchored at a raw word start (R160), tried beside the folded whole-form search
#: (R164): a fold such as `™` → `TM` would fail that search's word rule, so this one has none.
_KEY_AT: Final = re.compile(_KEY_SHAPES)


#: Path-shaped values are judged per SEGMENT rather than whole. A long absolute
#: path clears every bar the heuristic sets — the separator is inside the
#: charset, and enough directory names make it long and varied — so whole paths
#: were being redacted. That is not a cosmetic loss: the consent card renders
#: `cwd` and `path` rows from the companion's dry-run plan, and a card that says
#: the command runs in "[REDACTED]" cannot be consented to (SOLUSDEV-252, found
#: live approving `machine.run_command`). Segments keep the detector honest — a
#: key sitting in a path component is still one long high-entropy token.
# ponytail: ANCHORED to an absolute / `~` / `./` / drive prefix, so a long
# RELATIVE path (a deep workspace-relative one on a consent card) is still
# judged whole and can still redact. Widening this to "contains a separator"
# would exempt any slash-bearing blob, which is the bigger hole; the upgrade
# path is a real secret detector, not a looser shape rule.
_PATH_PREFIX = re.compile(r"^(?:[A-Za-z]:[\\/]|~[\\/]|\.{1,2}[\\/]|[\\/])")
_PATH_SEPARATOR = re.compile(r"[\\/]")
_BASE64_ONLY = re.compile(r"[+=]")


#: What a detector strips before it looks (M35): format characters (zero-width space and joiners),
#: combining marks (a grapheme joiner, a variation selector, an accent) and the blank fillers that
#: are letters or symbols to Unicode, so their category alone would keep them.
_INVISIBLE_CATEGORIES: Final = frozenset({"Cf", "Mn", "Me"})
_BLANK_FILLERS: Final = frozenset(map(chr, (0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800)))


#: What a stripped code point becomes in the separated form: outside every detector's charset.
_SEPARATOR: Final = "\x1f"


def _judged_forms(value: str) -> tuple[str, ...]:
    """The forms the ENTROPY detector judges `value` in (M35, R154): the raw text; NFKD (a
    fullwidth letter is its ASCII one, an accent splits off its letter) with each invisible code
    point replaced by a separator; the same with the separators dropped; and NFKC with the
    invisibles dropped. A value is a secret when any form is; what is masked is always the
    original text. Provider-shaped keys go through `_names_provider_key` instead, which needs no
    separated form: it anchors a key at each raw word start (R160).

    ponytail (R165): the folded form is searched whole AND at raw word starts, so a fullwidth or
    math-styled word run straight into an ASCII key-shaped tail (`ｘｙｚ` + `sk-…`, `㎲k-…`) is
    masked — over-redaction, accepted: it errs toward masking. An ASCII letter or digit run
    straight into a key (`xAKIA…`) is not a key, on purpose — that is what spares `disk-…`."""
    if value.isascii():
        return (value,)
    separated = "".join(
        _SEPARATOR if _invisible(c) else c for c in unicodedata.normalize("NFKD", value)
    )
    composed = "".join(c for c in unicodedata.normalize("NFKC", value) if not _invisible(c))
    return (value, separated, separated.replace(_SEPARATOR, ""), composed)


def _invisible(c: str) -> bool:
    return c in _BLANK_FILLERS or unicodedata.category(c) in _INVISIBLE_CATEGORIES


_NORMAL_FORMS: Final[tuple[Literal["NFKD", "NFKC"], ...]] = ("NFKD", "NFKC")


def _names_provider_key(value: str) -> bool:
    """Whether `value` holds a provider-shaped key (R160): in the raw text, or — for NFKD and NFKC
    each — in the text folded and with every invisible deleted (so one inside a key cannot split
    it), found EITHER by the folded text's own word rule (R164: U+33B2 folds to `μs`, so `㎲k-…`
    is `sk-…` after a `μ`) OR anchored at a raw word start (R160: `™` folds to `TM`, and the
    folded word rule alone let that `M` merge into the key after it)."""
    if _PROVIDER_KEY.search(value):
        return True
    return not value.isascii() and any(
        _key_at_raw_word_start(value, form) for form in _NORMAL_FORMS
    )


def _key_at_raw_word_start(value: str, form: Literal["NFKD", "NFKC"]) -> bool:
    """Fold `value` one code point at a time (so each fold's offset is known), drop the invisibles,
    search the result whole, and also try a key at the start of every raw code point whose
    predecessor is not an ASCII letter or digit: the text's start, an invisible, an accent, a
    symbol — whatever its fold is."""
    kept: list[str] = []
    starts: list[int] = []
    previous = ""
    for c in value:
        if not (previous.isascii() and previous.isalnum()):
            starts.append(len(kept))
        kept.extend(n for n in unicodedata.normalize(form, c) if not _invisible(n))
        previous = c
    deleted = "".join(kept)
    return _PROVIDER_KEY.search(deleted) is not None or any(
        _KEY_AT.match(deleted, start) for start in starts
    )


def _entropic_token(value: str) -> bool:
    return (
        len(value) >= _ENTROPIC_MIN_LEN
        and _ENTROPIC_CHARSET.fullmatch(value) is not None
        and len(set(value)) >= _ENTROPIC_MIN_DISTINCT
    )


def _looks_entropic(value: str) -> bool:
    # `+` and `=` never appear in a path we would want to spare, and both are
    # base64: a blob that merely STARTS with `/` gets judged whole, so the
    # per-segment relaxation cannot become an escape hatch for one.
    if _PATH_PREFIX.match(value) and not _BASE64_ONLY.search(value):
        return any(_entropic_token(part) for part in _PATH_SEPARATOR.split(value))
    return _entropic_token(value)


def safe_relative_display_path(value: object) -> str | None:
    """A conservative display exception, not filesystem access authorization."""
    if not isinstance(value, str) or not 1 <= len(value) <= 400:
        return None
    parts = value.split("/")
    if not 2 <= len(parts) <= 32:
        return None
    # Human-readable KiCad basenames can exceed the token length threshold.
    # Only a final lowercase word-separated filename gets this call-bound
    # display exception; opaque or secret-named components remain masked.
    if any(
        part in {"", ".", ".."}
        or part.strip() != part
        or re.fullmatch(r"[A-Za-z0-9_. -]+", part) is None
        or _SECRET_KEY.search(part)
        or (
            _looks_entropic(part)
            and not (
                index == len(parts) - 1
                and re.fullmatch(r"[a-z]{1,16}(?:_[a-z]{1,16}){2,8}\.kicad_(?:sch|pro|pcb)", part)
            )
        )
        for index, part in enumerate(parts)
    ):
        return None
    return value


#: SOLUSDEV-331: a design plan's own workspace paths (its `import_step` and `save` ops) are what
#: the person approves on the card, so they are call-bound display paths too.
_DESIGN_PLAN_TOOLS: Final = frozenset({"freecad.build_design", "design.dry_run"})
_MAX_PLAN_OPS: Final = 60


def _design_plan_paths(plan: object) -> frozenset[str]:
    ops = plan.get("ops") if isinstance(plan, dict) else None
    if not isinstance(ops, list):
        return frozenset()
    found = (
        safe_relative_display_path(op.get("path"))
        for op in ops[:_MAX_PLAN_OPS]
        if isinstance(op, dict)
    )
    return frozenset(path for path in found if path is not None)


def call_display_paths(tool_name: object, args: object) -> frozenset[str]:
    """Exact path arguments for known capabilities; never grants file access."""
    if not isinstance(args, dict) or not isinstance(tool_name, str):
        return frozenset()
    if tool_name in _DESIGN_PLAN_TOOLS:
        return _design_plan_paths(args.get("plan"))
    if tool_name in {"machine.read_file", "machine.write_file", "freecad.save_document"}:
        key = "path"
    elif tool_name in {
        "kicad.create_schematic",
        "kicad.get_schematic_geometry",
        "kicad.add_symbol",
        "kicad.add_wire",
        "kicad.add_net_label",
        "kicad.mark_no_connect",
        "kicad.check_erc",
        "kicad.analyze_schematic_connections",
        "kicad.set_symbol_property",
    }:
        key = "schematic_path"
    elif tool_name in {
        "kicad.sync_board_from_schematic",
        "kicad.set_board_outline",
        "kicad.place_footprints",
        "kicad.add_tracks",
        "kicad.add_zone",
        "kicad.check_board_drc",
        "kicad.get_board_geometry",
    }:
        key = "board_path"
    else:
        return frozenset()
    path = safe_relative_display_path(args.get(key))
    return frozenset({path}) if path is not None else frozenset()


def redact_value(value: Any, *, allowed_paths: frozenset[str] = frozenset()) -> Any:
    """Redact untrusted values; exact validated call-bound display paths may survive.

    Sensitive key names always win. Callers without explicit context retain the
    original detector, including its treatment of arbitrary slash-bearing blobs.
    """
    if isinstance(value, dict):
        return {
            key: (
                REDACTED
                if isinstance(key, str) and _SECRET_KEY.search(key)
                else redact_value(item, allowed_paths=allowed_paths)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, allowed_paths=allowed_paths) for item in value]
    if not isinstance(value, str):
        return value
    forms = _judged_forms(value)  # M35, R154: raw and invisibles-stripped
    if _names_provider_key(value):
        return REDACTED  # judged whole, like an entropic string: prose that carries a key goes
    if any(_looks_entropic(form) for form in forms):
        if value in allowed_paths and safe_relative_display_path(value) is not None:
            return value
        return REDACTED
    return value


#: SOLUSDEV-341: the tool whose rows name the folder's KiCad projects by workspace-relative path.
PROJECT_LISTING_TOOL: Final = "kicad.list_projects"
_PROJECT_SUFFIX: Final = ".kicad_pro"


def _listed_project_path(value: object) -> bool:
    """Whether `value` is a plain relative path to a KiCad project, judged folder by folder: a
    path of ordinary names is long and varied enough to look like one key when judged whole."""
    if not isinstance(value, str) or len(value) > 400 or not value.endswith(_PROJECT_SUFFIX):
        return False
    parts = value.removesuffix(_PROJECT_SUFFIX).split("/")
    return not _names_provider_key(value) and all(
        re.fullmatch(r"[A-Za-z0-9_. -]+", part) is not None
        and part not in {".", ".."}
        and _SECRET_KEY.search(part) is None
        and not _entropic_token(part)
        for part in parts
    )


def redact_project_listing(value: Any) -> Any:
    """`redact_value` for a project listing, keeping the `relative_path` of each row that is a
    plain project path. Every other field, and any other path, is redacted as anywhere."""
    redacted = redact_value(value)
    rows = value.get("result") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        return redacted
    kept = [
        {**safe, "relative_path": row["relative_path"]}
        if isinstance(row, dict) and _listed_project_path(row.get("relative_path"))
        else safe
        for row, safe in zip(rows, redacted["result"], strict=True)
    ]
    return {**redacted, "result": kept}


#: The words that make `<label> = value` / `<label>: value` a secret assignment.
#: A label pattern, not a credential (hence the S105 waiver).
_SECRET_LABEL_CORE: Final = (
    r"token|secret|passw(?:or)?d|api[_-]?key|authorization|cookie|private[_-]?key|credential"  # noqa: S105
    r"|(?<![A-Za-z])psk|(?<![A-Za-z])passphrase(?![A-Za-z])"  # noqa: S105 - SOLUSDEV-326 P6-T8
    r"|sshpass|mysql_pwd"  # the `sshpass -e` / mysql env-var forms (phase review)
)
#: Bare `pass` (no letter beside it) is a secret label wherever it stands in a key, as at
#: `9b9c31da`: `pass`, `db_pass`, `pass1`, `wifi_pass2`, `pass_word`, `ROOT_PASS_B64`.
_PASS_WORD: Final = r"(?<![A-Za-z])pass(?![A-Za-z])"  # noqa: S105 - label pattern
_SECRET_LABEL: Final = rf"(?:{_SECRET_LABEL_CORE}|{_PASS_WORD})"
#: `key = value` / `key: value`, quoted keys too (`"password": "x"`). Each key is matched once as a
#: whole word (anchored, possessive), then judged for a secret label anywhere in it: linear, no
#: key length capped. Whitespace may stand before the separator (`password\n: x`, as at `9b9c31da`);
#: the blanks AFTER it never cross a newline (a lone CR is read through): that is `_lines_below`'s.
_ASSIGNMENT = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]++[\"']?\s*+[=:]=?[ \t\r]*+")
_SECRET_LABEL_IN_KEY = re.compile(_SECRET_LABEL, re.IGNORECASE)
_CORE_LABEL_IN_KEY = re.compile(_SECRET_LABEL_CORE, re.IGNORECASE)
_KEY_WORDS = re.compile(r"[A-Za-z]++")
#: THE EXCEPTION for robot filter and iteration settings (`low_pass_cutoff`, `pass_through`). An
#: assignment under a `pass` key is exempt only when ALL hold: (a) the word before `pass` is in
#: `_PASS_BEFORE` or the word after it is in `_PASS_NEXT`; (b) EVERY word after `pass` is in
#: `_PASS_AFTER`; (c) the key holds `pass` once, no digit beside it; (d) the value is a plain number
#: or boolean (`_FILTER_VALUE`). Words are the key's letter runs, case-insensitive. Everything else
#: stays masked. Known over-masking: `low_pass_filter: butterworth`, a test runner's `PASS: name`.
_PASS_BEFORE: Final = frozenset(
    "low high band notch all first second last single multi two by".split()
)
_PASS_NEXT: Final = frozenset(("through", "count"))
_PASS_AFTER: Final = _PASS_NEXT | frozenset(
    "filter cutoff freq frequency hz order coeff coefficient gain band width enable enabled".split()
)
_PASS_BESIDE_DIGIT = re.compile(r"pass\d|\dpass", re.IGNORECASE)
_PLAIN_VALUE: Final = r"(?:[+-]?(?:\d++\.?\d*+|\.\d++)(?:[eE][+-]?\d++)?|true|false|yes|no|on|off)"
#: A plain number or boolean, bare or in ONE pair of matching quotes, with an optional `,` or `;`.
_FILTER_VALUE = re.compile(rf"=?(?:([\"']){_PLAIN_VALUE}\1|{_PLAIN_VALUE})[,;]?", re.IGNORECASE)


def _pass_words_exempt(key: str) -> bool:
    """Whether the key's one `pass` word sits in a filter/iteration name (see `_PASS_BEFORE`)."""
    words = [w.lower() for w in _KEY_WORDS.findall(key)]
    if words.count("pass") != 1 or _PASS_BESIDE_DIGIT.search(key):
        return False
    i = words.index("pass")
    after = words[i + 1 :]
    near = (i > 0 and words[i - 1] in _PASS_BEFORE) or (bool(after) and after[0] in _PASS_NEXT)
    return near and all(w in _PASS_AFTER for w in after)


def _key_has_secret_label(key: str) -> bool:
    """Whether an `_ASSIGNMENT` match (key, optional quote, separator) carries any secret label."""
    return _SECRET_LABEL_IN_KEY.search(key) is not None


def _is_filter_setting(key: str, value: str) -> bool:
    """The one exception: a `pass`-only key naming a filter/iteration setting with a plain value."""
    return (
        _CORE_LABEL_IN_KEY.search(key) is None
        and _pass_words_exempt(key)
        and _FILTER_VALUE.fullmatch(value) is not None
    )


_VALUE = re.compile(r"\S+")
#: SOLUSDEV-326 (P6-T8 review): a whole private-key block, written out or JSON-escaped (a body of
#: `\n`-joined base64 is one token no entropy rule sees). Without its END line (a cut key), the
#: base64 chunks that follow the header go, and prose after it stays. Bounded, so linear.
_PEM_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----"
    r"(?:[\s\S]{0,8192}?-----END [A-Z ]{0,32}PRIVATE KEY-----"
    r"|(?:(?:\\n|\s){0,8}[A-Za-z0-9+/=]{16,128}){0,512})"
)
#: `scheme://user:secret@host`: the userinfo goes, however long. The scheme is anchored and the
#: userinfo runs are possessive (no backtracking), so each `://` costs one forward scan: linear
#: without a length cap a long secret could slip past (automated review 2026-11-20).
_URL_USERINFO = re.compile(
    # userinfo runs to the LAST `@` before the first `/`, so `user:pa@ss@host` leaves nothing of
    # the password (phase review). One greedy run per `://`, bounded by whitespace or `/`.
    r"(?<![A-Za-z0-9+.-])([A-Za-z][A-Za-z0-9+.-]{0,31}://)[^\s/@:]*+:[^\s/]*@"
)

_AUTHORIZATION = re.compile(r"(authorization\s*[=:]\s*)(?:Bearer|Basic)\s+\S+", re.IGNORECASE)


#: The charset as a SET, for `_trim`. Quotes, brackets and sentence punctuation
#: around a token hid secrets from the old space-split scan — `\'ghp_…\'` and any
#: newline-joined token went unexamined, and a shell trace or a JSON error is
#: exactly where a secret sits next to punctuation.
_CHARSET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=_.-")
_WHITESPACE_SPLIT = re.compile(r"(\s+)")


def _trim(token: str) -> str:
    """Drop leading and trailing characters outside the charset.

    Two pointers, not the obvious `re.sub(r"^[^C]+|[^C]+$", ...)`: that pattern
    backtracks from every start position, measuring 0.7 s on a 16 KB unbroken
    non-charset run and growing quadratically — and this runs over the whole
    output of a failing command, so a CJK build log or a progress bar would block
    the event loop for minutes.
    """
    start, end = 0, len(token)
    while start < end and token[start] not in _CHARSET:
        start += 1
    while end > start and token[end - 1] not in _CHARSET:
        end -= 1
    return token[start:end]


#: A YAML block-scalar indicator: `|` or `>`, a chomping sign and an indentation digit in either
#: order, optional spaces or a `# comment`, then the end of the line (or of the text, which may
#: still be streaming in).
_BLOCK_SCALAR = re.compile(r"[|>](?:[+-]\d?|\d[+-]?)?[ \t]*+(?:#[^\r\n]*+)?(?=\r?\n|\Z)")


def _key_indent(text: str, key_start: int) -> int:
    """The indentation of the line a key stands on."""
    line_start = text.rfind("\n", 0, key_start) + 1
    return key_start - line_start - len(text[line_start:key_start].lstrip(" \t"))


def _block_scalar_end(text: str, pos: int, key_start: int) -> int:
    """End of the lines indented deeper than the key's line that follow `pos` (the end of the key's
    line; blank lines inside included); `len(text)` when no line at the key's depth has arrived."""
    indent = _key_indent(text, key_start)
    end = pos
    probe = pos + text.startswith("\r\n", pos)
    while probe < len(text) and text[probe] == "\n":
        stop = _eol(text, probe)
        line = text[probe + 1 : stop]
        if line.strip() and len(line) - len(line.lstrip(" \t")) <= indent:
            break
        end = probe = stop
    return end


class _Value(NamedTuple):
    """A secret-labelled value: its key, its span, how it was read (`none`: no value yet, `block`:
    lines below the key, `line`: a bracketed value, `plain`: a word or quoted run), and whether the
    filter exception spares it."""

    key_start: int
    start: int
    end: int
    kind: Literal["none", "plain", "block", "line"]
    exempt: bool = False


#: YAML tags and anchors that may stand between a label and its value (`!!str 123456`, `&a x`).
_TAG_PREFIX = re.compile(r"(?:[!&]\S*+[ \t]*+)++")
#: The next non-blank line is itself a `key:` / `key =`: the label names a parent map.
#: A `:` is a key's only when blank or the line's end follows (`user:pass` and `http://host` are
#: values, as at `9b9c31da`); an `=` is one only after a blank and never doubled (`Abcd1234=`,
#: `X==` and `a=X` are base64-padded or assignment-shaped values, masked as at `9b9c31da`).
_NEXT_KEY = re.compile(
    r"(?:\r?\n[ \t]*+)++[A-Za-z0-9_-]++[\"']?(?:[ \t]++=(?!=)|[ \t]*+:(?=\s|\Z))"
)
_NEXT_WORD_BELOW = re.compile(r"(?:\r?\n[ \t]*+)++(\S++)")


def _lines_below(text: str, key_start: int, pos: int, vp: int, key: str) -> _Value:
    """A label whose line holds no value (or only a `# comment`) at `vp`: its value is the deeper
    lines below, or else the first word of the next line, unless that line is another key (a parent
    map, or the next setting: the walk goes on into it)."""
    comment = text.startswith("#", vp)
    below = None if comment or vp > pos else _NEXT_WORD_BELOW.match(text, vp)
    if below and _is_filter_setting(key, below.group(1)):  # `two_pass:\n  7`, a filter setting
        return _Value(key_start, below.start(1), below.end(), "plain", exempt=True)
    eol = _eol(text, vp) if comment else vp
    end = max(eol, _block_scalar_end(text, eol, key_start))
    blank = not text[eol:end].strip()  # no deeper line: only blank lines lie between
    if comment or (not blank and not _NEXT_KEY.match(text, eol)):
        return _Value(key_start, pos, end, "block")
    if below and blank and not _NEXT_KEY.match(text, eol):  # a value on a line of its own
        return _Value(key_start, below.start(1), below.end(), "plain")
    return _Value(key_start, pos, vp, "plain" if vp > pos else "none")


def _quoted_value(text: str, key_start: int, pos: int, vp: int) -> _Value:
    """A quoted value runs to its closing quote; unclosed on its line it runs on over the deeper
    lines (a YAML quoted scalar may continue there)."""
    end = _quoted_value_end(text, vp)
    if _closing_quote(text, vp) != -1:
        return _Value(key_start, pos, end, "plain")
    return _Value(key_start, pos, max(end, _block_scalar_end(text, end, key_start)), "block")


def _value_after(text: str, key_start: int, pos: int, key: str) -> _Value:
    """The value of the secret-labelled `key`, whose separator ends at `pos`."""
    tag = _TAG_PREFIX.match(text, pos)
    vp = tag.end() if tag else pos
    if (block := _BLOCK_SCALAR.match(text, vp)) is not None:
        end = max(block.end(), _block_scalar_end(text, block.end(), key_start))
        return _Value(key_start, pos, end, "block")
    if vp >= len(text) or text[vp] in "\r\n#":
        return _lines_below(text, key_start, pos, vp, key)
    word = _VALUE.match(text, vp)
    end = word.end() if word else vp
    if vp == pos and _is_filter_setting(key, text[vp:end]):
        # an exempt value is a plain number or boolean, so consuming it hides no later key
        return _Value(key_start, pos, end, "plain", exempt=True)
    if text[vp] in _QUOTES:
        return _quoted_value(text, key_start, pos, vp)
    if text[vp] in "[{":
        return _Value(key_start, pos, _eol(text, vp), "line")
    return _Value(key_start, pos, end, "plain")


def _labelled_values(text: str) -> Iterator[_Value]:
    """Every value under a secret label, in order. Another key's value is NOT consumed (scanning
    resumes right after its separator), so `a=1&token=x` and compact JSON still reach the secret key
    inside it. Each search starts where the last ended: linear."""
    pos = 0
    while (key := _ASSIGNMENT.search(text, pos)) is not None:
        pos = key.end()
        if not _key_has_secret_label(key.group(0)):
            continue
        value = _value_after(text, key.start(), pos, key.group(0))
        yield value
        if value.kind != "none":
            pos = value.end


def _masked_assignments(text: str) -> str:
    """Mask the value of every assignment whose key carries a secret label."""
    out: list[str] = []
    pos = 0
    for value in _labelled_values(text):
        if value.kind == "none":
            continue
        out.append(text[pos : value.start])
        out.append(text[value.start : value.end] if value.exempt else REDACTED)
        pos = value.end
    out.append(text[pos:])
    return "".join(out)


def _bare_label(text: str) -> Pending | None:
    """Text that ends in a secret label and blanks: its separator has not arrived (`password `)."""
    body = text.rstrip()
    end = len(body) - (bool(body) and body[-1] in _QUOTES)
    start = end
    while start and (
        body[start - 1] in "_-" or (body[start - 1].isascii() and body[start - 1].isalnum())
    ):
        start -= 1
    if start == end or not _key_has_secret_label(body[start:end]):
        return None
    return Pending(start, len(text), "line")


def _open_value(text: str, value: _Value) -> Pending | None:
    """The value, if more text could still extend it: it runs to the end of the text, or only
    `Bearer` (or blanks, after a label with no value on its line) has arrived."""
    scheme = (
        value.kind == "plain" and text[value.start : value.end].lower() in ("bearer", "basic")
    ) or value.kind == "none"
    if value.end < len(text) and not (scheme and not text[value.end :].strip()):
        return None
    if value.kind in ("block", "none"):
        return Pending(value.key_start, value.start, "block", _key_indent(text, value.key_start))
    return Pending(value.key_start, value.start, "line" if value.kind == "line" else "word")


def pending_secret_start(text: str) -> Pending | None:
    """Whether `text` ENDS inside a secret value `redact_text` would mask but whose end has not
    arrived (a label with no value yet, an unclosed quote, a word cut short, a block scalar not
    over, a continued or mysql command, an `sshpass` or `curl -u` still being written), and where it
    begins. agent/thinking.py never cuts after one. Linear."""
    last = deque(_labelled_values(text), maxlen=1)  # only the last value can reach the end
    found = [
        p
        for p in (
            last and _open_value(text, last[0]),
            _bare_label(text),
            _sshpass_open(text),
            _curl_open(text),
            _command_open(text),
        )
        if p
    ]
    return min(found) if found else None


def redact_text(text: str, *, allowed_paths: frozenset[str] = frozenset()) -> str:
    """Scalar redaction for untrusted free text (SEC-M3): secret-shaped
    `key=value`/`key: value` assignments and entropic tokens are masked before
    the text can reach model context or persistence.

    Tokens are split on ANY whitespace (a command's output is lines, not one
    space-separated line) and judged with their surrounding punctuation trimmed;
    a token that reads as a secret is replaced whole, punctuation included.
    """
    masked = _PEM_BLOCK.sub(REDACTED, text)
    masked = _PROVIDER_KEY.sub(REDACTED, masked)
    masked = _URL_USERINFO.sub(lambda m: m.group(1) + REDACTED + "@", masked)
    masked = _CURL_USER.sub(lambda m: m.group(1) + REDACTED, masked)
    masked = _mask_sshpass(masked)
    masked = _mask_mysql(masked)
    masked = _AUTHORIZATION.sub(lambda m: m.group(1) + REDACTED, masked)
    masked = _masked_assignments(masked)
    parts = _WHITESPACE_SPLIT.split(masked)
    return "".join(REDACTED if _secret_token(part, allowed_paths) else part for part in parts)


def _secret_token(part: str, allowed_paths: frozenset[str]) -> bool:
    """Whether one whitespace-split token of `redact_text` reads as a secret, judged trimmed and
    in each of its judged forms (M35, R154); an allowed display path (the raw token) is spared."""
    if not part or part.isspace():
        return False
    tokens = [_trim(form) for form in _judged_forms(part)]
    if _names_provider_key(part):
        return True
    if not any(_looks_entropic(token) for token in tokens):
        return False
    raw = tokens[0]
    return not (raw in allowed_paths and safe_relative_display_path(raw) is not None)
