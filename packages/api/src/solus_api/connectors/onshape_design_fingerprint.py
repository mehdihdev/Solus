"""The microversion fingerprint (docs/api/onshape-design.md section 7, ADR-047.6).

The full SHA-256 (four 16-hex chunks) of canonical JSON
`{"v":1,"d":<document>,"w":<workspace>,"e":<element>,"a":<assembly or null>,"m":<microversion>}`.
It is the stale guard and the `document.fingerprint` shown on the card. Canonical JSON and the
chunked digest format are the contract's (`solus_contracts.design.fingerprint`).
"""

from __future__ import annotations

import hashlib
from typing import Final

from solus_contracts.design.fingerprint import canonical_json, format_digest

FINGERPRINT_VERSION: Final = 1


def _text(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what} must be a string")
    return value


def microversion_fingerprint(
    *,
    document_id: str,
    workspace_id: str,
    element_id: str,
    assembly_id: str | None,
    microversion: str,
) -> str:
    state = {
        "v": FINGERPRINT_VERSION,
        "d": _text(document_id, "document_id"),
        "w": _text(workspace_id, "workspace_id"),
        "e": _text(element_id, "element_id"),
        "a": None if assembly_id is None else _text(assembly_id, "assembly_id"),
        "m": _text(microversion, "microversion"),
    }
    return format_digest(hashlib.sha256(canonical_json(state).encode("utf-8")).hexdigest())
