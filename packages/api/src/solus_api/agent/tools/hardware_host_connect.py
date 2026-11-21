"""SOLUSDEV-326 P6: split from hardware_host_cards.py, a pure move (phase review)."""

from __future__ import annotations

import asyncio
import ipaddress
import uuid
from collections.abc import Mapping
from typing import Any, Final

from pydantic import ValidationError
from solus_contracts.ssh_known_hosts import KEY_TYPES, fingerprint, valid_key
from sqlalchemy.ext.asyncio import AsyncSession

from solus_api.agent.cards import chip, single_line
from solus_api.agent.confirmations import (
    _canonical,
    validate_tool_arguments,
)
from solus_api.agent.tools.hardware_card_words import _line_row, _refusal_of, _uuid
from solus_api.agent.tools.hardware_cards import (
    _ID,
    _robot_shown,
    _stored_target,
    _target_schema,
)
from solus_api.agent.tools.hardware_host_cards import (
    _HOST_CONTACT_NAME,
    _HOST_FOUND_BY,
    CONNECT_HOST,
    HOST_CONTACTS,
    HOST_PROBES,
    KNOWN_HOSTS_FILE,
    SCANS,
    HostCard,
    _host_card,
    _host_computer,
    _host_key_line,
    _host_off,
    _host_outcome,
    _host_public_key,
    _host_refusals,
    _host_robot,
    logger,
)
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.agent.tools.tool import ToolException
from solus_api.agent.tools.untrusted import redact_text
from solus_api.contracts.action_gate import Card, CardField
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import bind_scope
from solus_api.hardware.ssh_host_facts import (
    USER_PATTERN,
    HostKeyFacts,
    SshFacts,
    host_label,
)
from solus_api.hardware.ssh_host_survey import _robot
from solus_api.hardware.ssh_hosts import (
    HOSTS,
    _brain,
    _mine,
    _prior_brain,
    _stored_facts,
    connect_brain,
    holding_robots,
    host_alias,
    relocate_brain,
    require_owner,
)
from solus_api.models import GraphEntity, User
from solus_api.services.physical_robots import GraphChangeCounts

#: A tool timeout above what `run` calls: a keyscan (30 s, `SshRunner.keyscan`) when the card-free
#: path re-plans, then a probe (60 s, `SshRunner.run`'s default); a test holds it to those.
CONNECT_TIMEOUT_S = 100.0
_NOT_PROVED = "The computer did not prove itself at that address; the saved address was kept."


_CGNAT = ipaddress.ip_network("100.64.0.0/10")  # tailscale: not "private" to ipaddress
#: What one preview row and the card's text hold whole (`_line_row`).
_COMMAND_MAX = 400


#: Sources whose computer is contacted only after a person approves the contact: a name SOL gave,
#: an mDNS name with no local address, a search result asked for at another port.
_CONTACT_SOURCES: Final = frozenset({"named", "mdns_far", "port"})


def _is_local_address(value: object) -> bool:
    """True for an address on the person's own network: private or tailscale, and never this
    machine, link-local (cloud metadata), unspecified, multicast or reserved."""
    try:
        ip = ipaddress.ip_address(value) if isinstance(value, str) else None
    except ValueError:
        return False
    if ip is None or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return False
    if ip.is_multicast or ip.is_reserved:
        return False
    return ip.is_private or (ip.version == 4 and ip in _CGNAT)


def _found(row: Mapping[str, Any], args: Mapping[str, Any]) -> tuple[Any, Any, Any, Any, str]:
    """(address, user, port, label, source) a search result is scanned at. What is not scanned
    where the search found it is a contact (`_CONTACT_SOURCES`): the person approves it first."""
    address, port, source = row.get("host"), row.get("port"), str(row.get("source"))
    if source == "mdns":  # an advertisement: scanned only at the address it resolved to
        if _is_local_address(row.get("address")):
            address = row["address"]
        else:
            source = "mdns_far"
    if args.get("port") and port and args["port"] != port:
        # a name SOL supplied stays `named` (its card says the name came from SOL); only a row
        # the search found becomes `port`
        source, port = (source if source in ("mdns_far", "named") else "port"), args["port"]
    return address, row.get("user"), port, row.get("label"), source


def _pinned_copy_id(shown: Mapping[str, Any]) -> str:
    """The person's own `ssh-copy-id` line, which carries Solus's pin: their terminal reaches a
    password prompt only at a server that proves the pinned key. Validated tokens and constants.
    The alias is quoted for the shell: the card's masking takes `HostKeyAlias=<id>` for a secret."""
    pin = f'-o UserKnownHostsFile={KNOWN_HOSTS_FILE} -o HostKeyAlias="{shown["brain_id"]}"'
    key = (
        "-o StrictHostKeyChecking=yes -o CheckHostIP=no -o UpdateHostKeys=no "
        f"-i ~/.ssh/{shown.get('pubkey') or 'id_ed25519.pub'}"
    )
    return f"ssh-copy-id {pin} {key} -p {shown['port']} {shown['user']}@{shown['address']}"


def _found_by(shown: Mapping[str, Any]) -> str:
    """The Found-by words, Solus-authored; an asked-for port is an integer the schema bounds."""
    if shown["found_by"] == "port":
        return (
            f"the search found this computer; SOL asked for port {shown['port']}, "
            "which the search did not find"
        )
    return _HOST_FOUND_BY.get(shown["found_by"], "a search by Solus")


def _contact_origin(shown: Mapping[str, Any]) -> str:
    """Where a contact card says the name came from, true for each contact source."""
    return {
        "port": "The search found this computer, at another port.",
        "mdns_far": "The network advertised this name.",
    }.get(shown["found_by"], "The name came from SOL.")


def _contact_more(shown: Mapping[str, Any]) -> str:
    if shown["found_by"] == "port":
        return "The search did not find that port: contact it only if you want to."
    if shown["found_by"] == "mdns_far":
        return "Its address is not a local one: contact it only if you recognise it."
    return (
        "It is not on your network or in your ssh config: contacting it is a "
        "request you make only if you recognise it."
    )


# ------------------------------------------------------------------------------ connect_host


class ConnectHost(HostCard):
    name = CONNECT_HOST
    working_line = "Preparing to connect to the robot computer"
    description = (
        "Connect a robot computer: candidate_id from hardware.find_hosts, or host_id of one "
        "already connected; user, and port only when the search had none (another port parks a "
        "contact card; refused with host_id). target is the robot it joins: new + name, or "
        "existing + robot_id. A computer Solus has not pinned parks a card showing its host key to "
        "trust; a key that changed, or a refused login, says what to do. A computer already "
        "connected connects without a card and answers {host_id, connected, robot_id?, "
        "moved_from?, problem?}."
    )
    params = {
        "type": "object",
        "properties": {
            "candidate_id": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,64}$"},
            "host_id": _ID,
            "user": {"type": "string", "pattern": USER_PATTERN, "maxLength": 32},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535},
            "target": _target_schema("new", "existing"),
        },
        "additionalProperties": False,
    }
    consent = (
        "Contact the shown computer to read its host key, or trust and pin the shown key and "
        "connect to it as the shown user, as the card shows"
    )
    timeout = CONNECT_TIMEOUT_S

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # A computer Solus already holds needs no card: the hook decides per call.
        self._descriptor = self._descriptor.model_copy(update={"requires_confirmation": False})
        self._held: tuple[str, Any] | None = None

    async def needs_confirmation(self, args: dict[str, Any]) -> bool:
        """Card unless this key is already the member's own pinned brain. What the hook found
        (or refused) is kept for the call that follows, so one call scans once. A call the schema
        refuses is carded (it parks and is refused there) before the network is looked at."""
        if validate_tool_arguments(self.descriptor, args) is not None:
            return True
        try:
            shown = await self.plan(args)
        except Exception as exc:  # noqa: BLE001 — held, and raised again by the call itself
            self._held = (_canonical(args), exc)
            return True
        self._held = (_canonical(args), shown)
        return bool(shown["case"] != "same")

    async def _planned(self, args: Mapping[str, Any]) -> dict[str, Any]:
        held, self._held = self._held, None
        if held is not None and held[0] == _canonical(dict(args)):
            if isinstance(held[1], BaseException):
                raise held[1]
            kept: dict[str, Any] = held[1]
            return kept
        return await self.plan(args)

    async def stored_args(self, args: dict[str, Any]) -> dict[str, Any]:
        with _host_refusals():
            shown = await self._planned(args)
            if shown["case"] == "same":  # the gate fell back to a card (its hook timed out)
                raise ToolException(
                    "That computer is already connected: call hardware.connect_host again, "
                    "which needs no card. Nothing was parked.",
                    code=ToolErrorCode.UNAVAILABLE,
                    retryable=True,
                )
            return {**args, "shown": shown}

    async def invoke(self, args: dict[str, Any]) -> dict[str, Any]:
        with _host_refusals():
            if "shown" in args:
                return await self.run(args["shown"])
            shown = await self._planned(args)  # no card: only for a computer already held
            if shown["case"] != "same":
                raise _refusal_of(
                    "This needs the person's approval: call hardware.connect_host again.",
                    ToolErrorCode.UNAUTHORIZED,
                )
            return await self.run(shown)

    # -- what Solus looks at while parking

    async def plan(self, args: Mapping[str, Any]) -> dict[str, Any]:
        candidate, host_id = args.get("candidate_id"), args.get("host_id")
        if (candidate is None) == (host_id is None):
            raise _refusal_of(
                "Name a candidate_id from hardware.find_hosts, or the host_id of a computer "
                "you connected."
            )
        with _host_refusals():
            brain_id = None if host_id is None else _uuid(host_id)  # INVALID_ARGS, before any I/O
            async with self.sessions() as session:
                await require_owner(session, self.project_id, self.user_id, self.local)
                ssh, source = await self._origin(session, candidate, brain_id, args)
                contact = self._contact(candidate, ssh)
                if source in _CONTACT_SOURCES and contact is None:
                    return self._contact_shown(str(candidate), ssh, source)  # no network work
                shown = await self._scanned(ssh, source, contact)
                if shown["case"] == "unreadable":
                    return shown
                return await self._case(session, args, ssh, shown)

    async def _origin(
        self,
        session: AsyncSession,
        candidate: object,
        brain_id: uuid.UUID | None,
        args: Mapping[str, Any],
    ) -> tuple[SshFacts, str]:
        """Where to connect and as whom: a search result, or the brain the member connected."""
        if candidate is not None:
            row = HOSTS.candidate(self.project_id, self.user_id, str(candidate))
            if row is None:
                raise _refusal_of(
                    "That search result is gone; search again (hardware.find_hosts).",
                    ToolErrorCode.NOT_FOUND,
                )
            address, user, port, label, source = _found(row, args)
        else:
            assert brain_id is not None  # `plan` checked: exactly one of the two was named
            brain = await _brain(  # no robot holds it any more: only the Trust card can again
                session, self.project_id, self.user_id, brain_id, held=False
            )
            try:
                known, _ = _stored_facts(self.project_id, brain)
            except APIError:  # released: its facts are gone, as for an unknown id
                raise _refusal_of("Robot computer not found", ToolErrorCode.NOT_FOUND) from None
            _mine(known, self.user_id)
            address, user, port, label, source = (
                known.address, known.user, known.port, known.host, "known",
            )  # fmt: skip
            if args.get("port") not in (None, port):
                raise _refusal_of("A computer you connected keeps its port: connect it as found.")
        if not (user := args.get("user") or user):
            raise _refusal_of("Say which user to sign in as (user).")
        if user == "root":
            raise _refusal_of(
                "Solus does not act as root on a robot computer: connect as an ordinary user.",
                ToolErrorCode.UNAUTHORIZED,
            )
        try:  # a robot-chosen label that is no host name (or none) is dropped for the address
            name = host_label(label if isinstance(label, str) else str(address))
        except ValueError:
            name = str(address)
        try:
            ssh = SshFacts(
                host=name, address=str(address), user=user, port=port or args.get("port") or 22
            )
        except ValidationError:
            raise _refusal_of(
                "That is not a usable computer name, address, user or port."
            ) from None
        return ssh, str(source)

    def _contact(self, candidate: object, ssh: SshFacts) -> dict[str, Any] | None:
        """The key this member's approved contact with this very name and port scanned."""
        if candidate is None:
            return None
        got: dict[str, Any] | None = HOST_CONTACTS.get(
            (self.project_id, self.user_id, str(candidate))
        )
        same = got is not None and (got["address"], got["port"]) == (ssh.address, ssh.port)
        return got if same else None

    def _contact_shown(self, candidate: str, ssh: SshFacts, source: str) -> dict[str, Any]:
        base = ssh.model_dump(mode="json", exclude={"by"})
        if not self._shown_whole(ssh):
            raise _refusal_of(
                "A card cannot show that name whole, so Solus does not contact it. If it is "
                "yours, add it to your ~/.ssh/config and search again. Nothing was parked."
            )
        return {**base, "found_by": source, "candidate_id": candidate, "case": "contact"}

    @staticmethod
    def _shown_whole(ssh: SshFacts) -> bool:
        """The card's cleaning keeps the name and the Computer row exactly: what a person
        approves is then the very name contacted (the title holds 40 characters of it)."""
        computer = _host_computer(ssh.user, ssh.address, ssh.port)
        return len(ssh.address) <= _HOST_CONTACT_NAME and all(
            redact_text(text) == text for text in (f"`{ssh.address}`", computer)
        )

    async def _offered(self, ssh: SshFacts) -> tuple[str, str]:
        """The host key `ssh`'s address offers now: one rate-limited keyscan, off the loop."""
        if not SCANS.take(self.user_id):
            logger.warning(
                "host_scan.rate_limited user=%s project=%s", self.user_id, self.project_id
            )
            await self._done(("hardware.host_scan_rate_limited", {"limit": "host_key_scan"}))
            raise ToolException(
                "Too many host-key scans just now. Wait a minute and ask again.",
                code=ToolErrorCode.UNAVAILABLE,
                retryable=True,
            )
        found = await _host_off(self.hosts().scan_key, ssh.address, ssh.port)
        key_type, key = str(found.get("key_type")), str(found.get("key"))
        if key_type not in KEY_TYPES or not valid_key(key_type, key):
            raise ToolException(
                "The computer offered no usable host key.", code=ToolErrorCode.UNAVAILABLE
            )
        return key_type, key

    async def _scanned(
        self, ssh: SshFacts, source: str, contact: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """The key the computer offers now (or the one its approved contact recorded) and what
        is pinned for it (the facade, off-loop)."""
        hosts = self.hosts()
        key_type, key = (
            (contact["key_type"], contact["key"]) if contact else await self._offered(ssh)
        )
        brain_id = host_alias(self.project_id, key)
        shown: dict[str, Any] = {
            **ssh.model_dump(mode="json", exclude={"by"}),
            "found_by": source,
            "key_type": key_type,
            "key": key,
            "fingerprint": fingerprint(key),
            "brain_id": str(brain_id),
            "robot": None,
            "prior": None,
            "pubkey": None,
            "case": "pin",
        }
        try:
            pin = await _host_off(hosts.pinned, str(brain_id))
        except Exception as exc:  # noqa: BLE001 — only the facade's own outcome is a case
            if _host_outcome(exc) != "host_keys_unreadable":
                raise
            return {**shown, "case": "unreadable"}
        if pin is not None and pin.get("fingerprint") != shown["fingerprint"]:
            raise _refusal_of(
                "The saved pin for this computer disagrees with the key it offers, so Solus "
                "stopped. Nothing changed.",
                ToolErrorCode.TOOL_ERROR,
            )
        return {**shown, "pinned": pin is not None}

    async def _case(
        self, session: AsyncSession, args: Mapping[str, Any], ssh: SshFacts, shown: dict[str, Any]
    ) -> dict[str, Any]:
        """Which card this key earns, from the pin file, the brain record and the last probe."""
        brain_id = uuid.UUID(shown["brain_id"])
        mine = await self._mine(session, brain_id)
        if shown.pop("pinned") and mine is not None:
            held = await holding_robots(session, self.project_id, self.user_id, brain_id)
            if not held:  # the robot was deleted since `_mine` looked
                raise _refusal_of("Robot computer not found", ToolErrorCode.NOT_FOUND)
            holder = held[0].id
            here = (ssh.address, ssh.port) == (mine.address, mine.port)
            self._one_robot(args, held[0], brain_id, here=here)
            last = HOST_PROBES.get((self.project_id, self.user_id, brain_id))
            facts: dict[str, Any] = {  # the brain's own
                "user": mine.user, "port": mine.port, "robot_id": str(holder),
            }  # fmt: skip
            if last != "auth_refused":
                return {**shown, **facts, "case": "same"}
            # A scan proves no one holds the private key: the command names the address a probe
            # verified (the record's), never the search result's.
            facts.update(address=mine.address, host=mine.host)
            facts["pubkey"] = await asyncio.to_thread(_host_public_key)
            refused = {**shown, **facts, "case": "refused"}
            if len(_pinned_copy_id(refused)) <= _COMMAND_MAX:
                return refused
            # a command the card cannot show whole is never shown cut: connect again, say why
            return {**shown, **facts, "case": "same"}
        if not args.get("target"):
            raise _refusal_of(
                "Say which robot it joins: target new + name, or existing + robot_id."
            )
        chosen = _stored_target(args["target"])
        with bind_scope(self.scope()):
            robot = await _robot_shown(session, self.project_id, chosen)
        prior = await self._prior(session, brain_id, ssh.address)
        case = "repin" if prior is not None else "pin"
        return {**shown, "target": chosen, "robot": robot, "prior": prior, "case": case}

    @staticmethod
    def _one_robot(
        args: Mapping[str, Any], holder: GraphEntity, brain_id: uuid.UUID, *, here: bool
    ) -> None:
        """A host key already connected is that robot's computer: no other robot may claim it
        (two computers imaged from one disk share host keys and are not told apart by them).
        The call that made the robot, sent again at the address it was made with, is that robot
        (recorded live: a refused login is retried this way)."""
        if not args.get("target"):
            return
        chosen = _stored_target(args["target"])
        if chosen == {"kind": "existing", "robot_id": str(holder.id)}:
            return
        if here and chosen == {"kind": "new", "name": holder.name}:
            return
        raise _refusal_of(
            f"That computer offers the host key of one you already connected (host_id "
            f"{brain_id}). A different computer made from the same image needs its own host "
            "keys before it can be connected. Nothing was changed. For that same computer, call "
            "again with its host_id and no target."
        )

    async def _mine(self, session: AsyncSession, brain_id: uuid.UUID) -> SshFacts | None:
        try:
            brain = await _brain(session, self.project_id, self.user_id, brain_id)
            known, _ = _stored_facts(self.project_id, brain)
        except APIError:
            return None
        return known if known.by == self.user_id else None

    async def _prior(
        self, session: AsyncSession, brain_id: uuid.UUID, address: str
    ) -> dict[str, Any] | None:
        """The brain last connected at `address` under another key: its robot and fingerprint."""
        prior_id = await _prior_brain(session, self.project_id, self.user_id, brain_id, address)
        if prior_id is None:
            return None
        brain = await _brain(session, self.project_id, self.user_id, prior_id, held=False)
        try:
            key = HostKeyFacts.model_validate(brain.attrs.get("host_key"))
        except ValidationError:
            return None
        name: str | None = None
        user = await session.get(User, self.user_id)
        if user is not None:
            try:
                name = (await _robot(session, self.project_id, user, brain)).name
            except APIError:
                name = None
        label = name or str(brain.attrs.get("ssh", {}).get("host", "that robot"))
        return {
            "brain_id": str(brain.id),
            "robot": single_line(label, 80),
            "fingerprint": key.fingerprint,
            "key_type": key.key_type,
        }

    # -- what the person sees, from the stored arguments alone

    def rows(self, stored: Mapping[str, Any]) -> list[dict[str, Any]]:
        shown = stored["shown"]
        computer = _host_computer(shown["user"], shown["address"], shown["port"])
        case = shown["case"]
        if case == "contact":
            return [
                _line_row("Computer", computer),
                _line_row("Found by", _found_by(shown)),
                _line_row("Then", "Solus connects to it once to read its host key; nothing else"),
            ]
        if case == "unreadable":
            return [
                _line_row("Computer", computer),
                _line_row("Problem", "Solus cannot read its saved robot host keys"),
                _line_row("File", KNOWN_HOSTS_FILE),
                _line_row("Then", "Solus looks again; it never rewrites that file"),
            ]
        if case == "refused":
            return [
                _line_row("Computer", computer),
                _line_row("Problem", "The robot computer refused your key"),
                _line_row("Command", _pinned_copy_id(shown)),
                _line_row("Then", "Solus tries to connect again with your ssh-agent"),
            ]
        key = _host_key_line(shown["key_type"], shown["fingerprint"])
        robot, prior = _host_robot(shown), shown.get("prior")
        key_rows = [_line_row("Key", key)]
        if prior is not None:
            had = _host_key_line(prior["key_type"], prior["fingerprint"])
            key_rows = [_line_row("Key now", key), _line_row("Key it had", had)]
        whose = "new, only you" if shown["target"]["kind"] == "new" else "existing"
        return [
            _line_row("Computer", computer),
            _line_row("Found by", _found_by(shown)),
            *key_rows,
            _line_row("Robot", f"{robot} ({whose})"),
            _line_row(
                "Afterwards",
                "Solus then reads this computer without asking again: OS, ROS, services, "
                f"devices and code, recorded on {robot}; nothing on it changes",
            ),
        ]

    def card(self, stored: dict[str, Any]) -> Card:
        shown = stored["shown"]
        computer = chip(_host_computer(shown["user"], shown["address"], shown["port"]), 80)
        case = shown["case"]
        if case == "contact":
            return _host_card(
                "approval",
                f"Approve: contact {chip(shown['address'], 60)} to read its host key",
                f"{_contact_origin(shown)} Solus looks up {chip(shown['address'], 60)} "
                f"and connects to port {shown['port']} once, to read its key. "
                "You then decide whether to trust it.",
                "Contact it",
                f"Read the host key of {single_line(shown['address'], 100)}",
                more=_contact_more(shown),
            )
        if case == "unreadable":
            return _host_card(
                "problem",
                "Saved host keys are unreadable",
                f"Solus cannot read {chip(KNOWN_HOSTS_FILE, 40)}, so it trusts no computer. "
                "Fix or move that file yourself; Solus never rewrites it.",
                "Try again",
                "Looked at the saved host keys again",
                more="Solus never repairs, truncates or deletes that file: a line it cannot "
                "read stops every robot computer until you fix it.",
            )
        if case == "refused":
            make = "" if shown.get("pubkey") else "Make a key with `ssh-keygen -t ed25519`. "
            return _host_card(
                "problem",
                "Your key was refused",
                f"{make}Run {chip(_pinned_copy_id(shown), _COMMAND_MAX)} in your own terminal. "
                "If your key "
                "has a passphrase, load it with `ssh-add` first; Solus uses your ssh-agent.",
                "Try again",
                f"Tried {computer} again",
                more="Solus never asks for, sees or stores a password or a private key.",
            )
        fp, prior = chip(shown["fingerprint"], 60), shown.get("prior")
        if prior is None:
            body = f"Trust and pin the key {fp} of {computer}. Solus then reads it freely."
        else:
            body = (
                f"Not the key {chip(prior['robot'], 40)}'s computer had at this address. "
                f"Now {fp}; before {chip(prior['fingerprint'], 60)}. It pins as a new "
                "computer; the old one stays, offline."
            )
        return _host_card(
            "approval",
            "Approve: trust and pin",
            body,
            "Trust and pin",
            f"Pinned {computer}",
            more="A pinned key is how Solus knows it reached the same computer. Compare the "
            "fingerprint with `ssh-keygen -lf` on the robot if you can.",
            field=CardField(label="User name", value=shown["user"]),
        )

    # -- what happens when it is approved

    async def run(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        async with self.sessions() as session:  # first: nothing is pinned for a stranger
            await require_owner(session, self.project_id, self.user_id, self.local)
        if shown["case"] == "contact":
            return await self._contacted(shown)
        brain_id = uuid.UUID(shown["brain_id"])
        if shown["case"] == "unreadable":
            return await self._again(brain_id)
        hosts = self.hosts()
        if shown["case"] in ("pin", "repin"):
            # add-only, exactly the stamped key, never a re-scan: ssh itself checks the key.
            # ponytail: a failure after the pin leaves it; it is idempotent, so benign.
            args = (shown["brain_id"], shown["key_type"], shown["key"])
            await _host_off(hosts.pin, *args, replaces=None)
            await self._connect(shown)
        async with self.sessions() as session:
            spec, fp, _ = await self._target(session, brain_id)
            known = await self._mine(session, brain_id)
        key = (self.project_id, self.user_id, brain_id)
        moved = known is not None and known.address != shown["address"]
        try:  # at the address the card shows: a same-key computer is moved only once it proves it
            await _host_off(hosts.probe, {**spec, "host": shown["address"]}, fp)
        except Exception as exc:  # noqa: BLE001 — only the facade's own outcome is an answer
            outcome = _host_outcome(exc)
            if outcome is None:
                raise
            logger.info(
                "host_probe.failed project=%s brain=%s outcome=%s moved=%s",
                self.project_id, brain_id, outcome, moved,
            )  # fmt: skip
            # What a failed run printed proves nothing about the server (it may speak before the
            # key exchange): it never moves the computer, and from another address it is not kept.
            answer = {"host_id": str(brain_id), "connected": False, "problem": outcome}
            if moved:
                return {**answer, "moved": False, "note": _NOT_PROVED}
            HOST_PROBES.put(key, outcome)
            return answer
        await self._relocate(shown, brain_id, known)
        HOST_PROBES.drop(key)
        answer = {"host_id": str(brain_id), "connected": True}
        if shown["case"] != "same":
            return answer
        answer["robot_id"] = shown["robot_id"]
        if moved and known is not None:
            answer["moved_from"] = known.address
        return answer

    async def _contacted(self, shown: Mapping[str, Any]) -> dict[str, Any]:
        """The approved contact: one keyscan of exactly the shown name, its key kept for this
        member's next `connect_host` of the candidate, which parks the trust-and-pin card."""
        ssh = SshFacts(
            host=shown["host"], address=shown["address"], user=shown["user"], port=shown["port"]
        )
        key_type, key = await self._offered(ssh)
        got = {"address": ssh.address, "port": ssh.port, "key_type": key_type, "key": key}
        HOST_CONTACTS.put((self.project_id, self.user_id, shown["candidate_id"]), got)
        logger.info("host.contacted user=%s project=%s", self.user_id, self.project_id)
        await self._done(
            ("hardware.host_contacted", {"port": ssh.port, "source": shown["found_by"]})
        )
        return {"contacted": True, "next": "Call hardware.connect_host again for the trust card."}

    async def _again(self, brain_id: uuid.UUID) -> dict[str, Any]:
        try:
            await _host_off(self.hosts().pinned, str(brain_id))
        except Exception as exc:  # noqa: BLE001
            if _host_outcome(exc) != "host_keys_unreadable":
                raise
            return {"host_id": str(brain_id), "connected": False, "problem": "host_keys_unreadable"}
        return {"host_id": str(brain_id), "connected": False, "problem": "retry"}

    async def _connect(self, shown: Mapping[str, Any]) -> None:
        chosen = shown["target"]
        which = (
            {"robot_id": chosen.get("robot_id")}
            if chosen["kind"] == "existing"
            else {"name": chosen.get("name")}
        )
        ssh = SshFacts(
            host=shown["host"], address=shown["address"], user=shown["user"], port=shown["port"]
        )
        async with self.sessions() as session:
            await connect_brain(
                session,
                self.project_id,
                self.user_id,
                local=self.local,
                target_spec=which,
                key_type=shown["key_type"],
                key=shown["key"],
                ssh=ssh,
            )
            await session.commit()
        await self._publish(GraphChangeCounts(entities_created=1))

    async def _relocate(
        self, shown: Mapping[str, Any], brain_id: uuid.UUID, known: SshFacts | None
    ) -> None:
        """Record the new address or label of the member's own brain; nothing is written when
        neither changed."""
        if known is None or (known.address, known.host) == (shown["address"], shown["host"]):
            return
        async with self.sessions() as session:
            await relocate_brain(
                session, self.project_id, self.user_id, self.local, brain_id,
                shown["address"], shown["host"],
            )  # fmt: skip
            await session.commit()
        logger.info("host.relocated project=%s brain=%s", self.project_id, brain_id)
