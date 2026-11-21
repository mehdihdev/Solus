"""Host discovery reads only this machine (proc files, avahi-browse, ~/.ssh/config); no connect."""

import os
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
from livebench.deploy.ssh_discovery import Candidate, HostSearch, find_hosts

FIX = Path(__file__).parent / "fixtures" / "ssh_survey"
NO_AVAHI = Path("/nonexistent/avahi-browse")


def proc(
    tmp: Path, tcp: str | None = None, tcp6: str | None = None, arp: str | None = None
) -> Path:
    net = tmp / "proc" / "net"
    net.mkdir(parents=True, exist_ok=True)
    for name, fixture in (("tcp", tcp), ("tcp6", tcp6), ("arp", arp)):
        if fixture:
            (net / name).write_text((FIX / fixture).read_text())
    return tmp / "proc"


def search(tmp: Path, **kw: Any) -> HostSearch:
    args: dict[str, Any] = {"proc": proc(tmp), "avahi": NO_AVAHI, "ssh_config": tmp / "none"}
    return find_hosts(**{**args, **kw})


def by_source(result: HostSearch, source: str) -> list[Candidate]:
    return [c for c in result.candidates if c.source == source]


@pytest.mark.parametrize(
    ("tcp", "tcp6", "listening"),
    [
        ("tcp_any22", None, True),  # 0.0.0.0
        ("tcp_loop22", None, True),  # 127.0.0.1
        (None, "tcp6_any22", True),  # ::
        (None, "tcp6_loop22", True),  # ::1
        ("tcp_none", "tcp6_none", False),  # :80 on loopback, a connection, a LAN-only bind
        (None, None, False),
    ],
)
def test_loopback_listener_on_port_22(tmp_path: Path, tcp, tcp6, listening) -> None:  # type: ignore[no-untyped-def]
    result = search(tmp_path, proc=proc(tmp_path, tcp=tcp, tcp6=tcp6))
    rows = by_source(result, "loopback")
    assert bool(rows) is listening
    if listening:
        assert (rows[0].host, rows[0].port) == ("localhost", 22)


def test_arp_keeps_only_complete_entries(tmp_path: Path) -> None:
    result = search(tmp_path, proc=proc(tmp_path, arp="arp"))
    assert [(c.address, c.mac) for c in by_source(result, "arp")] == [
        ("192.168.1.1", "aa:bb:cc:dd:ee:01")
    ]


def fake_avahi(tmp: Path, body: str) -> Path:
    path = tmp / "avahi-browse"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_avahi_rows_are_parsed_and_hostile_ones_dropped(tmp_path: Path) -> None:
    binary = fake_avahi(tmp_path, f'cat {FIX / "avahi.txt"}; echo "$@" > {tmp_path}/argv')
    rows = by_source(search(tmp_path, avahi=binary), "mdns")
    assert [(c.host, c.address, c.port) for c in rows] == [
        ("jetson.local", "192.168.1.50", 22),
        ("jetson.local", "fe80::1", 22),
    ]
    assert (tmp_path / "argv").read_text().split() == ["-t", "-p", "-r", "-k", "_ssh._tcp"]


def test_no_avahi_binary_means_no_rows(tmp_path: Path) -> None:
    assert by_source(search(tmp_path), "mdns") == []


def test_avahi_that_hangs_is_cut_off(tmp_path: Path) -> None:
    binary = fake_avahi(tmp_path, "sleep 30")
    assert by_source(search(tmp_path, avahi=binary, avahi_timeout=0.3), "mdns") == []


def test_avahi_failure_is_not_fatal(tmp_path: Path) -> None:
    binary = fake_avahi(tmp_path, "exit 3")
    assert by_source(search(tmp_path, avahi=binary), "mdns") == []


def test_ssh_config_subset(tmp_path: Path) -> None:
    result = search(tmp_path, ssh_config=FIX / "ssh_config")
    rows = {c.alias: c for c in by_source(result, "ssh_config")}
    robot = rows["robot"]
    assert (robot.host, robot.user, robot.port, robot.note) == (
        "192.168.1.50",
        "ubuntu",
        2222,
        None,
    )
    assert "jetson-?" not in rows and "*" not in rows  # wildcards
    assert rows["viajump"].note == "jump hosts are not supported"
    assert "inc" not in rows  # Include block skipped
    assert "after-match" in rows and rows["after-match"].host == "10.0.0.12"
    assert rows["after-match"].user == "pi"
    assert "bad%h" not in rows
    assert set(rows) == {"robot", "viajump", "after-match"}
    assert any("Include" in s for s in result.skipped)
    assert any("Match" in s for s in result.skipped)


def test_ssh_config_match_body_never_leaks(tmp_path: Path) -> None:
    result = search(tmp_path, ssh_config=FIX / "ssh_config")
    assert all(c.host != "10.0.0.11" for c in result.candidates)


def test_ssh_config_unreadable_or_huge_is_skipped(tmp_path: Path) -> None:
    big = tmp_path / "big"
    big.write_text("Host a\n" + "# x\n" * 200_000)
    result = search(tmp_path, ssh_config=big)
    assert by_source(result, "ssh_config") == [] and result.skipped


def test_named_host_is_held_to_the_host_grammar_and_not_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_dns(*a: object, **k: object) -> None:
        raise AssertionError("resolved")

    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    monkeypatch.setattr(socket, "gethostbyname", no_dns)
    bad = ["-oProxyCommand=x", "a b", "127.1", "0.0.0.0", "host%eth0", "x" * 300, "", "a;b"]
    result = search(tmp_path, named=["robot.local", *bad])
    named = by_source(result, "named")
    assert [(c.host, c.address) for c in named] == [("robot.local", None)]
    assert len(result.skipped) >= len(bad)


def test_every_text_field_is_printable_one_line_and_short(tmp_path: Path) -> None:
    long_host = "a" * 65
    cfg = tmp_path / "config"
    cfg.write_text(f"Host {long_host} ok\n  HostName 10.1.1.1\n  User bob\\x01\nHost unié\n")
    result = search(tmp_path, ssh_config=cfg, named=[long_host, "café.local"])
    for c in result.candidates:
        for text in (c.host, c.address, c.mac, c.user, c.alias, c.note):
            assert text is None or (text.isascii() and text.isprintable() and len(text) <= 64)
    assert all(c.host != long_host and c.alias != long_host for c in result.candidates)


def test_find_hosts_never_opens_a_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*a: object, **k: object) -> None:
        raise AssertionError("network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    search(tmp_path, proc=proc(tmp_path, tcp="tcp_any22", arp="arp"), named=["robot.local"])


def test_default_paths_are_the_real_ones_without_crashing() -> None:
    assert find_hosts(avahi=NO_AVAHI, ssh_config=Path("/nonexistent")).candidates is not None
    assert os.name == "posix"


# ---- review fixes ----------------------------------------------------------------------------


def test_lan_flood_cannot_push_out_named_and_config_hosts(tmp_path: Path) -> None:
    rows = "\n".join(
        f"=;eth0;IPv4;h{i};_ssh._tcp;local;j{i}.local;10.0.{i // 250}.{i % 250};22;"
        for i in range(300)
    )
    binary = fake_avahi(tmp_path, f"cat <<'EOF'\n{rows}\nEOF")
    result = search(tmp_path, avahi=binary, ssh_config=FIX / "ssh_config", named=["robot.local"])
    assert [c.host for c in by_source(result, "named")] == ["robot.local"]
    assert by_source(result, "ssh_config")
    assert len(by_source(result, "mdns")) <= 64
    assert any("cut" in s for s in result.skipped)


def test_named_hosts_are_capped_with_a_note(tmp_path: Path) -> None:
    result = search(tmp_path, named=[f"r{i}.local" for i in range(30)] + ["a b"] * 30)
    assert len(by_source(result, "named")) <= 8 and len(result.skipped) <= 12
    assert any("cut" in s for s in result.skipped)


def test_avahi_rows_printed_before_a_hang_are_kept(tmp_path: Path) -> None:
    binary = fake_avahi(
        tmp_path, 'echo "=;eth0;IPv4;h;_ssh._tcp;local;jetson.local;10.0.0.9;22;"; sleep 30'
    )
    rows = by_source(search(tmp_path, avahi=binary, avahi_timeout=0.5), "mdns")
    assert [c.address for c in rows] == ["10.0.0.9"]


@pytest.mark.parametrize(
    "config",
    [
        "Host *\n  ProxyJump bastion\n\nHost robot\n  HostName 10.0.0.5\n",
        "ProxyCommand ssh -W %h:%p b\nHost robot\n  HostName 10.0.0.5\n",
        "Host *.lab\n  ProxyJump bastion\nHost robot\n  HostName 10.0.0.5\n",
        "Match host robot\n  ProxyJump bastion\nHost robot\n  HostName 10.0.0.5\n",
    ],
)
def test_a_proxy_set_outside_the_hosts_own_block_puts_the_note_on_it(
    tmp_path: Path, config: str
) -> None:
    cfg = tmp_path / "config"
    cfg.write_text(config)
    rows = by_source(search(tmp_path, ssh_config=cfg), "ssh_config")
    assert [c.alias for c in rows] == ["robot"] and rows[0].note == "jump hosts are not supported"


def test_a_global_proxy_none_adds_no_note(tmp_path: Path) -> None:
    cfg = tmp_path / "config"
    cfg.write_text("Host *\n  ProxyJump none\nHost robot\n  HostName 10.0.0.5\n")
    assert by_source(search(tmp_path, ssh_config=cfg), "ssh_config")[0].note is None


def test_an_unsearchable_ssh_dir_is_a_note_not_an_exception(tmp_path: Path) -> None:
    d = tmp_path / "dotssh"
    d.mkdir()
    (d / "config").write_text("Host a\n")
    d.chmod(0)
    try:
        result = search(tmp_path, ssh_config=d / "config")
    finally:
        d.chmod(0o700)
    if os.geteuid() != 0:
        assert result.skipped and all(str(tmp_path) not in s for s in result.skipped)


def test_address_refuses_scope_ids_and_unspecified(tmp_path: Path) -> None:
    rows = "\n".join(
        f"=;eth0;IPv6;h;_ssh._tcp;local;j.local;{a};22;"
        for a in ("fe80::1%$(id)", "fe80::1%eth0", "::", "0.0.0.0", "fe80::2")
    )
    binary = fake_avahi(tmp_path, f"cat <<'EOF'\n{rows}\nEOF")
    assert [c.address for c in by_source(search(tmp_path, avahi=binary), "mdns")] == ["fe80::2"]


def test_loopback_listener_on_the_v4_mapped_form_in_kernel_word_order(tmp_path: Path) -> None:
    tcp6 = tmp_path / "tcp6_mapped"
    line = (
        "   0: 0000000000000000FFFF00000100007F:0016 "
        + "0" * 32
        + ":0000 0A 00000000:00000000 00:00000000 00000000 0 0 1 1 0 100 0 0 10 0"
    )
    tcp6.write_text("  sl  local_address\n" + line + "\n")
    net = tmp_path / "proc" / "net"
    net.mkdir(parents=True)
    (net / "tcp6").write_text(tcp6.read_text())
    assert by_source(search(tmp_path, proc=tmp_path / "proc"), "loopback")


def test_a_busy_proc_net_tcp_over_256_kib_is_still_read(tmp_path: Path) -> None:
    net = tmp_path / "proc" / "net"
    net.mkdir(parents=True)
    filler = "   1: 0100007F:1F90 0100007F:C350 01 00000000:00000000 00:00000000 0 0 0 1 0\n"
    listener = (FIX / "tcp_any22").read_text().splitlines()[1] + "\n"
    (net / "tcp").write_text("  sl\n" + filler * 4000 + listener)
    assert len((net / "tcp").read_bytes()) > 256 * 1024
    assert by_source(search(tmp_path, proc=tmp_path / "proc"), "loopback")
