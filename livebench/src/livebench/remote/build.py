"""Reproducible build of the relay agent: one pyz, its sha256, and the installer's stdin."""

import base64
import hashlib
import zipfile
from dataclasses import dataclass
from importlib import resources
from io import BytesIO

_PACKAGE = "livebench.remote.relay"


@dataclass(frozen=True)
class AgentBuild:
    pyz: bytes
    sha256: str
    installer_stdin: bytes


def _source(name: str) -> bytes:
    return resources.files(_PACKAGE).joinpath(name).read_bytes()


def _zip_main(relay_py: bytes) -> bytes:
    # zipapp.create_archive records mtimes; a hand-built member keeps the bytes a pure
    # function of relay.py.
    info = zipfile.ZipInfo("__main__.py", (1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = 0o100644 << 16
    info.create_system = 3
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr(info, relay_py)
    return out.getvalue()


def build_agent() -> AgentBuild:
    pyz = _zip_main(_source("relay.py"))
    sha = hashlib.sha256(pyz).hexdigest()
    payload = base64.b64encode(pyz).decode("ascii")
    script = _source("install.py").decode("utf-8")
    stdin = f"{script.rstrip()}\n\nmain({payload!r}, {sha!r})\n"
    return AgentBuild(pyz=pyz, sha256=sha, installer_stdin=stdin.encode("utf-8"))
