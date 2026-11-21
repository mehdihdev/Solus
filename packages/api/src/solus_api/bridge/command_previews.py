"""Approval-card rows for the `code` server's executing tools (SOLUSDEV-317).

docs/api/code-command-execution.md §2.2 and §5.2. Every row is read back from
the server's own `code.plan` answer — the resolved absolute program, the exact
argv, cwd, environment, profile digest and sandbox — never re-assembled
cloud-side. A plan that is refused, malformed, unsandboxed, denied or too large
for the card raises `PreviewRefusal`: nothing is parked and nothing runs.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from solus_api.agent.command_names import is_workspace_relative
from solus_api.agent.command_policy import Risk, classify
from solus_api.agent.command_readonly import INFO_ONLY
from solus_api.agent.preview_refusal import PreviewRefusal
from solus_api.agent.tools.untrusted import redact_text

#: §10.1: where the server resolved the program. Anything else is "unknown".
#: "user" (SOLUSDEV-326 T22): not project code, but under HOME or writable by the person.
#: "outside" (T33): an argument resolves outside the linked folder. A card, no badge.
PROGRAM_SCOPES: Final = frozenset({"system", "user", "workspace", "device", "outside"})
#: T22: what the card shows for a plan the fork runs isolated (`[program, --version|--help]`).
ISOLATED_CWD: Final = "an empty private directory (not the linked folder)"
ISOLATION: Final = (
    "RUSTUP_TOOLCHAIN, ASDF_*, MISE_*, PYENV_VERSION, NODENV_VERSION, RBENV_VERSION, "
    "GOENV_VERSION, JENV_VERSION, PLENV_VERSION and VIRTUAL_ENV are unset"
)
#: SOLUSDEV-326 T21: the fork saw an argv value resolve to a character or block
#: device (through any spelling or symlink). The card shows the hardware risk.
DEVICE_SCOPE: Final = "device"
#: The fixed Solus capture script (§2.4); the setup file is `$1`, never interpolated.
CAPTURE_SCRIPT: Final = 'source "$1" >/dev/null 2>&1 </dev/null || exit 97; exec /usr/bin/env -0'
_CAPTURE_PREFIX: Final = (
    "/bin/bash",
    "--noprofile",
    "--norc",
    "-c",
    CAPTURE_SCRIPT,
    "solus-profile",
)
#: `sandbox-exec`, `landlock` or `landlock-abi<N>` (the server names the ABI).
SANDBOX_KIND: Final = re.compile(r"^(?:sandbox-exec|landlock(?:-abi[0-9]{1,2})?)$")
#: One `sandbox limits` row holds whole limitations up to the gate's 500-character value bound.
_LIMITS_ROW: Final = 500
_LIMITS_JOIN: Final = " | "
_SANDBOX_NOTE: Final = "writes limited to the workspace, temp and tool caches"
_CHUNK: Final = 400
#: The gate's row bound (`agent/confirmations._MAX_PREVIEW_ROWS`). `_fitted` refuses past it.
_MAX_ROWS: Final = 50
#: 40 chunks + at most 9 other rows; the `sandbox limits` rows come on top, so the longest
#: commands under the longest limitation list refuse (`_fitted`) instead of losing a row.
_JSON_COMMAND_CAP: Final = 16000
#: The legacy shlex rendering keeps its SOLUSDEV-250 bound (45 chunks + 3 rows).
_SHELL_COMMAND_CAP: Final = 18000
_CWD_CAP: Final = 500
_REASON_CAP: Final = 200
_DEFAULT_MAX_RUNTIME: Final = 3600
_DIGEST: Final = re.compile(r"^[0-9a-f]{64}$")
_PROFILE_NAME: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_WHITESPACE: Final = re.compile(r"\s+")
_NOTHING: Final = "Nothing was parked or run."
#: §2.4: the only absolute setup files a capture accepts live here.
_SYSTEM_SETUP_ROOT: Final = "/opt/ros/"


@dataclass(frozen=True)
class CommandPlan:
    """A validated `code.plan` answer."""

    argv: tuple[str, ...]
    cwd: str
    environment: str | None
    profile_name: str | None
    profile_digest: str | None
    sandbox_kind: str
    sandbox_limits: tuple[str, ...] = ()
    program_scope: str | None = None
    isolated: bool = False
    #: §3.1: the server can run this exec confined. Only then may Build trust its scope.
    confinable: bool = False


class PlanRows(list[dict[str, Any]]):
    """Card rows plus the plan's `program_scope` (§10.1), which is not a card
    row: it decides only whether Build may skip the card, never what it shows."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        program_scope: str | None,
        withheld: str | None = None,
    ) -> None:
        super().__init__(rows)
        self.program_scope = program_scope
        #: Why the scope was dropped (`not_confinable` | `not_isolated`), for the deferral log.
        self.withheld = withheld


def _refuse(detail: str) -> PreviewRefusal:
    return PreviewRefusal(f"{detail} {_NOTHING}")


def _reason(value: object) -> str:
    """The server's refusal reason as one bounded, redacted, printable line."""
    text = _WHITESPACE.sub(" ", str(value or "unknown reason"))
    printable = "".join(ch for ch in text if ch.isprintable())
    return redact_text(printable.strip())[:_REASON_CAP]


def _printable(value: str) -> bool:
    return all(ch.isprintable() for ch in value)


def _profile(value: object) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, Mapping):
        raise _refuse("The code server returned an invalid command plan.")
    name, digest = value.get("name"), value.get("digest")
    if not (isinstance(name, str) and _PROFILE_NAME.fullmatch(name)):
        raise _refuse("The code server returned an invalid command plan.")
    if not (isinstance(digest, str) and _DIGEST.fullmatch(digest)):
        raise _refuse("The code server returned an invalid command plan.")
    return name, digest


def parse_plan(plan: object) -> CommandPlan:
    """Validate a `code.plan` answer or raise `PreviewRefusal` with the reason."""
    if not isinstance(plan, Mapping):
        raise _refuse("The code server could not produce an executable plan.")
    if plan.get("ok") is not True:
        raise _refuse(
            f"The code server refused to plan this command: {_reason(plan.get('reason'))}."
        )
    argv, cwd, environment = plan.get("argv"), plan.get("cwd"), plan.get("environment")
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(arg, str) and arg and _printable(arg) for arg in argv)
        or not isinstance(cwd, str)
        or len(cwd) > _CWD_CAP
        or not _printable(cwd)
        or not (environment is None or (isinstance(environment, str) and _printable(environment)))
    ):
        raise _refuse("The code server returned an invalid command plan.")
    sandbox = plan.get("sandbox")
    kind = sandbox.get("kind") if isinstance(sandbox, Mapping) else None
    if not isinstance(kind, str) or not SANDBOX_KIND.fullmatch(kind):
        raise _refuse("The command plan has no usable OS sandbox (sandbox unavailable).")
    assert isinstance(sandbox, Mapping)
    name, digest = _profile(plan.get("profile"))
    scope = plan.get("program_scope")
    return CommandPlan(
        tuple(argv),
        cwd,
        environment,
        name,
        digest,
        kind,
        _strings(sandbox.get("limitations")),
        scope if isinstance(scope, str) and scope in PROGRAM_SCOPES else None,
        plan.get("isolated") is True,
        plan.get("confinable") is True,
    )


def _strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value[:32] if isinstance(item, str))


def _fingerprint(plan: CommandPlan, profile_name: str | None = None) -> str:
    """`profile_name` is the profile a CAPTURE writes (§9 item 6); command plans
    leave it out, so their fingerprints keep the §5.2 shape."""
    fields: dict[str, Any] = {
        "argv": list(plan.argv),
        "cwd": plan.cwd,
        "environment": plan.environment,
        "profile_digest": plan.profile_digest,
        "sandbox_kind": plan.sandbox_kind,
    }
    if profile_name is not None:
        fields["profile_name"] = profile_name
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return ":".join(digest[start : start + 16] for start in range(0, 64, 16))


def plan_fingerprint(plan: object, *, profile_name: str | None = None) -> str:
    """sha256 of canonical `{argv, cwd, environment, profile_digest, sandbox_kind}`
    (plus `profile_name` for a capture)."""
    return _fingerprint(parse_plan(plan), profile_name)


def _row(label: str, after: str) -> dict[str, Any]:
    return {"label": label, "before": None, "after": after}


def _chunked(label: str, text: str, cap: int) -> list[dict[str, Any]]:
    if len(text) > cap:
        raise _refuse("The command plan cannot fit the approval card; split the action.")
    chunks = [text[start : start + _CHUNK] for start in range(0, len(text), _CHUNK)]
    if len(chunks) == 1:
        return [_row(label, chunks[0])]
    return [_row(f"{label} {i + 1}/{len(chunks)}", chunk) for i, chunk in enumerate(chunks)]


def _sandbox_rows(plan: CommandPlan) -> list[dict[str, Any]]:
    """`sandbox`, then every limitation the server reported: whole, in order, none cut. They
    are packed into as few `sandbox limits` rows as hold them (each is at most 200 characters,
    `_reason`), so a long list never pushes one off the card."""
    packed: list[str] = []
    for item in filter(None, (_reason(item) for item in plan.sandbox_limits)):
        if packed and len(packed[-1]) + len(_LIMITS_JOIN) + len(item) <= _LIMITS_ROW:
            packed[-1] += _LIMITS_JOIN + item
        else:
            packed.append(item)
    label = "sandbox limits"
    return [
        _row("sandbox", f"{plan.sandbox_kind} — {_SANDBOX_NOTE}"),
        *(
            _row(label if len(packed) == 1 else f"{label} {i}/{len(packed)}", text)
            for i, text in enumerate(packed, 1)
        ),
    ]


def _fitted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The gate keeps 50 rows: a card that would lose one is refused, never cut."""
    if len(rows) > _MAX_ROWS:
        raise _refuse("The command plan cannot fit the approval card; split the action.")
    return rows


def _profile_text(plan: CommandPlan) -> str:
    if plan.profile_name is None or plan.profile_digest is None:
        return "none"
    return f"{plan.profile_name} · {plan.profile_digest[:12]}"


def _max_runtime(args: Mapping[str, Any]) -> str:
    value = args.get("max_runtime_seconds", _DEFAULT_MAX_RUNTIME)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _refuse("The process arguments are invalid.")
    return f"{value} s"


def _interactive(args: Mapping[str, Any]) -> str:
    """§11.2: whether the process gets a Solus pseudo-terminal (default no)."""
    value = args.get("interactive", False)
    if not isinstance(value, bool):
        raise _refuse("The process arguments are invalid.")
    return "yes" if value else "no"


def command_rows(raw: object, args: Mapping[str, Any], *, process: bool = False) -> PlanRows:
    """Rows for `code.exec` (and `code.process_start` when `process`)."""
    plan = parse_plan(raw)
    command = _chunked("command", json.dumps(list(plan.argv)), _JSON_COMMAND_CAP)
    requested_argv = args.get("argv")
    requested = classify(requested_argv)
    relative = (
        isinstance(requested_argv, list)
        and bool(requested_argv)
        and isinstance(requested_argv[0], str)
        and is_workspace_relative(requested_argv[0])
    )
    for verdict in (requested, classify(plan.argv, workspace_relative=relative)):
        if verdict.denied:
            raise _refuse(
                f"The command is denied: {verdict.reason}. Propose a direct argv instead "
                "(no shell, no &&, no pipes)."
            )
    # §10.1: only an info-only plan argv is ever isolated, so a wrong `isolated: true` cannot
    # hide another command's cwd; and an info-only plan the server did not isolate (a code
    # server older than T22) has no scope Build may trust, so it keeps its card.
    info_only = len(plan.argv) == 2 and plan.argv[1] in INFO_ONLY
    isolated = info_only and plan.isolated
    found = set(requested.risks) | _plan_risks(plan)
    risks = ", ".join(risk.value for risk in Risk if risk in found) or "none flagged"
    rows = [
        _row("program", plan.argv[0]),
        *command,
        *(
            [_row("cwd", ISOLATED_CWD), _row("isolation", ISOLATION)]
            if isolated
            else [_row("cwd", plan.cwd)]
        ),
        _row("environment", plan.environment or "none"),
        _row("profile", _profile_text(plan)),
        *_sandbox_rows(plan),
        _row("risk", risks),
        *(
            [_row("max runtime", _max_runtime(args)), _row("interactive", _interactive(args))]
            if process
            else []
        ),
        _row("plan fingerprint", _fingerprint(plan)),
    ]
    # §3.1: Build auto-runs only what the server can confine. A plan that is not confinable
    # (macOS, no trusted bubblewrap, a runtime folder, or a server older than the sandbox that
    # never answers it) has no scope Build may trust, so the command keeps its card.
    withheld = (
        "not_confinable"
        if not plan.confinable
        else "not_isolated"
        if not isolated and info_only
        else None
    )
    return PlanRows(
        _fitted(rows),
        program_scope=None if withheld else plan.program_scope,
        withheld=withheld,
    )


def _plan_risks(plan: CommandPlan) -> set[Risk]:
    """Risks only the server's plan can see: where the program and its arguments
    resolved on the person's filesystem."""
    risks = {Risk.PROJECT_SCRIPTS} if _venv_program(plan) else set()
    return risks | ({Risk.HARDWARE} if plan.program_scope == DEVICE_SCOPE else set())


def _venv_program(plan: CommandPlan) -> bool:
    """A program resolved from the workspace environment's `bin` is project-
    installed code. (The plan's `writable` entries are labels such as
    `<workspace>`, not paths, so a resolved absolute path cannot otherwise be
    placed inside the workspace from here.)"""
    env = plan.environment
    return env is not None and f"/{env.strip('/')}/bin/" in plan.argv[0]


def existing_profiles(listing: object) -> frozenset[str]:
    """Profile names from a `code.profile_list` answer; refuses when unreadable,
    because the card must say whether the capture replaces one (§9 item 6)."""
    profiles = listing.get("profiles") if isinstance(listing, Mapping) else None
    if not isinstance(profiles, list):
        raise _refuse("The existing environment profiles could not be read.")
    return frozenset(
        entry["name"]
        for entry in profiles
        if isinstance(entry, Mapping) and isinstance(entry.get("name"), str)
    )


def _capture_risk(setup_file: object, resolved: str) -> str:
    """A workspace setup file is project code; only a `/opt/ros/` file is not."""
    system = isinstance(setup_file, str) and setup_file.startswith(_SYSTEM_SETUP_ROOT)
    return (
        "none flagged"
        if system and resolved.startswith(_SYSTEM_SETUP_ROOT)
        else (Risk.PROJECT_SCRIPTS.value)
    )


def capture_rows(
    raw: object, args: Mapping[str, Any], existing: frozenset[str]
) -> list[dict[str, Any]]:
    """Rows for `code.profile_capture`: only the fixed Solus capture argv passes."""
    plan = parse_plan(raw)
    if len(plan.argv) != len(_CAPTURE_PREFIX) + 1 or plan.argv[:-1] != _CAPTURE_PREFIX:
        raise _refuse("The profile capture plan is not the fixed Solus capture script.")
    name = args.get("name")
    if not (isinstance(name, str) and _PROFILE_NAME.fullmatch(name)):
        raise _refuse("The profile name is invalid.")
    extends = args.get("extends")
    return _fitted(
        [
            _row("profile", f"{name} (replaces existing)" if name in existing else name),
            _row("setup file", plan.argv[-1]),
            _row("extends", extends if isinstance(extends, str) and extends else "none"),
            *_chunked("command", json.dumps(list(plan.argv)), _JSON_COMMAND_CAP),
            *_sandbox_rows(plan),
            _row("risk", _capture_risk(args.get("setup_file"), plan.argv[-1])),
            _row("plan fingerprint", _fingerprint(plan, name)),
        ]
    )


def legacy_rows(raw: object) -> list[dict[str, Any]]:
    """`create_environment`/`install`/`run`/`test`: the SOLUSDEV-250 rows plus
    the sandbox and the §5.2 fingerprint."""
    plan = parse_plan(raw)
    return _fitted(
        [
            *_chunked("command", shlex.join(plan.argv), _SHELL_COMMAND_CAP),
            _row("cwd", plan.cwd),
            *_sandbox_rows(plan),
            _row("plan fingerprint", _fingerprint(plan)),
        ]
    )
