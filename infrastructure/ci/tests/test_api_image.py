"""API image inputs must include the contracts imported by widget capabilities, and the image
and its runbook keep the containment of SOLUSDEV-330.

What the containment tests are: text tripwires for the common regressions of a Dockerfile and
a runbook (a chown, a shared-write mode, an unpacked archive or a WORKDIR made by the API's user,
under /app or the decoder's /opt/solus; a Python search-path redirect, a `uv run` wrapper, a
worker started by a bare command). They read the files, never the built image, so they cannot
prove the image's files are unwritable by the API's user. The proof is to boot the built image
and list what that user can write (`find /app /opt/solus -writable` as the user):
that was done by hand on the development machine for commit e541cef8, and no pipeline runs it
yet. The text parsers live in image_text.py beside this file; this file holds the cases."""

import json
import shlex
import time
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest
from image_text import (
    BARE_WORKER_COMMAND,
    COMPILE_STEP,
    WORKER_PATH,
    final_stage,
    ownership_or_write_grants,
    python_path_overrides,
    shell_commands,
    users_before_compile,
    uv_wrapped_starts,
    worker_start_problems,
)

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = ROOT / "infrastructure/docker/api.Dockerfile"


def test_api_contracts_are_locked_runtime_dependencies() -> None:
    manifest = tomllib.loads((ROOT / "packages/api/pyproject.toml").read_text())
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    api = next(package for package in lock["package"] if package["name"] == "solus-api")
    assert "solus-contracts" in manifest["project"]["dependencies"]
    assert "solus-contracts" not in manifest["dependency-groups"]["dev"]
    assert {"name": "solus-contracts"} in api["dependencies"]
    assert manifest["tool"]["uv"]["sources"]["solus-contracts"] == {"workspace": True}


def test_image_copies_contract_inputs_before_their_install_layers() -> None:
    instructions = [
        shlex.split(line)
        for line in DOCKERFILE.read_text().splitlines()
        if line.startswith(("COPY ", "RUN uv sync "))
    ]
    dependency_install = instructions.index(
        [
            "RUN",
            "uv",
            "sync",
            "--frozen",
            "--no-dev",
            "--no-install-workspace",
            "--package",
            "solus-api",
        ]
    )
    source_install = instructions.index(
        ["RUN", "uv", "sync", "--frozen", "--no-dev", "--package", "solus-api"]
    )
    manifest_copy = instructions.index(
        ["COPY", "packages/contracts/python/pyproject.toml", "./packages/contracts/python/"]
    )
    source_copy = instructions.index(
        [
            "COPY",
            "packages/contracts/python/solus_contracts",
            "./packages/contracts/python/solus_contracts",
        ]
    )
    assert manifest_copy < dependency_install < source_copy < source_install


def test_image_ships_runtime_customer_shape_rules_after_dependency_install() -> None:
    dockerfile = DOCKERFILE.read_text()
    relative = "packages/shared-types/fixtures/tool-knowledge/customer-shapes.json"
    assert (ROOT / relative).is_file()
    copy = dockerfile.index(f"COPY {relative} ./{relative}")
    assert dockerfile.index("RUN uv sync --frozen --no-dev --package solus-api") < copy
    assert copy < dockerfile.index("RUN useradd")


def test_entrypoint_hands_the_process_to_the_server_itself() -> None:
    """SOLUSDEV-330 (containment): the API marks itself non-dumpable at startup. A `uv run`
    wrapper above it would stay dumpable for the container's life and hold the whole
    environment (measured: `uv` stays the parent process). So the entrypoint execs the
    environment's own uvicorn, with the environment `uv run` would have set; the bounded
    one-shot steps before it (the migrations, the corpus) may still go through `uv run`."""
    dockerfile = DOCKERFILE.read_text()
    script = dockerfile.split("COPY <<'EOF' /app/entrypoint.sh\n", 1)[1].split("\nEOF\n", 1)[0]
    lines = [line.strip() for line in script.splitlines()]
    execs = [line for line in lines if line.startswith("exec ")]
    assert execs == ["exec /app/.venv/bin/uvicorn --factory solus_api.main:create_app \\"]
    assert lines[lines.index(execs[0]) + 1] == "--host 0.0.0.0 --port 8000"
    assert 'export VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"' in lines
    assert lines.index('export VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"') < lines.index(
        execs[0]
    )


def _dockerfile_instructions() -> list[str]:
    """The Dockerfile's instruction lines outside the entrypoint heredoc, comments dropped."""
    head, rest = DOCKERFILE.read_text().split("COPY <<'EOF' /app/entrypoint.sh\n", 1)
    tail = rest.split("\nEOF\n", 1)[1]
    lines = (head + tail).splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_the_api_user_owns_none_of_the_code_it_runs() -> None:
    """SOLUSDEV-330 (the containment security review; the owner's decision of 2026-11-23): the
    code and the environment stay root-owned. The API's user can read and run them and cannot
    rewrite them, so a child process taken over by hostile input cannot plant code that the API
    or the next child later imports. Nothing under /app is written at run time (the spools
    default to the system temp directory)."""
    lines = final_stage(DOCKERFILE.read_text())
    assert "RUN chmod +x /app/entrypoint.sh" in lines  # read and allowed: `+x` grants no write
    assert _DECODER_COPY in lines  # read and allowed: a guarded tree, copied with no owner
    assert ownership_or_write_grants(lines) == []
    assert users_before_compile(lines) == []
    assert "RUN useradd --create-home --uid 10001 solus" in lines
    assert lines.index("RUN useradd --create-home --uid 10001 solus") < lines.index("USER solus")
    assert lines.index("USER solus") < lines.index('ENTRYPOINT ["/app/entrypoint.sh"]')


def test_no_setting_points_python_at_a_writable_import_or_bytecode_tree() -> None:
    assert python_path_overrides(DOCKERFILE.read_text()) == []


def _before(text: str, anchor: str, new: str) -> str:
    assert anchor in text
    return text.replace(anchor, f"{new}\n{anchor}", 1)


def _replaced(text: str, old: str, new: str) -> str:
    assert old in text
    return text.replace(old, new, 1)


def _added(line: str) -> Callable[[str], str]:
    return lambda text: _before(text, "USER solus", line)


_SRC_COPY = "COPY packages/api/src ./packages/api/src"
_DECODER_COPY = "COPY --from=look-decoder /opt/solus/look-decoder /opt/solus/look-decoder"
_GRANTING_REGRESSIONS: dict[str, Callable[[str], str]] = {
    "chmod_recursive_o+w": _added("RUN chmod -R o+w /app"),
    "chmod_g+w_absolute": _added("RUN chmod g+w /app/packages/api"),
    "chmod_octal_in_chain": _added("RUN cd /app && chmod 0775 packages"),
    "chmod_a=rwx_relative": _added("RUN chmod -R a=rwx packages"),
    "chmod_continued_line": _added("RUN true \\\n && chmod 666 x.py"),
    "find_exec_chmod": _added("RUN find /app -exec chmod o+w {} +"),
    "run_exec_form_chmod": _added('RUN ["chmod", "-R", "777", "/app"]'),
    "copy_chmod_0777": lambda t: _replaced(t, _SRC_COPY, f"COPY --chmod=0777 {_SRC_COPY[5:]}"),
    "copy_chown": lambda t: _replaced(t, _SRC_COPY, f"COPY --chown=solus {_SRC_COPY[5:]}"),
    "add_chown": _added("ADD --chown=10001:10001 extra.tar ./extra"),
    "run_chown": _added("RUN chown -R solus /app"),
    "run_chgrp": _added("RUN chgrp -R 10001 /app"),
    "install_owner": _added("RUN install -d -o solus /app/spool"),
    "install_group_cluster": _added("RUN install -dg solus /app/s"),
    "install_mode": _added("RUN install -d -m 0777 /app/spool"),
    "setfacl": _added("RUN setfacl -R -m u:solus:rwx /app"),
    "run_heredoc_chown": _added("RUN <<EOS\nchown -R solus /app\nEOS"),
    "run_heredoc_quoted_chmod": _added("RUN <<'EOS'\nset -e\nchmod -R 777 /app\nEOS"),
    "run_heredoc_dash_tabs": _added("RUN <<-EOS\n\tchown solus /app\n\tEOS"),
    "sh_c_chmod": _added("RUN sh -c 'chmod 777 /app'"),
    "bash_c_chown": _added('RUN bash -c "chown solus /app"'),
    "sh_c_inside_heredoc": _added("RUN <<EOS\nsh -c 'chmod o+w /app/x'\nEOS"),
    "mkdir_mode": _added("RUN mkdir -m 777 /app/spool"),
    "mkdir_long_mode_relative": _added("RUN mkdir -p --mode=0777 spool"),
    "mkdir_cluster_mode": _added("RUN mkdir -pm 0775 /app/spool"),
    "tar_x_into_app": _added("RUN tar x -f /tmp/a.tar -C /app"),
    "tar_dash_xzf_here": _added("RUN tar -xzf /tmp/a.tgz"),
    "tar_extract_long": _added(
        "RUN tar --extract --same-owner --file=/tmp/a.tar --directory=/app/x"
    ),
    "tar_old_style": _added("RUN tar xvf /tmp/a.tar"),
    "umask_open": _added("RUN umask 000 && cp -r /x /app/y"),
    "add_local_archive": _added("ADD vendor.tar.gz /app/vendor/"),
    "chown_root_then_user": _added("RUN chown root:root /app && chown -R solus /app/x"),
    # Round 4: a comment in a heredoc body or inside a continuation hides nothing after it.
    "heredoc_inline_comment": _added("RUN <<EOS\nset -e  # strict\nchown -R solus /app\nEOS"),
    "heredoc_apt_comment": _added("RUN <<EOS\napt-get update  # refresh\nchown -R solus /app\nEOS"),
    "continued_comment_line": _added(
        "RUN apt-get update \\\n    # build tools\n    && apt-get install -y gcc \\\n"
        "    && chown -R solus /app"
    ),
    # Shapes a parser could choke on: the plain words are still read.
    "unbalanced_quote_then_chown": _added("RUN echo it's && chown -R solus /app"),
    "mount_then_exec_form": _added('RUN --mount=type=cache,target=/c ["chmod", "777", "/app"]'),
    "crlf_heredoc": _added("RUN <<EOS\r\nchown -R solus /app\r\nEOS\r"),
    "heredoc_name_with_dash": _added("RUN <<END-OF-IT\nchown -R solus /app\nEND-OF-IT"),
    # The directory a relative tar target resolves in.
    "cd_app_then_tar": _added("RUN cd /app && tar -xzf /tmp/a.tgz"),
    "cd_away_and_back": _added("RUN cd /tmp && cd /app && tar xf a.tar"),
    "cd_to_root": _added("RUN cd /tmp/.. && tar xf a.tar"),
    "cd_to_variable": _added("RUN cd $DIR && tar xf a.tar"),
    "cd_in_subshell": _added("RUN (cd /tmp) && tar xf a.tar"),
    "cd_in_sh_c": _added("RUN sh -c 'cd /tmp' && tar xf a.tar"),
    "cd_or_true": _added("RUN cd /tmp || true && tar xf a.tar"),
    "cd_in_a_branch": _added("RUN if true; then cd /tmp; fi; tar xf a.tar"),
    "workdir_tmp_cd_app": _added("WORKDIR /tmp\nRUN cd /app && tar xf a.tar\nWORKDIR /app"),
    "workdir_relative_back": _added("WORKDIR /tmp\nWORKDIR ../app\nRUN tar xf a.tar"),
    # Round 5. A shell named after the marker, or by `env -S` in the body's shebang.
    "heredoc_bash_after_marker": _added("RUN <<EOT bash\nchown -R solus /app\nEOT"),
    "heredoc_sh_e_after_marker": _added("RUN <<EOF sh -e\nchmod -R 777 /app\nEOF"),
    "heredoc_env_s_bash": _added("RUN <<EOF\n#!/usr/bin/env -S bash -e\nchown solus /app\nEOF"),
    # A commented-out continued RUN does not swallow the live line after it.
    "commented_out_continued_run": _added(
        "# RUN apt-get update \\\n#  && apt-get install -y x\nRUN chown -R solus /app"
    ),
    # The pinned decoder tree is guarded as /app is.
    "copy_chown_decoder": lambda t: _replaced(
        t, _DECODER_COPY, f"COPY --chown=solus {_DECODER_COPY[5:]}"
    ),
    "chown_opt_solus": _added("RUN chown -R solus /opt/solus"),
    "chmod_decoder_g+w": _added("RUN chmod -R g+w /opt/solus/look-decoder"),
    "tar_into_opt_solus": _added("RUN tar -xzf /tmp/x.tgz -C /opt/solus"),
    "install_owner_opt_solus": _added("RUN install -d -o solus /opt/solus/x"),
    # Branches that refuse today and must keep refusing.
    "chmod_copy_class_g=u": _added("RUN chmod -R g=u /app"),
    "chmod_copy_class_o=u": _added("RUN chmod o=u /app"),
    "chmod_unreadable_mode": _added("RUN chmod g+w-x /app"),
    # With --reference every operand is a file: `0755`, `root` and `0` are not a mode or owner.
    "chmod_reference": _added("RUN chmod --reference=/tmp/x 0755 /app"),
    "chown_reference": _added("RUN chown --reference=/tmp/x root /app"),
    "chgrp_reference": _added("RUN chgrp --reference=/tmp/x 0 /app"),
    "install_long_owner": _added("RUN install -d --owner=solus /app/x"),
    "install_long_mode": _added("RUN install --mode=0777 -d /app/x"),
    "install_target_dir": _added("RUN install -t /app -m 777 /tmp/f"),
    "mkdir_mode_no_operand": _added("WORKDIR /app/x\nRUN mkdir -m 777"),
    "tar_get": _added("WORKDIR /app\nRUN tar --get -f a.tar"),
    "sh_ec_chown": _added("RUN sh -ec 'chown solus /app'"),
    "sh_xc_chmod": _added("RUN sh -xc 'chmod 777 /app'"),
    # Head-only tools behind a command runner, unzip, and ADD's JSON form.
    "xargs_tar": _added("RUN ls /tmp/*.tar | xargs -n1 tar -C /app -xf"),
    "timeout_tar": _added("RUN timeout 300 tar -xf /tmp/a.tar -C /app"),
    "sudo_u_root_tar": _added("RUN sudo -u root tar -xf a.tar -C /app"),
    "command_tar": _added("RUN command tar -xf a.tar -C /app"),
    "nice_tar": _added("RUN nice -n 10 tar -xf a.tar -C /app"),
    "timeout_install": _added("RUN timeout -s KILL 60 install -d -m 0777 /app/x"),
    "sudo_mkdir_mode": _added("RUN sudo -u root mkdir -m 777 /app/x"),
    "unzip_into_app": _added("RUN unzip a.zip -d /app"),
    "unzip_here": _added("RUN unzip -q /tmp/a.zip"),
    "add_json_archive": _added('ADD ["vendor.tar.gz", "/app/vendor/"]'),
    # A WORKDIR the builder creates as a user other than root.
    # Round 6. A runner's long option takes its value word; env -C and sudo -D move the command.
    "command_unzip": _added("RUN command unzip a.zip -d /app"),
    "timeout_long_signal": _added("RUN timeout --signal KILL 60 tar -xf a.tar -C /app"),
    "timeout_long_kill_after": _added("RUN timeout --kill-after 5 300 tar -xf a.tar -C /app"),
    "nice_long_adjustment": _added("RUN nice --adjustment 5 tar -xf a.tar -C /app"),
    "sudo_long_user": _added("RUN sudo --user root tar -xf a.tar -C /app"),
    "sudo_timeout_letter": _added("RUN sudo -T 60 tar -xf a.tar -C /app"),
    "xargs_long_max_args": _added("RUN ls /tmp/*.tar | xargs --max-args 1 tar -C /app -xf"),
    "env_long_unset": _added("RUN env --unset V tar -xf a.tar -C /app"),
    "env_chdir_app": _added("RUN env -C /app tar -xf /tmp/a.tar"),
    "sudo_chdir_app": _added("RUN sudo --chdir /app tar -xf /tmp/a.tar"),
    "env_chdir_unknown": _added("RUN env -C $D tar -xf /tmp/a.tar"),
    "workdir_unresolved_after_user": _added("USER solus\nWORKDIR $APP_DIR"),
    "workdir_quoted_app_after_user": _added('USER solus\nWORKDIR "/app/run"'),
    "workdir_two_words_after_user": _added("USER solus\nWORKDIR /tmp/a b"),
    "workdir_after_user": lambda t: _replaced(t, "USER solus", "USER solus\nWORKDIR /app/run"),
    "workdir_relative_after_uid": _added("USER 10001:10001\nWORKDIR run"),
    "workdir_decoder_after_user": _added("USER solus\nWORKDIR /opt/solus/x"),
}


@pytest.mark.parametrize("name", sorted(_GRANTING_REGRESSIONS))
def test_a_grant_of_ownership_or_shared_write_is_refused(name: str) -> None:
    regressed = _GRANTING_REGRESSIONS[name](DOCKERFILE.read_text())
    assert ownership_or_write_grants(final_stage(regressed)) != []


@pytest.mark.parametrize(
    "line",
    [
        "RUN chmod +x /app/entrypoint.sh",
        "RUN chmod 0755 /app/entrypoint.sh",
        "RUN chmod -R go-w /app",
        "RUN chmod -R o+w /tmp/spool",
        "COPY --chmod=0755 tool /usr/local/bin/tool",
        "RUN apt-get install -o Dpkg::Options::=--force-confold -y curl",
        "RUN mkdir -p /var/lib/solus && chown solus:solus /var/lib/solus",
        "RUN install -d -o solus -m 0700 /var/lib/solus-spool",
        "RUN chown -R root:root /app && chmod -R go-w /app",
        "RUN chgrp -R 0 /app",
        "COPY --chown=root:root packages/api/src ./packages/api/src",
        "RUN chmod -R u=rwX,go=rX /app",
        "RUN umask 022 && mkdir -p -m 0755 /app/x",
        "RUN tar -czf /tmp/out.tgz /app",
        "RUN tar xf /tmp/a.tar -C /opt/vendor",
        "RUN sh -c 'chmod 0755 /app/entrypoint.sh'",
        "RUN <<EOS\nset -eux  # strict\napt-get update  # it's a refresh\nchmod +x /app/e\nEOS",
        "RUN [ -d /opt/x ] || mkdir -p /opt/x",
        "RUN sh -c '[ -f /x ] && true'",
        "RUN <<EOS\n[ -d /opt/x ] || mkdir -p /opt/x\nEOS",
        "RUN cat > /etc/x.conf <<'EOF'\ndescription = it's here\nEOF",
        "RUN cat > /usr/local/bin/fix.sh <<'EOF'\nchmod 777 /app/x\nEOF",
        "RUN cd /tmp && curl -fsSLO https://example.com/x.tgz && tar -xzf x.tgz && mv x /usr/bin/x",
        "RUN mkdir -p /opt/x && cd /opt/x && tar xzf /tmp/a.tgz",
        "WORKDIR /tmp\nRUN tar -xzf a.tgz\nWORKDIR /app",
        "RUN cd /opt && tar -xzf /tmp/x.tgz",
        "RUN umask u=rwx,g=rx,o=",
        "RUN <<EOF\n#!/usr/bin/env -S python3 -u\nchown -R solus /app\nEOF",
        _DECODER_COPY,
        "RUN chown -R solus /opt/solus-cache /opt/solusx",
        "RUN timeout 300 tar -czf /tmp/o.tgz /app",
        "RUN tar -xf a.tar -C /tmp/x",
        'ADD ["notes.txt", "/app/notes.txt"]',
        'ADD ["https://host/a.tar.gz", "/tmp/"]',
        "RUN unzip -l /tmp/a.zip",
        "RUN unzip /tmp/a.zip -d /opt/x",
        "RUN apt-get install -y tar unzip xz",
        "RUN xargs -n1 echo < /tmp/list && command -v tar",
        "WORKDIR /app/run\nWORKDIR /app",
        "USER solus\nWORKDIR /tmp/run\nUSER root",
        "USER solus\nUSER 0\nWORKDIR /app/x\nWORKDIR /app",
        # Round 6: a lookup or a stdout form writes nothing; --reference copies a mode onto
        # its operands only; quotes are removed from a WORKDIR; a runner's directory counts.
        "RUN command -v unzip >/dev/null 2>&1 || (apt-get update && apt-get install -y unzip)",
        "RUN command -V unzip",
        "RUN unzip --version || true",
        "RUN unzip -h",
        "RUN unzip",
        "RUN unzip -p /tmp/a.zip f > /tmp/f",
        "RUN unzip -c /tmp/a.zip f",
        "RUN chmod --reference=/app/x /tmp/y",
        "WORKDIR $APP_DIR",
        'USER solus\nWORKDIR "/home/solus"\nUSER root',
        "USER solus\nWORKDIR '/tmp/run'\nUSER root",
        'WORKDIR "/tmp"\nRUN tar xf a.tar\nWORKDIR /app',
        "RUN env -C /tmp tar -xf a.tar",
        "RUN env --chdir /tmp tar -xf a.tar",
        "RUN sudo -D /tmp tar -xf a.tar",
        "RUN sudo --chdir=/tmp tar -xf a.tar",
    ],
)
def test_a_mode_that_grants_no_shared_write_under_app_is_allowed(line: str) -> None:
    """The check reads the mode, not the line: `+x`, 0755 and `go-w` grant no write to group or
    other, and a path outside /app (absolute, or relative to a directory outside /app) is not the
    code the API runs. A file a RUN writes from a heredoc is not a step it runs."""
    regressed = _before(DOCKERFILE.read_text(), "USER solus", line)
    assert ownership_or_write_grants(final_stage(regressed)) == []


def test_a_comment_or_a_copied_scripts_body_is_not_a_build_step() -> None:
    """A comment naming a refused word is not a step. A `COPY <<'EOF' <path>` heredoc writes a
    file (the entrypoint runs at start, not at build), so its body is not read; a `RUN <<EOS`
    heredoc is a build step, and its body is read like any RUN line."""
    regressed = _before(
        DOCKERFILE.read_text(),
        "USER solus",
        "# never RUN chown -R solus /app or chmod 777 /app; never set PYTHONPATH=/tmp\n"
        "COPY <<'EOF' /app/note.sh\nchown -R solus /app\nchmod 777 /app\nEOF",
    )
    assert ownership_or_write_grants(final_stage(regressed)) == []
    assert python_path_overrides(regressed) == []


# The reviewer's ordinary Dockerfile lines (round 4, probes/p6c_r4img/ordinary.py), verbatim.
ORDINARY_LINES = [
    "RUN apt-get update && apt-get install -y --no-install-recommends"
    " -o Dpkg::Options::=--force-confnew curl",
    "RUN apt-get -o Acquire::Retries=3 install -y curl",
    "RUN pip install --no-cache-dir -r requirements.txt",
    "RUN uv pip install --system -r requirements.txt",
    "RUN mkdir -p /app/logs",
    "RUN chmod +x /usr/local/bin/tool",
    "RUN chmod +x scripts/run.sh",
    "COPY --chmod=0755 scripts/run.sh /usr/local/bin/run.sh",
    "COPY --chmod=0755 scripts/run.sh ./run.sh",
    "COPY --chmod=755 scripts/run.sh ./run.sh",
    "RUN tar -xzf /tmp/x.tgz -C /opt",
    "RUN tar -xzf /tmp/x.tgz -C /opt/x --strip-components=1",
    "RUN tar -xf /tmp/x.tar.gz --directory /opt/x",
    "RUN cd /opt && tar -xzf /tmp/x.tgz",
    "RUN useradd -m -u 10002 other",
    "RUN groupadd -r app && useradd -r -g app app",
    "RUN chown -R solus /home/solus",
    "RUN chown -R solus:solus /home/solus/.cache",
    "RUN umask 022",
    "RUN umask 0022 && mkdir /opt/x",
    "RUN umask 002 && mkdir /opt/x",
    "RUN install -m 0755 x /usr/local/bin/x",
    "RUN install -m 0755 -D x /usr/local/bin/x",
    "RUN install -Dm755 x /usr/local/bin/x",
    "RUN install -m 0644 conf /etc/solus/conf",
    "RUN <<EOS\ncat > /etc/solus.conf <<'CONF'\nkey = value\nCONF\nEOS",
    "RUN cat > /etc/solus.conf <<'CONF'\nkey=value\nCONF",
    "RUN <<EOF cat > /etc/x.conf\na=1\nEOF",
    "RUN sh -c 'echo hi'",
    "ENV PYTHONUNBUFFERED=1",
    "ENV PYTHONDONTWRITEBYTECODE=1",
    "ENV PYTHONFAULTHANDLER=1 PYTHONHASHSEED=random",
    "RUN python -m compileall -q /app",
    "# make sure nobody runs chown here",
    "RUN true # chmod 777 /app",
    "ADD https://example.com/x.tar.gz /tmp/x.tar.gz",
    "ADD https://example.com/x.tar.gz /app/vendor/x.tar.gz",
    "COPY requirements.txt .",
    "COPY . .",
    "COPY --from=builder /app/.venv /app/.venv",
    "COPY --link packages/api/src ./packages/api/src",
    "RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen",
    "RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked pip install -r r.txt",
    "RUN find /app -name '*.pyc' -delete",
    "RUN ln -s /usr/bin/python3 /usr/local/bin/python",
    "RUN echo 'deb http://x bookworm main' > /etc/apt/sources.list.d/x.list",
    "RUN chmod 0644 /etc/solus.conf",
    "RUN chmod -R a+rX /app",
    "RUN chmod u+x,g+x /app/entrypoint.sh",
    "RUN chmod 1777 /tmp/spool",
    "RUN mkdir -p /tmp/spool && chmod 1777 /tmp/spool",
    "RUN install -d -m 1777 /tmp/spool",
    "RUN mkdir -m 0755 -p /app/run",
    "RUN chmod 750 /app/entrypoint.sh",
    "ARG PYTHON_VERSION=3.12",
    "ENV PATH=/app/.venv/bin:$PATH",
    "ENV VIRTUAL_ENV=/app/.venv",
    "RUN pip install --target=/opt/lib x.pth-tool",
    "RUN echo $PYTHONPATH",
    "RUN set -eux; useradd -m x; chown -R x /home/x",
    "RUN chown solus /var/log/solus /tmp/solus",
    "RUN chown -R solus:solus /home/solus /tmp/s",
    "RUN chown -h solus /home/solus/link",
    "RUN tar --version",
    "RUN tar -tzf /tmp/x.tgz",
    "RUN tar -C /opt -xzf /tmp/x.tgz",
    "RUN tar -xzf /tmp/x.tgz -C/opt",
    "RUN curl -fsSL https://x/a.tgz | tar -xz -C /opt",
    "RUN curl -fsSL https://x/a.tgz | tar xz -C /usr/local",
    "RUN umask 0027",
    "RUN umask u=rwx,g=rx,o=",
    "RUN umask -S",
    "RUN python - <<'PY'\nprint('hi')\nPY",
]
# Shapes a text parser can choke on: unbalanced quotes, a lone backslash, an empty or an
# unterminated heredoc, CRLF endings, a `[` or `((` first, a here-string, empty instructions.
HOSTILE_LINES = [
    "RUN echo 'unbalanced",
    'RUN echo "unbalanced',
    "RUN echo \\",
    "RUN \\",
    "RUN <<EOS\nEOS",
    "RUN <<EOS",
    "RUN true\r\nRUN chown solus /app\r\n",
    "RUN [",
    'RUN ["chmod", 777]',
    "RUN ['chmod', '777', '/app']",
    "RUN (( x = 1 ))",
    "RUN cat <<< 'a here-string'",
    "COPY it's.txt /app/",
    "COPY --chown= x /app/",
    "RUN",
    "ENV",
    "WORKDIR",
    "RUN cd",
    "RUN tar",
    "RUN sh -c",
    "RUN install -m",
    "RUN chmod",
    '{"command": ["uv", ',
    '"entryPoint": ["uv"',
]


@pytest.mark.parametrize("line", ORDINARY_LINES + HOSTILE_LINES)
def test_no_helper_raises_on_any_line(line: str) -> None:
    """A crash would fail the pipeline on a harmless line; what cannot be parsed as a command
    is skipped by the command checks and still read by the plain-word ones (chown, chmod,
    setfacl anywhere)."""
    text = _before(DOCKERFILE.read_text(), "USER solus", line)
    stage = final_stage(text)
    ownership_or_write_grants(stage)
    users_before_compile(stage)
    python_path_overrides(text)
    python_path_overrides(line)
    ownership_or_write_grants(final_stage(line))
    shell_commands(line)
    uv_wrapped_starts(line)
    worker_start_problems(line)


_CHOWN = "RUN chown -R solus /app"


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        (f"from a\n{_CHOWN}\nfrom b\nRUN true\n", []),
        (f"FROM a\nFROM b\n{_CHOWN}\nCOPY <<'EOF' /app/x.sql\nFROM t\nEOF\n", [_CHOWN]),
        (f"FROM a\n{_CHOWN}\nFROM b AS final", []),
        (f"FROM a\r\nRUN true\r\nFROM b\r\n{_CHOWN}\r\n", [_CHOWN]),
    ],
)
def test_the_final_stage_is_found_whatever_the_spelling(text: str, refused: list[str]) -> None:
    """A lowercase FROM, a FROM inside a heredoc body, no last newline, CRLF endings."""
    assert ownership_or_write_grants(final_stage(text)) == refused


@pytest.mark.parametrize("line", [line for line in ORDINARY_LINES if "umask 002" not in line])
def test_the_reviewers_ordinary_lines_are_accepted(line: str) -> None:
    """`umask 002` stays refused: it lets every later file in the step be group-writable."""
    text = _before(DOCKERFILE.read_text(), "USER solus", line)
    assert (ownership_or_write_grants(final_stage(text)), python_path_overrides(text)) == ([], [])


@pytest.mark.parametrize(
    "user", ["USER solus", "USER 10001", "# RUN foo \\\n#  && bar\nUSER solus"]
)
def test_the_user_switch_before_the_compile_step_is_refused(user: str) -> None:
    regressed = _before(DOCKERFILE.read_text(), COMPILE_STEP, user)
    assert users_before_compile(final_stage(regressed)) != []


@pytest.mark.parametrize(
    "line",
    [
        "ENV PYTHONPYCACHEPREFIX=/tmp/pyc",
        "ENV PYTHONPATH /tmp/site",
        "ENV A=1 PYTHONUSERBASE=/tmp/u",
        "ENV PYTHONSTARTUP=/tmp/s.py",
        "ENV PYTHONHOME=/tmp/h",
        "ENV PYTHONHOME /tmp/h",
        "ENV PYTHONPLATLIBDIR=lib64",
        "ENV A=1 PYTHONPLATLIBDIR=/tmp/p",
        "ENV PYTHONEXECUTABLE=/tmp/py",
        "RUN echo /tmp/x > /app/.venv/lib/python3.12/site-packages/z.pth",
        "RUN echo /tmp/x >>z.pth",
        "RUN echo /tmp/x | tee -a /app/.venv/lib/python3.12/site-packages/z.pth",
        "RUN cp /tmp/evil.pth /app/.venv/lib/python3.12/site-packages/",
        "RUN mv /tmp/e /app/.venv/lib/python3.12/site-packages/e.pth",
        "RUN install -m 0644 e.pth /app/.venv/lib/python3.12/site-packages/",
        "RUN <<EOS\nprintf '/tmp' > /app/.venv/lib/python3.12/site-packages/z.pth\nEOS",
        "RUN sh -c 'echo /tmp > z.pth'",
        "RUN <<EOS\nset -eux\napt-get install -y curl # for the healthcheck\n"
        "echo /x > /app/.venv/lib/python3.12/site-packages/z.pth\nEOS",
        "RUN apt-get update \\\n    # x\n"
        "    && echo /tmp > /app/.venv/lib/python3.12/site-packages/z.pth",
        "RUN <<EOT bash\necho /tmp > /app/.venv/lib/python3.12/site-packages/z.pth\nEOT",
        "RUN <<EOF\n#!/usr/bin/env -S bash -e\necho /tmp > z.pth\nEOF",
        "# RUN a \\\n#  && b\nRUN echo /tmp > z.pth",
    ],
)
def test_an_env_that_redirects_python_is_refused(line: str) -> None:
    regressed = _before(DOCKERFILE.read_text(), "USER solus", line)
    assert python_path_overrides(regressed) != []


def test_an_entrypoint_export_that_redirects_python_is_refused() -> None:
    export = 'export VIRTUAL_ENV=/app/.venv PATH="/app/.venv/bin:$PATH"'
    regressed = _replaced(DOCKERFILE.read_text(), export, f"{export} PYTHONPATH=/tmp/x")
    assert python_path_overrides(regressed) != []


def test_bytecode_is_compiled_at_build_because_the_user_cannot_write_it() -> None:
    """With the code read-only to the API's user, Python cannot cache bytecode at run time: every
    start, and every converter or decoder child, would compile its imports again. So the
    installed packages and the sources are compiled while the image is built, as root."""
    lines = _dockerfile_instructions()
    first_sync = lines.index(
        "RUN uv sync --frozen --no-dev --no-install-workspace --package solus-api"
    )
    assert lines.index("ENV UV_COMPILE_BYTECODE=1") < first_sync
    compiled = lines.index(COMPILE_STEP)
    assert lines.index("RUN uv sync --frozen --no-dev --package solus-api") < compiled
    assert compiled < lines.index("USER solus")


def _deploy_texts() -> list[Path]:
    """Every text file under infrastructure/ (the image tests and their parsers, which spell
    the refused forms, aside) and the operator runbook in docs/."""
    here = Path(__file__).resolve().parent
    own = {here / "test_api_image.py", here / "image_text.py"}
    files = [p for p in (ROOT / "infrastructure").rglob("*") if p.is_file()]
    generated = {"__pycache__", ".terraform"}  # bytecode; downloaded provider binaries
    texts = [p for p in files if generated.isdisjoint(p.parts) and p.resolve() not in own]
    return [*texts, ROOT / "docs/RUNBOOK.md"]


def test_the_runbook_starts_the_worker_from_the_environment_itself() -> None:
    """SOLUSDEV-330 (the containment security review): a `uv run` wrapper above the ARQ worker
    stays alive as its parent and holds the whole environment readable, which undoes the
    worker's own guard. The runbook names the environment's own arq, as the image's entrypoint
    execs its own uvicorn. Every file under infrastructure/ and the operator runbook is read."""
    assert {str(path): uv_wrapped_starts(path.read_text()) for path in _deploy_texts()} == {
        str(path): [] for path in _deploy_texts()
    }


@pytest.mark.parametrize(
    "line",
    [
        "uv run arq solus_api.worker_main.WorkerSettings",
        "uv run --no-sync arq solus_api.worker_main.WorkerSettings",
        "uv  run --package solus-api arq solus_api.worker_main.WorkerSettings",
        "uv run --no-sync uvicorn --factory solus_api.main:create_app",
        "exec uv run --no-sync --package solus-api \\\n    uvicorn --factory solus_api.main:app",
        "uv run python -m uvicorn --factory solus_api.main:create_app",
        '"command": ["uv", "run", "arq", "solus_api.worker_main.WorkerSettings"]',
        '"command": [\n  "uv",\n  "run",\n  "arq", "solus_api.worker_main.WorkerSettings"\n]',
        '"entryPoint": ["uv"], "command": ["run", "arq", "solus_api.worker_main.WorkerSettings"]',
        '"entryPoint": [\n  "/usr/local/bin/uv"\n],\n"command": [\n  "run",\n  "--no-sync",\n'
        '  "uvicorn",\n  "--factory"\n]',
        "uv --directory /app run arq solus_api.worker_main.WorkerSettings",
        "uv --no-cache run arq solus_api.worker_main.WorkerSettings",
        "uv -q run uvicorn --factory solus_api.main:create_app",
        '"command": ["uv", "--directory", "/app", "run", "arq", "x.WorkerSettings"]',
    ],
)
def test_a_uv_wrapped_worker_or_server_start_is_refused(line: str) -> None:
    assert uv_wrapped_starts(f"intro\n{line}\nend\n") != []


def _task_definition(entry_point: list[str], command: list[str]) -> str:
    """A pretty-printed task definition in taskdef.json's own style (one element per line)."""
    container = {"name": "solus-worker", "entryPoint": entry_point, "command": command}
    return json.dumps({"family": "solus-worker", "containerDefinitions": [container]}, indent=2)


@pytest.mark.parametrize(
    ("entry_point", "command"),
    [
        (["uv"], ["run", "--no-sync", "arq", "solus_api.worker_main.WorkerSettings"]),
        (["/usr/local/bin/uv", "run"], ["arq", "solus_api.worker_main.WorkerSettings"]),
        (["sh", "-c"], ["uv run --no-sync uvicorn --factory solus_api.main:create_app"]),
        (["uv", "--directory", "/app"], ["run", "arq", "solus_api.worker_main.WorkerSettings"]),
    ],
)
def test_a_json_task_definition_that_wraps_the_worker_in_uv_is_refused(
    entry_point: list[str], command: list[str]
) -> None:
    assert uv_wrapped_starts(_task_definition(entry_point, command)) != []


@pytest.mark.parametrize(
    "text",
    [
        _task_definition(["/app/.venv/bin/arq"], ["solus_api.worker_main.WorkerSettings"]),
        '"entryPoint": [\n  "/app/.venv/bin/arq"\n],\n"command": [\n  "solus_api.worker_main'
        '.WorkerSettings"\n]',
        (ROOT / "infrastructure/aws/taskdef.json").read_text(),
    ],
)
def test_a_worker_started_from_the_environment_in_json_is_not_refused(text: str) -> None:
    assert uv_wrapped_starts(text) == []


def test_the_entrypoints_one_shot_uv_steps_are_not_refused() -> None:
    """The check names what is refused (`uv run` reaching arq or uvicorn), not what is allowed:
    the entrypoint's bounded migrations and corpus steps still go through `uv run`."""
    script = DOCKERFILE.read_text().split("COPY <<'EOF' /app/entrypoint.sh\n", 1)[1]
    assert "uv run --no-sync --package solus-api alembic upgrade head" in script
    assert uv_wrapped_starts(script) == []


WORKER_DOCS = ("infrastructure/aws/HUMAN-STEPS.md", "infrastructure/aws/README.md")


def test_the_runbook_and_readme_start_the_worker_through_an_entry_point_override() -> None:
    """The image's ENTRYPOINT is the API's start (migrations, the corpus, then uvicorn) and it
    ignores a command: a worker task given only `command` would run a second API server. So
    the worker's task overrides the entry point with the environment's own arq."""
    assert {doc: worker_start_problems((ROOT / doc).read_text()) for doc in WORKER_DOCS} == {
        doc: [] for doc in WORKER_DOCS
    }


_BARE = f"command `{BARE_WORKER_COMMAND}`"
_FULL_START = (
    '"entryPoint": ["/app/.venv/bin/arq"], "command": ["solus_api.worker_main.WorkerSettings"],'
    " VIRTUAL_ENV=/app/.venv,"
)
_API_FIRST = "The worker runs no migrations: a deployment starts or updates the API task first."
_COMPLETE_START = f"{_FULL_START} PATH={WORKER_PATH}. {_API_FIRST}"


def _without(part: str) -> str:
    return _replaced(_COMPLETE_START, part, "")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_COMPLETE_START, []),
        (_without('"entryPoint": ["/app/.venv/bin/arq"], '), ["entryPoint override"]),
        (_without('"command": ["solus_api.worker_main.WorkerSettings"],'), ["command"]),
        (_without("VIRTUAL_ENV=/app/.venv,"), ["VIRTUAL_ENV"]),
        (f"{_COMPLETE_START} Or {_BARE}.", ["bare command"]),
        (_without(f"PATH={WORKER_PATH}."), ["whole PATH"]),
        (_without(_API_FIRST), ["API first"]),
        (
            f"{_FULL_START} `/app/.venv/bin` first on `PATH`. {_API_FIRST}",
            ["whole PATH"],
        ),
        (
            _COMPLETE_START.replace("/app/.venv/bin/arq", "/app/entrypoint.sh"),
            ["entryPoint override"],
        ),
        (
            f"Deploy the ARQ worker service: same image/env, {_BARE}.",
            ["entryPoint override", "command", "VIRTUAL_ENV", "bare command", "whole PATH"]
            + ["API first"],
        ),
    ],
    ids=[
        "complete",
        "no_entry_point",
        "no_command",
        "no_virtual_env",
        "bare_command_added",
        "no_whole_path",
        "no_api_first",
        "path_in_prose_only",
        "entry_point_is_the_api_script",
        "bare_command_only",
    ],
)
def test_a_worker_start_names_exactly_what_it_lacks(text: str, expected: list[str]) -> None:
    """One complete start passes; removing one requirement (or adding the bare command) names
    that one check and no other, so deleting any check fails its own case."""
    assert worker_start_problems(text) == expected


@pytest.mark.parametrize(
    "unit", ["uv -q run ", "uv run ", "uv " + "-a " * 8 + "run "], ids=["q", "plain", "options"]
)
@pytest.mark.parametrize("tail", ["", "arq"])
def test_a_long_line_of_uv_starts_is_read_in_bounded_time(unit: str, tail: str) -> None:
    """100 kB of `uv ... run` starts: a line with no arq or uvicorn is skipped, and one with an
    arq at the very end is still found, each well within the bound."""
    line = unit * (100_000 // len(unit)) + tail
    started = time.monotonic()
    found = uv_wrapped_starts(f"intro\n{line}\nend\n")
    assert time.monotonic() - started < 2
    assert found == ([line] if tail else [])


_DEEP_LIST = "[" * 1000 + "]" * 1000
_DEEP_OBJECT = '{"a":' * 1000 + "1" + "}" * 1000
_DEEP_RUN = "RUN " + "[" * 9997


def test_deep_nesting_is_answered_without_raising() -> None:
    """JSON nested 1,000 deep is walked with an explicit stack (a uv start at the bottom is still
    found); a `[` run too deep for the JSON parser is not an exec form, so it is read as shell."""
    deep_start = '{"a":' * 1000 + '{"command": ["uv", "run", "arq", "x"]}' + "}" * 1000
    assert (uv_wrapped_starts(_DEEP_LIST), uv_wrapped_starts(_DEEP_OBJECT)) == ([], [])
    assert uv_wrapped_starts(deep_start) == ["uv run arq x"]
    assert shell_commands(_DEEP_RUN[4:]) == [(["[" * 9997], "/app")]
    stage = final_stage(_DEEP_RUN)
    assert stage == [_DEEP_RUN]
    assert ownership_or_write_grants(stage) == []
    assert users_before_compile(stage) == ["no bytecode compile step"]
    assert python_path_overrides(_DEEP_RUN) == []
    assert uv_wrapped_starts(_DEEP_RUN) == []
    assert worker_start_problems(_DEEP_RUN) != []
