@echo off
rem integrations\mcp\freecad\bin\launch.cmd — Solus-authored ADR-031 entrypoint (Windows twin of
rem ./launch). The companion's _launch_command runs this file instead of ./launch on Windows, and
rem refuses the fork when it is absent — a POSIX shell script is never spawned there.
rem
rem PENDING human security review (both devs) — new fork (SOLUSDEV-331); not covered by any
rem sign-off. See SECURITY_REVIEW.md. Not verified on Windows.
rem
rem POSTURE PARITY, MINUS env -i: cmd.exe cannot scrub the child environment the way ./launch
rem does, so this script only SETS the pins below and never re-exports anything it inherited. The
rem companion's child-env allowlist (solus_companion.supervisor._child_env) is the authoritative
rem scrub on Windows, on top of the MCP SDK's inherited Windows floor. The workspace and the
rem add-on's RPC port and token arrive from the companion by name; this script never reads them.
rem
rem PATH: ./launch pins /usr/bin:/bin. The nearest Windows pin is the system directories only
rem (%SystemRoot%\System32;%SystemRoot%), never the inherited PATH.
rem
rem Same guarantees as ./launch otherwise (../tests/test_launch_entrypoint.py): fixed argv, the
rem interpreter ONLY from SOLUS_MCP_PYTHON (set by the companion after validating the app-data
rem mcp-envs\freecad env), zero network I/O and zero package installation at launch, and a
rem refusal when SOLUS_MCP_WORKSPACE is empty.
setlocal

set "FORK_DIR=%~dp0.."

if "%SOLUS_MCP_PYTHON%"=="" (
  echo launch.cmd: SOLUS_MCP_PYTHON is not set; refusing to launch without an interpreter set up by Solus 1>&2
  exit /b 78
)
for %%I in ("%SOLUS_MCP_PYTHON%") do if /i not "%%~fI"=="%SOLUS_MCP_PYTHON%" (
  echo launch.cmd: SOLUS_MCP_PYTHON must be an absolute path; refusing to launch 1>&2
  exit /b 78
)
if not exist "%SOLUS_MCP_PYTHON%" (
  echo launch.cmd: SOLUS_MCP_PYTHON does not exist; refusing to launch 1>&2
  exit /b 78
)
if exist "%SOLUS_MCP_PYTHON%\*" (
  echo launch.cmd: SOLUS_MCP_PYTHON is a directory; refusing to launch 1>&2
  exit /b 78
)

if "%SOLUS_MCP_WORKSPACE%"=="" (
  echo launch.cmd: SOLUS_MCP_WORKSPACE is not set; refusing to launch without a confined workspace 1>&2
  exit /b 1
)

cd /d "%SOLUS_MCP_WORKSPACE%" || exit /b 1

set "PATH=%SystemRoot%\System32;%SystemRoot%"

"%SOLUS_MCP_PYTHON%" "%FORK_DIR%\solus\server\__main__.py"
