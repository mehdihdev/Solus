"""The CAD connector's stored export, read from the integration cache alone (SOLUSDEV-330 P8).

The connector contract's Edit 9 capability `stored_export`: the STEP text of a node's element
at the export revision its attrs record (`export_revision`, `export_fingerprint`, written by
`OnshapeConnector._ingest` beside `document_id` and `element_id`). It recomputes the key
`_payload_key("export", ...)` caches the export under and reads it once. It builds no HTTP
client, reads no credential and makes no call: a miss is None, never a fetch.

Attrs come from a synced CAD document and are untrusted: each is validated before it becomes
part of a cache key, and anything malformed reads as absent.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any, Final

from solus_api.connectors.contracts import Connector
from solus_api.connectors.integration_cache import IntegrationCache

logger = logging.getLogger(__name__)

#: A document id, an element id or an export revision: the twin's id rule
#: (`livebench/twin/twin_types.TWIN_ID_PATTERN`, asserted equal by the test).
_OTE_REVISION_RE: Final = re.compile(r"^[A-Za-z0-9]{1,64}$")
#: The dependency fingerprint (a sha256 hex digest, or the document-keyed marker).
_OTE_FINGERPRINT_RE: Final = re.compile(r"^[\x20-\x7e]{1,128}$")
_OTE_EXPORT_KIND: Final = "revision-v3-export"
_OTE_ID_ATTRS: Final = ("document_id", "element_id", "export_revision")


def _ote_text(attrs: Mapping[str, Any], name: str, rule: re.Pattern[str]) -> str | None:
    value = attrs.get(name)
    return value if isinstance(value, str) and rule.fullmatch(value) else None


def _ote_key_parts(attrs: Mapping[str, Any]) -> tuple[str, str, str, str] | None:
    """`(document_id, element_id, export_revision, export_fingerprint)`, or None."""
    ids = [_ote_text(attrs, name, _OTE_REVISION_RE) for name in _OTE_ID_ATTRS]
    fingerprint = _ote_text(attrs, "export_fingerprint", _OTE_FINGERPRINT_RE)
    document_id, element_id, revision = ids
    if document_id is None or element_id is None or revision is None or fingerprint is None:
        return None
    return document_id, element_id, revision, fingerprint


def _ote_export_text(entry: Any) -> str | None:
    """The STEP text inside a cache envelope (`IntegrationCache.fetch` stores
    `{value, fetched_at, fetched_ts}`), or None for any other shape."""
    value = entry.get("value") if isinstance(entry, dict) else None
    return value if isinstance(value, str) and value else None


async def read_stored_export(
    connector: Connector,
    cache: IntegrationCache | None,
    account_ref: str,
    attrs: Mapping[str, Any],
) -> str | None:
    """The STEP text of this node's element at its export revision, from the integration cache
    only. Builds no HTTP client and reads no credential; None when any attr is missing or
    malformed, when no cache is attached, or when the entry is gone or not a str."""
    parts = _ote_key_parts(attrs)
    if cache is None or not account_ref or parts is None:
        logger.info("stored export unavailable: %s", "no cache" if parts else "attrs invalid")
        return None
    document_id, element_id, revision, fingerprint = parts
    key = IntegrationCache.payload_key(
        connector.provider,
        account_ref,
        document_id,
        revision,
        _OTE_EXPORT_KIND,
        element_id,
        fingerprint,
    )
    text = _ote_export_text(await cache.get(key))
    if text is None:
        logger.info("stored export missed: element %s at %s", element_id, revision)
    return text
