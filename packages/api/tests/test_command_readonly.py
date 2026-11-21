"""SOLUSDEV-326 T20: Build auto-runs only a read-only command list
(ADR-031 amendment 2026-11-18, docs/api/code-command-execution.md §10.1).

The risk badges are a denylist; this is the allow list in front of them. It fails
closed: an unlisted program, a look-alike name or a writing option keeps its card.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
from solus_api.agent import command_readonly as ro
from solus_api.agent.command_auto import auto_eligible
from solus_api.agent.command_policy import Risk, classify

_DOC = Path(__file__).resolve().parents[3] / "docs/api/code-command-execution.md"

_CARD = (
    'ros2 topic pub --once /cmd_vel geometry_msgs/msg/Twist "{linear: {x: 0.5}}"'
    " | ros2 service call /reset std_srvs/srv/Empty"
    " | ros2 action send_goal /arm/follow_joint_trajectory"
    ' control_msgs/action/FollowJointTrajectory "{}"'
    " | ros2 param set /arm max_velocity 3.0 | ros2 bag play recorded_motion"
    " | ros2 run pkg node | ros2 launch pkg x.launch.py | ros2 --log-level info topic list"
    " | cansend can0 123#DEADBEEF | cangen can0 | mosquitto_pub -t robot/cmd -m go"
    ' | gz topic -t /cmd_vel -m gz.msgs.Twist -p "linear: {x: 1}"'
    " | nmcli connection up home | udisksctl mount -b /dev/sda1 | dbus-monitor"
    " | dbus-update-activation-environment --systemd X=1 | at now | xdotool type hi"
    " | gsettings set org.gnome.desktop.a b c | dconf write /a 1"
    " | gnome-terminal -- touch x | kitty @ launch touch x"
    " | nvim --server /tmp/s --remote-send x | vim --servername X --remote-send x"
    " | alacritty msg create-window -e touch x | wezterm cli spawn -- touch x"
    " | byobu send-keys -t 0 id Enter | tmux send-keys x | docker version"
    " | systemctl --user status | busctl --user list | code --remote x"
    " | ln -s /run/user/1000/bus bus | touch x | mkdir build | cp a b | mv a b"
    " | chmod +x x | sed -n 1p f | awk 1 f | tee out | find . -exec cat {} ;"
    " | find . -execdir x ; | find . -delete | find . -fprint out | find . -fls out"
    " | grep -R foo . | grep -rR foo . | grep --dereference-recursive foo ."
    " | sha256sum -c sums.txt | sha256sum --check sums.txt | md5sum -bc sums"
    " | wc --files0-from=list | ls2 | lsx | ./ls | tools/ls | ../ls"
    " | arduino-cli upload -p /dev/ttyUSB0 | arduino-cli core install arduino:avr"
    " | pip install x | pip3 download x | pip uninstall x | python3 -V"
    " | python3 script.py | gcc --version x | cat /dev/ttyUSB0"
    # D1 (user, 2026-11-20): confined they answer wrong or fail (ps sees itself, id
    # drops the groups, arduino-cli has no ~/.arduino15), so they keep the card.
    " | ps aux | ps | id | id -nG | arduino-cli board list | arduino-cli version"
    " | arduino-cli board listall uno | arduino-cli core list | arduino-cli lib list"
)
#: Arguments shown to write, execute or reach the network beyond the spec's list.
_CARD_FOUND = (
    # GNU getopt accepts any unambiguous prefix of a long option.
    "sha256sum --che sums.txt | wc --files0=list | grep --dereference-r foo ."
    " | find . -fprint0 out | find . -fprintf out %p | find . -okdir x ; | find . -ok x ;"
    " | sha512sum -c s | sha1sum --check s | wc --files0-from list"
    # grep -D read reads every device a recursion meets, as -R does.
    " | grep -r -D read foo /dev | grep -r --devices=read foo /dev"
    # BSD grep (macOS /usr/bin/grep): -S makes -r follow every symlink it meets.
    " | grep -rS x . | grep -Sr x . | grep -r -S x . | grep -rnS x ."
    # A workspace config names the discovery tools arduino-cli executes; --log-file writes.
    " | arduino-cli board list --config-file evil.yaml | arduino-cli lib list --log-file=out"
    " | arduino-cli core list --config-dir x | arduino-cli board listall --additional-urls http://x"
    # pip writes a log, runs another interpreter, or asks an index.
    " | pip list --log out.txt | pip list --python ./x | pip list --outdated | pip3 list -o"
    " | pip list --out | pip list -u | pip list --index-url http://x | pip list --proxy http://x"
    " | pip list --cache-dir x"
    # Subcommands are matched exactly, with no option before them.
    " | ros2 topic | ros2 topic --help list | ros2 Topic list | arduino-cli board attach"
    " | arduino-cli --config-file x version | pip --python ./x list | pip config list"
    " | ros2 param dump /arm | ros2 bag record -a | ros2 lifecycle set /n configure"
    " | python3 -h | gcc -v | gcc --help --version | --version"
    # Review of T20: `--filter` is eval()'d by ros2 on every message.
    " | ros2 topic echo /rosout --filter 1 | ros2 topic hz /x --filter=1"
    " | ros2 topic echo /x --filt 1"
    # A DDS participant loads DEFAULT_FASTRTPS_PROFILES.xml from the linked folder.
    " | ros2 topic list | ros2 topic echo /joint_states --once | ros2 node list"
    " | ros2 node info /arm | ros2 service list | ros2 action list"
    " | ros2 param get /a b | ros2 lifecycle get /n"
    # pip fetches a find-links URL, and a keyring provider is a program it runs.
    " | pip list -f http://x | pip list --find-links=http://x | pip3 list --find http://x"
    " | pip list --keyring-provider subprocess | pip list --trusted-host x"
    " | pip list --cert x | pip3 list --client-cert x"
    # A device or /proc path in any spelling, and any path that climbs with `..`.
    " | cat /dev//ttyACM0 | cat //dev/ttyACM0 | cat /dev/./ttyACM0"
    " | cat ../../../../../../dev/ttyACM0 | cat /dev/../dev/ttyUSB0 | cat /dev/char/166:0"
    " | cat /proc/self/root/dev/ttyACM0 | head -c 10 /dev//ttyUSB0 | tail -f /./dev/ttyUSB0"
    " | grep -f /dev//ttyACM0 x | grep -f/dev//ttyACM0 x"
    " | grep -r --exclude-from=/dev//ttyACM0 x . | find -files0-from /dev//ttyACM0"
    " | du --files0-from=/dev//ttyACM0 | lsusb -D /dev/bus/usb/001/002"
    " | cat /dev/hidraw0 | cat /dev/i2c-1 | cat /dev/video0 | head -c 10 /dev/sda"
    " | cat /dev/rfcomm0 | cat /dev/spidev0.0 | cat /dev/input/event0 | ls /dev"
    " | cat ../notes.txt | ros2 bag info /dev/sda | pip show /proc/self/environ"
    # A rustup proxy runs the toolchain rust-toolchain.toml names, even for --version.
    " | rustc --version | rustup --version | rustdoc --help | rustfmt --version"
    " | clippy-driver --version | cargo-clippy --version | rust-analyzer --version"
    # systemd elevation is denied (run0) or badged (machinectl): never the info rule's.
    " | run0 --help | machinectl --version"
    # pip's optparse aliases of a refused option: --log is also --log-file and
    # --local-log, --index-url is also --pypi-url (pip 24.0 cmdoptions).
    " | pip list --log-file=out.txt | pip show --local-log=out.txt x"
    " | pip3 freeze --local-log out.txt -r r.txt | pip list --loc out.txt"
    " | pip list --log-f out.txt | pip list --pypi-url http://x | pip3 list --pypi=http://x"
    # Tools that load workspace plugins or config code before --version/--help.
    " | flake8 --version | flake8 --help | pylint --version | idf.py --version"
    " | conan --version | sbt --version"
    # Review of T21: tail reopens the NAME for the whole run, so a link to a port
    # that is not plugged in yet is opened when it appears.
    " | tail -F notes.txt | tail --follow=name notes.txt | tail --retry -f devdir/x"
    " | tail -n5F notes.txt | tail --fol notes.txt | tail --ret -f x"
    # ...and these open files INSIDE a directory the argv names, which no check of
    # the argv sees: bag/metadata.yaml, vendor/*.dist-info/METADATA, <root>/sys/...
    " | ros2 bag info recorded | pip list --path vendor | pip freeze --path=vendor"
    " | pip3 list --pat vendor | lscpu --sysroot fake | lscpu -sfake | lscpu -s fake"
    " | lscpu --sys=fake | lsblk --sysroot fake | lsblk --sysroot=fake"
    # T20b: names match exactly and case-sensitively. /usr/bin/HEAD is lwp-request,
    # an HTTP client, on Debian/Ubuntu; U+212A (KELVIN SIGN) lower-cases to "k".
    " | HEAD http://x | HEAD -m DELETE http://x | /usr/bin/HEAD -m PUT http://x"
    " | LS -la | Cat x | PIP list | ROS2 pkg list | lsbl\u212a | Arduino-CLI version"
    # ...but a device path is refused in any case: macOS volumes fold it.
    " | cat /DEV/ttyUSB0 | cat /Dev/cu.usbmodem1 | grep -f/DEV/ttyACM0 x"
    " | cat /PROC/self/root/dev/ttyACM0 | head -c1 x:/DEV/sda"
    # pip and arduino-cli read subcommands take no option at all.
    " | pip list --format=json | pip show -f numpy | pip3 freeze --all | pip check -v"
    " | pip list --exists-action w | pip3 show numpy -- | pip list -"
    " | arduino-cli board list --format json | arduino-cli version --json"
    " | arduino-cli lib list -a | arduino-cli core list --all"
    # Read workspace configuration that selects or loads code, even for --version:
    # poetry loads <pyproject dir>/.poetry/plugins first (verified, poetry 2.2.1).
    " | poetry --version | poetry --help | west --version | mix --version"
    " | rebar3 --version | dotnet --version | fab --version | cargo-miri --version"
    # socat, the vim family and emacsclient carry runs_shell with any argument.
    " | vim --version | vi --help | socat --help | emacsclient --version"
    # T33 (ADR-031 amendment 2026-11-19): every path stays inside the linked folder. An
    # absolute path, a `~` path and a `..` segment keep the card, with no exception...
    " | cat /etc/passwd | cat ~/.ssh/id_ed25519 | cat ../x | cat x/../../y"
    " | cat a/b/../../../c | basename /a | df -h / | wc -l / | cat ~ | cat ~root/x | ls .."
    # ...as a separate option value, attached to a short option, or after `=`.
    " | grep --file=/x foo . | grep -f/x foo . | grep -f /x foo . | grep -f~/x foo ."
    " | grep -f../x foo . | grep --file=~/x foo . | grep --file=../x foo ."
    " | head -n5c../x | tail -n5f/x | ls -I.. | ls -Isrc/x | grep -fa~b foo . | cat x=/y"
    " | cat a:/y | cat a,~/y | pip show ~/x | ros2 pkg prefix /x | lsusb -D ~/x"
    " | /usr/bin/cat /etc/hostname"
    # T33 review: a list file carries the path the argv rule refuses (`..` inside `l`)...
    " | find -files0-from l | find . -files0-from l | du --files0-from=l | du --files0 l"
    " | du -a --files0-from l | /usr/bin/find -files0-from l -printf %p"
    # ...and a walk that follows symlinks crosses a committed `cfg -> ../outside`.
    " | find -L . | find . -follow | find -L . -name x | du -aL . | du --dereference ."
    " | du --deref . | du -L | ls -laL | ls -LR . | ls --dereference . | ls --deref"
)
_AUTO = (
    "ls -la | /usr/bin/ls -la | cat README.md | head -n 5 a.txt | tail -n 20 log.txt"
    ' | wc -l a.txt | grep -rn setup src | find . -name "*.ino" | stat a | du -sh .'
    " | df -h | sha256sum build/x.hex | uname -a | lsusb | pwd"
    " | ros2 interface show std_msgs/msg/String | ros2 pkg list | tail -f log.txt"
    " | lscpu | lsblk -s"
    " | cat src/dev/notes.txt | ls dev"
    " | pip list | pip3 show numpy | python3 --version | gcc --help | ros2 --help"
    " | pip show numpy scipy | pip3 freeze | pip check"
    " | HEAD --version | cat DEV/notes.txt"
    # T33: relative names inside the folder, `~` and `..` that are not a prefix or a segment.
    " | cat a/b.txt | cat a..b | cat ..a/x... | cat a~b | cat x/~y | grep -rn a/b src"
    " | grep --include=src/a.py x . | grep --exclude-dir=.git -rn x . | ls -I.git"
    " | head -n5 a.txt | stat ./a | cat -- -x"
    # T33 review: following only the names the argv carries stays; the plan checks those.
    " | find -H . | du -D src | du --dereference-args src | ls -lH src | ls -R ."
    " | ls --dereference-command-line src | find -P . -type l"
)


def _argvs(text: str) -> list[list[str]]:
    return [shlex.split(row) for row in text.split(" | ")]


@pytest.mark.parametrize("argv", _argvs(_CARD) + _argvs(_CARD_FOUND), ids=" ".join)
def test_a_command_off_the_read_only_list_keeps_its_card(argv: list[str]) -> None:
    assert auto_eligible({"argv": argv}) is False


@pytest.mark.parametrize("argv", _argvs(_AUTO), ids=" ".join)
def test_a_read_only_command_may_auto_run(argv: list[str]) -> None:
    assert classify(argv).risks == ()
    assert auto_eligible({"argv": argv}) is True


@pytest.mark.parametrize("program", sorted(ro.PROGRAMS))
def test_every_listed_program_is_read_only_bare_and_by_absolute_path(program: str) -> None:
    assert ro.read_only([program])
    assert ro.read_only([f"/usr/bin/{program}", "x"])
    assert not ro.read_only([program + "2"]) and not ro.read_only(["g" + program])


@pytest.mark.parametrize("argv", [None, "ls", [], [1], ["ls", 1], [""], ("ls",)])
def test_read_only_never_raises_on_a_malformed_argv(argv: object) -> None:
    assert ro.read_only(argv) is False


def test_a_path_out_of_the_linked_folder_is_refused_in_one_pass_and_never_raises() -> None:
    """T33: judged on the text alone; a long argument costs one scan, not one per suffix."""
    assert ro.read_only(["cat", "-" + "x" * 200_000 + "/y"]) is False
    assert ro.read_only(["cat", "a/" * 100_000 + ".."]) is False
    assert ro.read_only(["cat", "a/" * 100_000 + "b", "", "-", "--"]) is True
    assert ro.read_only(["cat", "\x00", "\ud800"]) is True
    assert ro.read_only(["cat", "\x00/..\x00", "x"]) is True  # not a `..` segment
    assert ro.read_only(["/etc/passwd", "--help"]) is True  # the info rule names no path


def test_the_predicate_alone_does_not_make_a_command_eligible() -> None:
    """Every earlier condition stays: a listed program with a risk keeps its card."""
    assert ro.read_only(["make", "--version"])
    assert not auto_eligible({"argv": ["make", "--version"]})
    assert not auto_eligible({"argv": ["ls"], "shell": True})


def test_the_list_itself_refuses_what_the_badges_used_to_catch() -> None:
    """The allow list does not lean on the HARDWARE regex or on a dropped row."""
    assert not ro.read_only(["cat", "/dev/ttyUSB0"])
    assert not ro.read_only(["cat", "x:/dev/ttyUSB0"])
    assert not ro.read_only(["cat", "/DEV/ttyUSB0"])
    assert ro._names_refused_path("-f/DEV/ttyACM0")  # not by grep's -D in "/DEV"
    assert Risk.HARDWARE in classify(["cat", "/DEV/ttyUSB0"]).risks
    assert Risk.HARDWARE in classify(["cat", "/Dev/cu.usbmodem1"]).risks
    # `--filter` stays refused should a DDS row of ros2 ever come back.
    assert ro._uses_refused_option(["--filt", "x"], ro.REFUSED["ros2"])
    assert ro._uses_refused_option(["--filter=x"], ro.REFUSED["ros2"])


def test_machinectl_keeps_a_badge_and_run0_is_denied() -> None:
    """SOLUSDEV-326 T22: run0 joined ELEVATION in both deny tables, so it has no card."""
    assert Risk.RUNS_SHELL in classify(["machinectl", "shell", "root@"]).risks
    assert not classify(["machinectl", "shell", "root@"]).denied
    for argv in (["run0", "shell", "root@"], ["run0", "--help"], ["/usr/bin/run0", "id"]):
        verdict = classify(argv)
        assert verdict.denied and verdict.reason == "run0 elevates privileges", argv
        assert not auto_eligible({"argv": argv}), argv


_RUNS_SHELL = (
    "socat - EXEC:id | socat TCP-LISTEN:1 system:id | socat - SHELL:id"
    " | socat STDIO!!exec:id - | vim -c !id x | nvim --cmd !id | gvim +!id x"
    " | /usr/bin/vim -c q | emacsclient --eval (shell-command) | emacsclient -e (x)"
    " | emacsclient --eval=(x)"
    # T20b: any argument at all. The per-flag parsers kept missing forms.
    " | vim -S x.vim | vim -u rc x | vim -U rc | nvim -s keys x | vim --remote-send x"
    " | vim --rem x | vi x | view x | ex x | rvim x | rview x | evim x | eview x"
    " | gview x | vimdiff a b | gvimdiff a b | vimx x | VIM x"
    " | socat - TCP:host:1 | emacsclient x | nvim -R x"
)


@pytest.mark.parametrize("argv", _argvs(_RUNS_SHELL), ids=" ".join)
def test_a_program_that_runs_a_shell_from_its_arguments_keeps_the_badge(argv: list[str]) -> None:
    """Security review 2026-10-18 item 6, kept without the session-IPC name list."""
    assert Risk.RUNS_SHELL in classify(argv).risks


@pytest.mark.parametrize("argv", _argvs("socat | vim | nvim | vi | emacsclient | less -R x"))
def test_the_same_programs_carry_no_shell_badge_without_an_argument(argv: list[str]) -> None:
    assert Risk.RUNS_SHELL not in classify(argv).risks


def test_the_build_prompt_says_where_a_read_only_result_goes() -> None:
    from solus_api.agent.modes import ActionMode
    from solus_api.agent.prompt import system_prompt
    from solus_api.models import SolMode

    text = system_prompt(SolMode.EXPERT, action_mode=ActionMode.DO)
    assert "read-only code.exec" in text
    assert "comes back to you in this turn; for live ROS" in text
    assert "code.ros2_topics and code.ros2_nodes; anything else" in text


# ----------------------------------------------------------- doc parity (§10.1)


def _documented_list() -> tuple[
    set[str], set[str], dict[str, set[str]], set[tuple[str, ...]], set[str], set[str], set[str]
]:
    """Parse THE list: the one fenced block in §10.1 that starts with `info:`."""
    section = _DOC.read_text().split("### 10.1 Auto-run", 1)[1].split("\n### ", 1)[0]
    blocks = re.findall(r"```text\n\s*(info:.*?)```", section, flags=re.S)
    assert len(blocks) == 1, "§10.1 holds the read-only list exactly once"
    info: set[str] = set()
    programs: set[str] = set()
    refused: dict[str, set[str]] = {}
    subcommands: set[tuple[str, ...]] = set()
    paths: set[str] = set()
    bare: set[str] = set()
    out: set[str] = set()
    for line in blocks[0].strip().splitlines():
        head, _, tail = line.partition(":")
        kind, *names = head.split()
        words = tail.split()
        if kind == "info":
            info |= set(words)
        elif kind == "program":
            programs |= set(words)
        elif kind == "refuse":
            refused.setdefault(names[0], set()).update(words)
        elif kind == "subcommand":
            subcommands |= {(*names, word) for word in words}
        elif kind == "refuse-path":
            paths |= set(words)
        elif kind == "no-option":
            bare |= set(words)
        elif kind == "refuse-outside":
            out |= set(words)
        else:
            raise AssertionError(f"unknown line in the §10.1 list: {line!r}")
    return info, programs, refused, subcommands, paths, bare, out


def test_the_documented_list_is_the_modules_tables() -> None:
    info, programs, refused, subcommands, paths, bare, out = _documented_list()
    assert out == {*ro.OUTSIDE_PREFIXES, ro.OUTSIDE_SEGMENT} == {"/", "~", ".."}
    assert "ADR-031 amendment of 2026-11-19" in _DOC.read_text()
    assert paths == set(ro.REFUSED_PATHS)
    assert bare == set(ro.NO_OPTIONS) == {"pip", "pip3"}
    assert not bare & set(ro.REFUSED), "no option at all, so no refusal set to defeat"
    assert info == set(ro.INFO_ONLY)
    assert programs == set(ro.PROGRAMS)
    assert refused == {name: set(options) for name, options in ro.REFUSED.items()}
    assert subcommands == set(ro.SUBCOMMANDS)
    assert "ADR-031 amendment of 2026-11-18" in _DOC.read_text()


def test_the_reviews_open_items_are_recorded_as_decided() -> None:
    """T20b: the user's decisions of 2026-11-18 replace the three open notes."""
    section = _DOC.read_text().split("### 10.1 Auto-run", 1)[1].split("\n### ", 1)[0]
    text = " ".join(section.split())
    assert "awaits the user's confirmation" not in text and "needs the user" not in text
    assert "ros2 verbs that join DDS stay off auto-run" in text
    assert "`--version` and `--help` run only isolated" in text
    assert "Dropped 2026-11-20 (user decision D1" in text
    assert "exact basename, case-sensitive" in text
