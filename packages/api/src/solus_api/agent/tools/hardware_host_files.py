"""SOLUSDEV-326 P6: split from hardware_host_cards.py, a pure move (phase review)."""

from __future__ import annotations

import asyncio
import difflib
import posixpath
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from solus_api.agent.cards import chip, single_line
from solus_api.agent.tools.hardware_card_words import _line_row, _refusal_of
from solus_api.agent.tools.hardware_cards import (
    _ID,
)
from solus_api.agent.tools.hardware_host_cards import (
    _HOST_BACKUP,
    _HOST_CHANGED,
    _HOST_CONTENT_MAX,
    _HOST_DIFF_LINES,
    _HOST_DIFF_ROWS,
    _HOST_PATH,
    _HOST_READ_MAX,
    _HOST_ROBOT_TEXT,
    _HOST_TOO_BIG,
    _HOST_UNIT,
    HOST_BACKUPS,
    HOST_RESTART_TIMEOUT_S,
    HOST_WRITE_TIMEOUT_S,
    RESTART_HOST_SERVICE,
    WRITE_HOST_FILE,
    HostCard,
    _host_card,
    _host_off,
    _host_path_refusal,
    _host_robot_text,
    _host_state_word,
    _host_write_refusal,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.untrusted import redact_text
from solus_api.bridge.tool import _diff_rows
from solus_api.contracts.action_gate import Card
from solus_api.hardware.ssh_hosts import (
    HOSTS,
    _brain,
)

if TYPE_CHECKING:
    pass


# --------------------------------------------------------------------------- write_host_file


def _host_shown_line(line: str) -> str:
    """One file line for a card: exact text, and a note when it has no newline of its own."""
    text = line.removesuffix("\n")
    if not all(ch.isprintable() or ch == "\t" for ch in text) or len(text) > 400:
        raise _refusal_of(
            "A line of this change cannot be shown whole, so Solus does not write it."
        )
    return text if line.endswith("\n") else f"{text} [no newline at end of file]"


def _host_change_rows(old: str, new: str) -> list[dict[str, Any]]:
    """The whole change as rows: each changed line, before and after. Refuses (ToolException)
    what a card cannot show whole: nothing changed, too long, too many lines, or secret-shaped."""
    if old == new:
        raise _refusal_of("That text is already the file's content: there is no change to write.")
    before, after = old.splitlines(keepends=True), new.splitlines(keepends=True)
    if len(before) + len(after) > _HOST_DIFF_LINES:
        raise _refusal_of(_HOST_TOO_BIG)
    rows: list[dict[str, Any]] = []
    if abs(len(before) - len(after)) > _HOST_DIFF_ROWS:  # each such line is a row of its own
        raise _refusal_of(_HOST_TOO_BIG)
    # the default autojunk: a non-minimal diff only means more rows (refused), and a file of
    # many identical lines no longer costs quadratic time
    matcher = difflib.SequenceMatcher(None, before, after)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            was = _host_shown_line(before[i1 + k]) if i1 + k < i2 else None
            now = _host_shown_line(after[j1 + k]) if j1 + k < j2 else None
            if was is not None and now is not None:
                label = f"Line {i1 + k + 1}"
            else:
                label = f"Line {i1 + k + 1} removed" if now is None else f"Line {j1 + k + 1} added"
            rows.append({"label": label, "before": was, "after": now})
        if len(rows) > _HOST_DIFF_ROWS:
            raise _refusal_of(_HOST_TOO_BIG)
    shown = (value for row in rows for value in (row["before"], row["after"]) if value)
    if any(redact_text(value) != value for value in shown):
        raise _refusal_of(
            "The change holds secret-shaped values a card cannot show, so Solus does not write it."
        )
    return rows


class WriteHostFile(HostCard):
    name = WRITE_HOST_FILE
    working_line = "Preparing to write a file on the robot computer"
    description = (
        "Write one file on a robot computer (host_id, path): the whole new text as content, or "
        "restore_backup true to put back the backup the last write returned. Only a file "
        "hardware.read_host_file read this session, in an approved folder; it must be unchanged "
        "since. The card shows the full diff and the old file is kept beside it. Parks a card."
    )
    params = {
        "type": "object",
        "properties": {
            "host_id": _ID,
            "path": _HOST_PATH,
            "content": {"type": "string", "maxLength": _HOST_CONTENT_MAX},
            "restore_backup": {"const": True},
        },
        "required": ["host_id", "path"],
        "additionalProperties": False,
    }
    consent = "Write the shown change to the shown file on the shown computer"
    timeout = HOST_WRITE_TIMEOUT_S

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        if ("content" in args) == ("restore_backup" in args):
            raise _refusal_of("Give either content or restore_backup, not both or neither.")
        _host_path_refusal(str(args["path"]), "file")
        path = posixpath.normpath(str(args["path"]))
        _host_write_refusal(path)
        async with self.sessions() as session:
            spec, fp, brain_id = await self._target(session, args["host_id"])
            known = (await _brain(session, self.project_id, self.user_id, brain_id)).attrs
        folders = known.get("approved_folders") or []
        root = max((f for f in folders if path.startswith(f + "/")), key=len, default=None)
        if root is None:
            raise _refusal_of(
                "Approve its folder first (hardware.approve_host_folder).",
                ToolErrorCode.UNAUTHORIZED,
            )
        read = HOSTS.read_hash(self.project_id, self.user_id, brain=brain_id, realpath=path)
        if read is None:
            raise _refusal_of(
                "Read the file first (hardware.read_host_file): only a file read this "
                "session is written.",
                ToolErrorCode.UNAUTHORIZED,
            )
        rel = path[len(root) + 1 :]
        remote = await _host_off(self.hosts().host, spec, fp)
        old = await self._text(remote, root, rel, expect=read)
        backup = None
        if "restore_backup" in args:
            backup = HOST_BACKUPS.get((self.project_id, self.user_id, brain_id, path))
            if backup is None:
                raise _refusal_of(
                    "No backup of this file came from this session.", ToolErrorCode.NOT_FOUND
                )
            new = await self._text(remote, root, posixpath.join(posixpath.dirname(rel), backup))
        else:
            new = str(args["content"])
        shown = {**self._base(spec), "path": path, "root": root, "rel": rel, "sha": read}
        shown.update(old=old, new=new, backup=backup)
        # refused here when it cannot be shown whole; off the loop, the diff is CPU work
        await asyncio.to_thread(self.rows, {"shown": shown})
        return shown

    async def _text(self, remote: Any, root: str, rel: str, *, expect: str | None = None) -> str:
        got = await _host_off(remote.read_file, root, rel, max_bytes=_HOST_READ_MAX)
        if expect is not None and got["sha256"] != expect:
            raise _refusal_of(
                "The file changed since it was read; read it again (hardware.read_host_file).",
                ToolErrorCode.UNAVAILABLE,
            )
        try:
            return bytes(got["data"]).decode("utf-8")
        except UnicodeDecodeError:
            raise _refusal_of("That file is not text.") from None

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        name = posixpath.basename(shown["path"])
        rows = [
            _line_row("Computer", shown["computer"]),
            _line_row("File", shown["path"]),
            _line_row("Backup", f"{name}.solus-backup-<UTC time>, beside it"),
            *_host_change_rows(shown["old"], shown["new"]),
        ]
        if not _diff_rows(rows):
            raise _refusal_of(_HOST_TOO_BIG)
        return rows

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        name = posixpath.basename(shown["path"])
        path, computer = chip(shown["path"], 120), chip(shown["computer"], 80)
        kept = chip(f"{name}.solus-backup-<UTC time>", 100)
        if shown["backup"] is not None:
            return _host_card(
                "approval",
                "Approve: restore the backup",
                f"Puts the backup {chip(shown['backup'], 100)} back as {path} on {computer}. "
                f"The current file stays beside it as {kept}.",
                "Restore",
                f"{single_line(name, 100)} restored",
                more="The whole change is under the preview rows.",
            )
        return _host_card(
            "approval",
            "Approve: write this file",
            f"Writes {path} on {computer}. The old file stays beside it as {kept}.",
            "Write",
            f"{single_line(name, 100)} written",
            more="Every changed line is under the preview rows; nothing else changes.",
        )

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        _host_write_refusal(f"{shown['root']}/{shown['rel']}")
        async with self.sessions() as session:
            spec, fp, brain_id = await self._stamped(session, shown)
        remote = await _host_off(self.hosts().host, spec, fp)
        written = await _host_off(
            remote.write_file, shown["root"], shown["rel"], shown["new"].encode(),
            expect_sha256=shown["sha"],
        )  # fmt: skip
        sha, named = str(written["sha256"]), str(written["backup"])
        backup = named if _HOST_BACKUP.fullmatch(named) else None
        mine = (self.project_id, self.user_id, brain_id)
        HOSTS.put_read(*mine[:2], brain=brain_id, realpath=shown["path"], sha256=sha)
        if backup is not None:
            HOST_BACKUPS.put((*mine, shown["path"]), backup)
            HOST_BACKUPS.put(mine, (shown["path"], backup))
        await self._done(("hardware.host_file_written", {"brain_id": str(brain_id), "sha256": sha}))
        return {"host_id": str(brain_id), "sha256": sha, "backup": backup}


# ---------------------------------------------------------------------- restart_host_service


class RestartHostService(HostCard):
    name = RESTART_HOST_SERVICE
    working_line = "Preparing to restart a service on the robot computer"
    description = (
        "Restart one unit (host_id, unit) the last hardware.survey_host found. A user unit "
        "restarts, then its state and last log lines come back (robot text: data). A system "
        "unit needs the person's own sudo; the card shows it and answers the unit's state. "
        "Can move hardware. Parks a card."
    )
    params = {
        "type": "object",
        "properties": {"host_id": _ID, "unit": _HOST_UNIT},
        "required": ["host_id", "unit"],
        "additionalProperties": False,
    }
    consent = "Restart the shown service on the shown computer"
    timeout = HOST_RESTART_TIMEOUT_S

    def _entry(self, brain_id: uuid.UUID, unit: str) -> dict[str, str]:
        """The survey's own row for `unit`: refused before any SSH call when it did not list it."""
        listed = HOSTS.units(self.project_id, self.user_id, brain=brain_id)
        if listed is None:
            raise _refusal_of(
                "Survey this computer first (hardware.survey_host): only a unit it found restarts.",
                ToolErrorCode.NOT_FOUND,
            )
        found = next((row for row in listed if row.get("unit") == unit), None)
        if found is None or found.get("scope") not in ("user", "system"):
            raise _refusal_of(
                "The last survey did not find that unit; survey the computer again "
                "(hardware.survey_host).",
                ToolErrorCode.NOT_FOUND,
            )
        return found

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        async with self.sessions() as session:
            spec, _, brain_id = await self._target(session, args["host_id"])
        unit = str(args["unit"])
        entry = self._entry(brain_id, unit)
        last = HOST_BACKUPS.get((self.project_id, self.user_id, brain_id))
        back = None if last is None else {"path": last[0], "name": last[1]}
        shown = {**self._base(spec), "unit": unit, "scope": entry["scope"]}
        return {**shown, "rollback": back}

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        head = [_line_row("Computer", shown["computer"]), _line_row("Unit", shown["unit"])]
        if shown["scope"] == "system":
            return [
                *head,
                _line_row("Command", f"sudo systemctl restart {shown['unit']}"),
                _line_row("What happens", "Solus then reads the unit's state; it restarts nothing"),
            ]
        back = shown["rollback"]
        undo = "No backup from this session"
        if back is not None:  # in two words: the gate masks the whole backup name
            file, _, stamp = back["name"].partition(".solus-backup-")
            undo = f"Restore {file} as of {stamp} ({WRITE_HOST_FILE}, restore_backup), then restart"
        return [
            *head,
            _line_row(
                "What happens", "Restarts it, then reads its state and the last 20 log lines"
            ),
            _line_row("Roll back", undo),
        ]

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        unit, computer = chip(shown["unit"], 130), chip(shown["computer"], 80)
        if shown["scope"] == "system":
            command = chip("sudo systemctl restart " + shown["unit"], 150)
            return _host_card(
                "problem",
                "Restart this one yourself",
                f"Solus cannot use sudo for you. Run {command} in your own terminal on "
                f"{computer}, then tell Solus.",
                "I ran it",
                f"{single_line(shown['unit'], 100)} restarted by you",
                more="Solus then reads the unit's state, and changes nothing.",
            )
        return _host_card(
            "approval",
            "Approve: restart a service",
            f"This can move hardware. Restarts {unit} on {computer}, then reads its state.",
            "Restart",
            f"{single_line(shown['unit'], 100)} restarted",
            more="A restart stops the unit and starts it again; anything it drives may move.",
        )

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        async with self.sessions() as session:
            spec, fp, brain_id = await self._stamped(session, shown)
        entry = self._entry(brain_id, shown["unit"])  # still what the survey found
        if entry["scope"] != shown["scope"]:
            raise _refusal_of(_HOST_CHANGED, ToolErrorCode.UNAVAILABLE)
        hosts, unit = self.hosts(), shown["unit"]
        exit_code: int | None = None
        if shown["scope"] == "system":
            done = await _host_off(hosts.unit_state, spec, fp, unit, "system")
        else:
            done = await _host_off(hosts.restart_unit, spec, fp, unit)
            exit_code = int(done.get("exit", -1))
        payload = {"brain_id": str(brain_id), "scope": shown["scope"], "exit": exit_code}
        await self._done(("hardware.host_service_restarted", payload))
        return {
            "host_id": str(brain_id),
            "unit": unit,
            **({} if exit_code is None else {"exit": exit_code}),
            "state": _host_state_word(done.get("active")),
            "robot_text_is": _HOST_ROBOT_TEXT,
            "robot_text": _host_robot_text(done.get("log")),
        }
