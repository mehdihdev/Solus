"""The declared child-environment allowlist for the freecad fork.

`bin/launch` scrubs the environment with `env -i` and passes exactly `CHILD_ENV_ALLOWLIST`
(pinned by `tests/test_launch_entrypoint.py`). Changing this set is a PROVENANCE re-review
trigger. Three kinds of names:

* fixed basics the launcher forwards (`HOME`, `USER`, `LANG`, `LC_ALL`, `TMPDIR`); `PATH` is a
  constant in the launcher and is never inherited;
* values the COMPANION sets (`COMPANION_SET_ENV`): the confined workspace and the loopback RPC
  port and token of the Solus add-on (ADR-045). They arrive through the companion's delivery
  seam, never from the host environment, so they are NOT in `env.allow`. The token is the one
  credential-shaped name here and is deliberate: it is delivered by the companion from
  `~/.solus/freecad/` and never logged or sent to a model (integrations/mcp/CLAUDE.md rule 7);
* nothing else. Upstream's own knobs (host, restricted mode, auth, CORS) are not forwarded.
"""

COMPANION_SET_ENV: frozenset[str] = frozenset(
    {
        "SOLUS_MCP_WORKSPACE",
        "SOLUS_FREECAD_RPC_PORT",
        "SOLUS_FREECAD_RPC_TOKEN",
    }
)

CHILD_ENV_ALLOWLIST: frozenset[str] = (
    frozenset({"HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "PATH"}) | COMPANION_SET_ENV
)
