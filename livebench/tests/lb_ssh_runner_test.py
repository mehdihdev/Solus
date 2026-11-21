"""The pinned SSH runner against the fake OpenSSH rig; real ssh only for `ssh -G` (no connect)."""

import io
import json
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from livebench.deploy.host_keys import HostError, pin_host
from livebench.deploy.ssh import (
    HostTarget,
    SshRunner,
    _drain,
    classify,
    common_options,
    host_key_algorithms,
    pinned_argv,
    pinned_binary,
)
from solus_contracts.ssh_known_hosts import HostKeyPin, fingerprint

FIXTURES = Path(__file__).parent / "fixtures" / "openssh"
TRANSCRIPTS = json.loads((FIXTURES / "transcripts.json").read_text())["outcomes"]
ED = "AAAAC3NzaC1lZDI1NTE5AAAAIB+Ry4Od7kOQPFhw1Fg9A6KJ6LGyfSMQCunE3zfb8PpN"
EC = (
    "AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAIbmlzdHAyNTYAAABBBHx6gfcy6WFK0rLp9OUQCJGTPaOcw+NCEfZZ"
    "dVnqUrx7U12BkpMx8jMMqxwS6rT3yEMQy2/zWBX5CBLmVTy1/M8="
)
BRAIN = "0b6f1c2e-3d4a-4b5c-8d9e-0f1a2b3c4d5e"
PIN = HostKeyPin(BRAIN, "ssh-ed25519", ED)
SH = ["/bin/sh", "-s"]


class Rig:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.state = home / ".fake-openssh"
        self.state.mkdir()
        self.runner = SshRunner(home=home, bin_dir=FIXTURES)
        self.target = HostTarget(BRAIN, "robot.example.org", "alice", 2222)

    def script(self, **tools: list[dict[str, Any]]) -> None:
        (self.state / "session.json").write_text(json.dumps(tools))

    def calls(self) -> list[dict[str, Any]]:
        path = self.state / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    r = Rig(tmp_path)
    pin_host(tmp_path, PIN)
    return r


def run(rig: Rig, **kw: Any) -> tuple[int, bytes]:
    kw.setdefault("expected_fingerprint", fingerprint(ED))
    return rig.runner.run(rig.target, kw.pop("words", SH), **kw)


def test_golden_argv_and_one_line_known_hosts_copy(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH, "stdout": "ok\n"}])
    assert run(rig, stdin=b"echo hi\n") == (0, b"ok\n")
    (call,) = rig.calls()
    copy = next(a.split("=", 1)[1] for a in call["argv"] if a.startswith("UserKnownHostsFile="))
    assert call["known_hosts"] == f"{BRAIN} ssh-ed25519 {ED}\n"
    assert call["argv"] == pinned_argv(rig.target, PIN, Path(copy), SH, binary="ssh")[1:]
    expected = [
        "-F", "/dev/null", "-T", "-e", "none", *common_options(Path(copy)),
        "-o", f"HostKeyAlias={BRAIN}", "-o", "HostKeyAlgorithms=ssh-ed25519",
        "-p", "2222", "-l", "alice", "--", "robot.example.org", "/bin/sh", "-s",
    ]  # fmt: skip
    assert call["argv"] == expected
    assert not Path(copy).exists()  # the temporary copy is gone after the call


def test_common_options_exact() -> None:
    options = common_options(Path("/k"))
    assert options[::2] == ["-o"] * 20
    assert options[1::2] == [
        "BatchMode=yes", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/k",
        "GlobalKnownHostsFile=/dev/null", "UpdateHostKeys=no", "CheckHostIP=no",
        "PreferredAuthentications=publickey", "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no", "ForwardAgent=no", "ForwardX11=no",
        "ClearAllForwardings=yes", "PermitLocalCommand=no", "ProxyCommand=none",
        "ControlMaster=no", "ControlPath=none", "LogLevel=ERROR", "ConnectTimeout=10",
        "ServerAliveInterval=10", "ServerAliveCountMax=3",
    ]  # fmt: skip


def test_host_key_algorithms_follow_the_pinned_type() -> None:
    assert host_key_algorithms("ssh-rsa") == "rsa-sha2-512,rsa-sha2-256"
    assert host_key_algorithms("ecdsa-sha2-nistp256") == "ecdsa-sha2-nistp256"
    assert host_key_algorithms("ssh-ed25519") == "ssh-ed25519"


@pytest.mark.skipif(not Path("/usr/bin/ssh").exists(), reason="no OpenSSH client")
def test_option_list_is_understood_by_real_ssh_without_connecting(tmp_path: Path) -> None:
    known = tmp_path / "k"
    known.write_text(PIN.line() + "\n")
    argv = pinned_argv(HostTarget(BRAIN, "localhost", "u"), PIN, known, SH, binary="/usr/bin/ssh")
    head = argv[: argv.index("--") + 1]
    out = subprocess.run(  # ssh -G prints configuration and connects to nothing
        [head[0], "-G", *head[1:], "localhost"], capture_output=True, text=True, check=True
    ).stdout
    for line in (
        f"hostkeyalias {BRAIN}", "stricthostkeychecking true", "batchmode yes",
        "passwordauthentication no", "forwardagent no", "updatehostkeys false",
        "serveralivecountmax 3", "controlmaster false", "clearallforwardings yes",
    ):  # fmt: skip
        assert line in out.lower().splitlines(), line


def test_env_is_minimal_and_keeps_the_agent_socket(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("DISPLAY", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "XAUTHORITY", "FOO"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent.sock")
    rig.script(ssh=[{"remote": SH}, {"remote": SH}])
    run(rig)
    monkeypatch.delenv("SSH_AUTH_SOCK")
    run(rig)
    first, second = (c["env"] for c in rig.calls())
    assert first["SSH_AUTH_SOCK"] == "/run/agent.sock" and "SSH_AUTH_SOCK" not in second
    for env in (first, second):
        assert (env["HOME"], env["PATH"], env["LC_ALL"]) == (str(rig.home), "/usr/bin:/bin", "C")
        assert not {"DISPLAY", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "XAUTHORITY", "FOO"} & set(env)


def test_fingerprint_mismatch_refuses_before_any_exec(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH}])
    with pytest.raises(HostError) as refused:
        run(rig, expected_fingerprint=fingerprint(EC))
    assert refused.value.code == "host_key_changed" and rig.calls() == []


def test_unpinned_brain_and_unreadable_store_refuse_before_exec(rig: Rig) -> None:
    other = HostTarget("1" + BRAIN[1:], "robot.example.org", "alice")
    with pytest.raises(HostError) as unpinned:
        rig.runner.run(other, SH, expected_fingerprint=fingerprint(ED))
    assert unpinned.value.code == "not_pinned"
    (rig.home / ".solus/ssh/known_hosts").chmod(0o644)
    with pytest.raises(HostError) as unreadable:
        run(rig)
    assert unreadable.value.code == "host_keys_unreadable" and rig.calls() == []


@pytest.mark.parametrize("crlf", [False, True])
@pytest.mark.parametrize("outcome", TRANSCRIPTS, ids=lambda o: o["name"])
def test_every_outcome_class_from_transcripts(
    rig: Rig, outcome: dict[str, Any], crlf: bool
) -> None:
    stderr = outcome["stderr"].replace("\n", "\r\n") if crlf else outcome["stderr"]
    rig.script(ssh=[{"remote": SH, "exit": outcome["exit"], "stderr": stderr}])
    if outcome["code"] is None:
        assert run(rig)[0] == outcome["exit"]
        return
    with pytest.raises(HostError) as failed:
        run(rig)
    assert failed.value.code == outcome["code"]


def test_the_verdict_host_is_lowercased_as_ssh_prints_it() -> None:
    # RECORDED 2026-11-21: ssh prints the host as it was given, lowercased (LOCALHOST -> localhost)
    line = "u@robot.example.org: Permission denied (publickey).\n"
    run = {"user": "u", "host": "Robot.Example.org"}
    assert classify(255, line, **run) == "auth_refused"
    assert classify(255, line, user="u", host="other.example.org") == "ssh_failed"


def test_classify_rules() -> None:
    assert classify(0, "Permission denied (") is None
    assert classify(255, "Host key verification failed.\r\n") == "host_key_changed"
    # what a failed run printed is a hint, never proof: only ssh's own line shape is a verdict
    assert classify(255, "Permission denied (publickey).\n") == "ssh_failed"
    assert classify(255, "x Permission denied (publickey).\n") == "ssh_failed"
    assert classify(255, "u@h: Permission denied (publickey).\n") == "ssh_failed"  # no run named
    assert (
        classify(255, "u@h: Permission denied (publickey).\n", user="u", host="h") == "auth_refused"
    )
    disconnect = "Received disconnect from h port 22:2: "
    assert classify(255, disconnect + "Too many authentication failures\n") == "too_many_keys"
    assert (
        classify(255, disconnect + "x\nu@h: Permission denied (publickey).\n", **RUN)
        == "ssh_failed"
    )
    offer = (
        "Unable to negotiate with h port 22: no matching key exchange method found. Their offer: "
    )
    assert classify(255, offer + "x\npi@h: Permission denied (publickey).\n") == "ssh_failed"
    assert classify(255, offer + "x\nHost key verification failed.\n") == "ssh_failed"
    bad = "kex_exchange_identification: Bad remote protocol version identification: "
    assert classify(255, bad + "'SSH-Host key verification failed.'\n") == "unreachable"
    host_type = "Unable to negotiate with h port 22: no matching host key type found. Their offer: "
    assert classify(255, host_type + "ssh-dss\n") == "host_key_changed"
    assert (
        classify(255, disconnect + "x\r\nREMOTE HOST IDENTIFICATION HAS CHANGED\n") == "ssh_failed"
    )


RUN = {"user": "u", "host": "h"}
VERDICT = "u@h: Permission denied (publickey).\n"


@pytest.mark.parametrize(
    "stderr",
    [
        "pi@h: Permission denied (publickey).\n",  # AUTHORED: another user
        "u@other: Permission denied (publickey).\n",  # AUTHORED: another host
        "xu@h: Permission denied (publickey).\n",  # AUTHORED: a longer user
        " u@h: Permission denied (publickey).\n",  # AUTHORED: not at the start of a line
        "Received disconnect from h port 22:2: x\n" + VERDICT,  # AUTHORED: after a marker
        "Received disconnect from h port 22:2: x\rignored\n" + VERDICT,  # AUTHORED
        "x\rx" + "\n" + VERDICT,  # AUTHORED: lone CR inside a line
        "x\x0b" + "\n" + VERDICT,  # AUTHORED: vertical tab
        "x\x0c" + "\n" + VERDICT,  # AUTHORED: form feed
        "x\u2028" + "\n" + VERDICT,  # AUTHORED: U+2028
        "x\u2029" + "\n" + VERDICT,  # AUTHORED: U+2029
        "x\x85" + "\n" + VERDICT,  # AUTHORED: NEL
        "x\x7f" + "\n" + VERDICT,  # AUTHORED: DEL
        "x\x00" + "\n" + VERDICT,  # AUTHORED: NUL
    ],
)
def test_a_forged_or_foreign_verdict_is_not_auth_refused(stderr: str) -> None:
    assert classify(255, stderr, **RUN) == "ssh_failed"


@pytest.mark.parametrize("splitter", ["\x0b", "\x0c", "\u2028", "\u2029", "\x85", "\x7f"])
def test_nothing_after_a_control_character_line_is_a_host_key_verdict(splitter: str) -> None:
    # AUTHORED: server text with an exotic line break, then ssh-looking words
    stderr = f"Connection closed by h{splitter}\nHost key verification failed.\n"
    assert classify(255, stderr, **RUN) == "unreachable"


def test_a_correct_verdict_and_tab_in_ssh_own_line() -> None:
    assert classify(255, "warn\t.\n" + VERDICT, **RUN) == "auth_refused"  # AUTHORED
    assert classify(255, VERDICT.replace("\n", "\r\n"), **RUN) == "auth_refused"  # AUTHORED


def test_nothing_raw_leaks_to_logs_or_exceptions(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "zzsecret-banner"
    rig.script(
        ssh=[
            {
                "remote": SH,
                "exit": 255,
                "stderr": f"{secret}\nalice@robot.example.org: Permission denied (publickey).\n",
            }
        ]
    )
    caplog.set_level(logging.DEBUG)
    with pytest.raises(HostError) as failed:
        run(rig)
    shown = caplog.text + repr(failed.value) + str(failed.value) + repr(failed.value.args)
    assert BRAIN in caplog.text and "auth_refused" in caplog.text
    for forbidden in (secret, "Permission denied", "alice", "known_hosts", str(rig.home)):
        assert forbidden not in shown


def test_stdin_bytes_arrive_exactly_and_empty_stdin_is_closed(rig: Rig) -> None:
    payload = bytes(range(256)) + b"\r\n\x00tail"
    rig.script(ssh=[{"remote": SH}, {"remote": SH}])
    run(rig, stdin=payload)
    run(rig)  # no input: DEVNULL, so the fake reads EOF instead of hanging
    first, second = rig.calls()
    assert bytes.fromhex(first["stdin_hex"]) == payload and second["stdin_hex"] == ""


def test_timeout_kills_the_process_group(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH, "sleep": 30}])
    with pytest.raises(HostError) as slow:
        run(rig, timeout=1.0)
    assert slow.value.code == "timeout"
    (call,) = rig.calls()
    assert call["pgid"] == call["pid"]  # its own session and group
    with pytest.raises(ProcessLookupError):
        os.kill(call["pid"], 0)


def test_cancel_kills_the_process_group(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH, "sleep": 30}])
    stop = threading.Event()
    cancel = threading.Timer(0.5, stop.set)
    cancel.start()
    with pytest.raises(HostError) as stopped:
        run(rig, cancel=stop, timeout=20.0)
    assert stopped.value.code == "cancelled"
    with pytest.raises(ProcessLookupError):
        os.kill(rig.calls()[0]["pid"], 0)


def test_output_is_capped(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH, "stdout": "o" * (2 * 1024 * 1024), "stderr": "e" * 200_000}])
    assert len(run(rig)[1]) == 1024 * 1024
    kept = bytearray()  # stderr is capped (and drained past the cap) inside the module
    _drain(io.BytesIO(b"e" * 200_000), 64 * 1024, kept)
    assert len(kept) == 64 * 1024


def test_run_returns_no_stderr(rig: Rig) -> None:
    err = f'Load key "{rig.home}/.ssh/id_rsa": invalid format\nrobot says hi'
    rig.script(ssh=[{"remote": SH, "exit": 3, "stderr": err}, {"remote": SH, "stderr": err}])
    assert run(rig) == (3, b"") and run(rig) == (0, b"")


def test_oserror_becomes_a_pathless_host_error(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.script(ssh=[{"remote": SH}] * 2)

    def boom(*_: Any, **__: Any) -> None:
        raise OSError(28, "No space left on device", "/tmp/solus-ssh-x/known_hosts")

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", boom)
        for call in (
            lambda: run(rig),
            lambda: rig.runner.spawn(rig.target, SH, expected_fingerprint=fingerprint(ED)),
        ):
            with pytest.raises(HostError) as failed:
                call()
            assert failed.value.code == "ssh_unavailable"
            assert "/tmp" not in str(failed.value) + repr(failed.value)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", boom)
        with pytest.raises(HostError) as failed:
            run(rig)
        assert failed.value.code == "ssh_unavailable"


def test_killed_ssh_is_ssh_failed_not_a_remote_exit(rig: Rig) -> None:
    rig.script(ssh=[{"remote": SH, "exit": -9}])
    with pytest.raises(HostError) as failed:
        run(rig)
    assert failed.value.code == "ssh_failed"


@pytest.mark.parametrize("path", ["/tmp/a b/k", "/tmp/a%d/k", "/tmp/$HOME/k"])
def test_common_options_refuse_a_path_ssh_would_expand(path: str) -> None:
    with pytest.raises(ValueError):
        common_options(Path(path))


@pytest.mark.parametrize(
    "words",
    [
        ["/bin/sh", "-c", "id"],
        ["/usr/bin/python3", "-"],
        ["/usr/bin/python3", "-I", "-S", "-B", "~/.solus/agent/xyz.pyz", "n"],
        [
            "/usr/bin/python3",
            "-I",
            "-S",
            "-B",
            f".solus/agent/{'a' * 64}.pyz",
            "b" * 32,
        ],  # relative
        ["/usr/bin/python3", "-I", "-S", "-B", f"~root/.solus/agent/{'a' * 64}.pyz", "b" * 32],
        ["/usr/bin/python3", "-I", "-S", "-B", f"~/../x/.solus/agent/{'a' * 64}.pyz", "b" * 32],
        ["ls", "-l"],
    ],
)
def test_only_solus_picked_remote_words_are_accepted(rig: Rig, words: list[str]) -> None:
    with pytest.raises(ValueError):
        run(rig, words=words)
    assert rig.calls() == []


def test_agent_words_are_accepted_and_exec_local_runs_real_python(rig: Rig) -> None:
    rig.script(ssh=[{"remote": ["/usr/bin/python3", "-I", "-S", "-"], "exec_local": True}])
    code, out = run(rig, words=["/usr/bin/python3", "-I", "-S", "-"], stdin=b"print(40 + 2)\n")
    assert (code, out) == (0, b"42\n")
    pyz = "~/.solus/agent/" + "a" * 64 + ".pyz"
    words = ["/usr/bin/python3", "-I", "-S", "-B", pyz, "b" * 32]
    rig.script(ssh=[{"remote": words, "stdout": "ready\n"}])
    assert run(rig, words=words)[1] == b"ready\n"


@pytest.mark.parametrize(
    "args",
    [
        ("not-a-uuid", "h.example", "u", 22),
        (BRAIN.upper(), "h.example", "u", 22),
        (BRAIN, "-oProxyCommand=x", "u", 22),
        (BRAIN, "a" * 64 + ".example", "u", 22),
        (BRAIN, ("a" * 60 + ".") * 5 + "com", "u", 22),
        (BRAIN, "fe80::1%eth0", "u", 22),
        (BRAIN, "host_name.example", "u", 22),
        (BRAIN, "robot.", "u", 22),
        *[
            (BRAIN, h, "u", 22)
            for h in (
                "010.0.0.1",
                "192.168.010.002",
                "127.1",
                "2130706433",
                "0x7f.1",
                "0x7f",
                "0",
                "0.0.0.0",
                "::",
            )
        ],  # fmt: skip
        (BRAIN, "h.example", "-u", 22),
        (BRAIN, "h.example", "Alice", 22),
        (BRAIN, "h.example", "u" * 33, 22),
        (BRAIN, "h.example", "u", 0),
        (BRAIN, "h.example", "u", 65536),
        (BRAIN, "h.example", "u", True),
    ],
)
def test_host_target_refuses_bad_input(args: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError):
        HostTarget(*args)


@pytest.mark.parametrize(
    "host", ["robot", "pi4", "123abc.lan", "Robot-1.local", "10.0.0.5", "::1", "2001:db8::7"]
)
def test_host_target_accepts(host: str) -> None:
    assert HostTarget(BRAIN, host, "_pi.x-1").port == 22


BAD_EC = EC[:-2] + "9="  # non-canonical padding bits
KEYS = {"ed": f"h ssh-ed25519 {ED}", "ec": f"h ecdsa-sha2-nistp256 {EC}"}


def test_keyscan_prefers_ed25519_and_parses_defensively(rig: Rig) -> None:
    junk = f"# h:22 SSH-2.0-x\nh ssh-dss AAAA\n{KEYS['ec']}\nh ecdsa-sha2-nistp256 {BAD_EC}\n"
    out = junk + KEYS["ed"] + "\n"
    rig.script(**{"ssh-keyscan": [{"remote": [], "stdout": out}]})
    assert rig.runner.keyscan("robot.example.org", 2222) == ("ssh-ed25519", ED)
    (call,) = rig.calls()
    assert call["argv"] == [
        "-T",
        "5",
        "-t",
        "ed25519,ecdsa,rsa",
        "-p",
        "2222",
        "--",
        "robot.example.org",
    ]
    assert "-H" not in call["argv"]


@pytest.mark.parametrize("separator", ["\x0b", "\x0c", "\x1c", "\x85", "\u2028"])
def test_keyscan_ignores_a_key_smuggled_in_a_banner(rig: Rig, separator: str) -> None:
    out = f"# h:22 SSH-2.0-x{separator}h ssh-ed25519 {ED}\n{KEYS['ec']}\n"
    rig.script(**{"ssh-keyscan": [{"remote": [], "stdout": out}]})
    assert rig.runner.keyscan("robot.example.org") == ("ecdsa-sha2-nistp256", EC)


def test_keyscan_refuses_when_no_valid_key(rig: Rig) -> None:
    bad = f"h ecdsa-sha2-nistp256 {BAD_EC}\nh ssh-ed25519 {ED}=\n# c\n\nnot a key line\n"
    rig.script(**{"ssh-keyscan": [{"remote": [], "stdout": bad}]})
    with pytest.raises(HostError) as none:
        rig.runner.keyscan("robot.example.org")
    assert none.value.code == "no_host_key"
    with pytest.raises(ValueError):
        rig.runner.keyscan("-evil")


def test_spawn_gives_a_live_channel_with_the_same_argv(rig: Rig) -> None:
    rig.script(ssh=[{"remote": ["/usr/bin/python3", "-I", "-S", "-"], "exec_local": True}])
    proc = rig.runner.spawn(
        rig.target, ["/usr/bin/python3", "-I", "-S", "-"], expected_fingerprint=fingerprint(ED)
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(b"print('hi')\n")
    proc.stdin.close()
    assert proc.stdout.read() == b"hi\n" and proc.wait(10) == 0
    assert os.getpgid(os.getpid()) != rig.calls()[0]["pgid"]
    with pytest.raises(HostError):
        rig.runner.spawn(rig.target, SH, expected_fingerprint=fingerprint(EC))


def test_pinned_binary_refuses_a_link_out_of_usr_bin(tmp_path: Path) -> None:
    fake = tmp_path / "usr"
    fake.mkdir()
    shutil.copy("/bin/true", tmp_path / "true")
    (fake / "ssh").symlink_to(tmp_path / "true")
    with pytest.raises(HostError):
        pinned_binary("ssh", search=(fake,))
