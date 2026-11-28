"""SOLUSDEV-330 P8-03: the CAD connector's export provenance attrs and its stored-export hook.

Every node of an element records the two key parts its STEP export was cached under
(`export_revision`, `export_fingerprint`), so the twin can read the export back from the
integration cache alone: no HTTP client, no credential, zero calls (connector contract,
Edit 9). Everything runs against the recorded fixture upstream; nothing reaches a CAD
service.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any, NoReturn

import httpx
import pytest
import respx
from fixtures.onshape_fake import FakeOnshape
from fixtures.onshape_sample import CURRENT_MICROVERSION, ELEMENT_LIST
from solus_api.connectors.contracts import Connector, Credentials, EntityOut, SyncContext
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.integration_cache import IntegrationCache
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_twin_export import _OTE_REVISION_RE
from solus_api.connectors.runtime import CONNECTOR_BLOCKED_ATTR_KEYS, SOLUS_OWNED_ATTR_KEYS
from solus_api.livebench.twin.twin_types import TWIN_ID_PATTERN
from solus_api.models import Source, SourceStatus, SourceType
from solus_api.services.connections import account_ref_for

DOC = "5f8a1b2c3d4e5f6a7b8c9d0e"
VERSION = str(CURRENT_MICROVERSION["microversion"])
ELEMENTS = tuple(str(row["id"]) for row in ELEMENT_LIST)
EXPORT_ATTRS = ("export_revision", "export_fingerprint")


class _ToteMicroversionFake(FakeOnshape):
    """The fixture upstream with a listing that carries element microversions."""

    def _elements(self, request: httpx.Request) -> httpx.Response:
        rows = [{**row, "microversionId": f"m{row['id']}v1"} for row in ELEMENT_LIST]
        return httpx.Response(200, json=rows)


class _ToteClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _tote_source() -> Source:
    return Source(
        id=uuid.UUID(int=7),
        project_id=uuid.UUID(int=1),
        team_id=uuid.UUID(int=2),
        type=SourceType.ONSHAPE,
        name="cad",
        status=SourceStatus.CONNECTED,
        config={"documents": [DOC]},
        account_external_id=None,
    )


def _tote_connector(cache: IntegrationCache | None, account_ref: str) -> OnshapeConnector:
    return OnshapeConnector(
        client_id="id",
        client_secret="secret",
        cache=cache,
        account_ref=account_ref,
        poll_interval=0,
    )


def _tote_fake(micro: bool) -> FakeOnshape:
    return _ToteMicroversionFake(poll_depth=0) if micro else FakeOnshape(poll_depth=0)


async def _tote_sync(subject: OnshapeConnector, micro: bool) -> list[EntityOut]:
    fake = _tote_fake(micro)
    ctx = SyncContext(credentials=Credentials(token="access"), config={"documents": [DOC]})
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        result = await subject.sync(ctx)
    assert fake.unhandled == []
    return list(result.entities)


def _tote_nodes(entities: list[EntityOut], element_id: str) -> list[EntityOut]:
    return [e for e in entities if e.properties.get("element_id") == element_id]


async def _tote_synced(
    micro: bool = True, cache: IntegrationCache | None = None
) -> tuple[IntegrationCache, str, list[EntityOut]]:
    held = cache or IntegrationCache(InMemoryCacheStore())
    account = account_ref_for(_tote_source())
    entities = await _tote_sync(_tote_connector(held, account), micro)
    return held, account, entities


def _tote_export_key(account: str, attrs: dict[str, Any]) -> str:
    """The key `_ingest` caches the export under, from the connector's own spelling."""
    subject = _tote_connector(IntegrationCache(InMemoryCacheStore()), account)
    return subject._payload_key(
        "export",
        attrs["document_id"],
        attrs["export_revision"],
        attrs["element_id"],
        attrs["export_fingerprint"],
    )


def _tote_refuse(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise AssertionError("the stored export built a client or read a credential")


@pytest.mark.parametrize("micro", [True, False], ids=["element-microversions", "document-only"])
async def test_sync_writes_the_export_key_parts_on_every_node_of_the_element(micro: bool) -> None:
    cache, account, entities = await _tote_synced(micro)
    for element_id in ELEMENTS:
        nodes = _tote_nodes(entities, element_id)
        assert nodes, element_id
        parts = {
            (n.properties["export_revision"], n.properties["export_fingerprint"]) for n in nodes
        }
        assert len(parts) == 1
        revision, fingerprint = parts.pop()
        if micro:
            assert revision == f"m{element_id}v1"
            assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
        else:
            assert (revision, fingerprint) == (VERSION, "doc")
        entry = await cache.get(_tote_export_key(account, dict(nodes[0].properties)))
        assert isinstance(entry, dict) and isinstance(entry["value"], str) and entry["value"]


async def test_stored_export_reads_the_cache_with_no_call_and_no_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache, account, entities = await _tote_synced()
    monkeypatch.setattr(OnshapeConnector, "http", staticmethod(_tote_refuse))
    monkeypatch.setattr(OnshapeConnector, "_token_request", _tote_refuse)
    reader = _tote_connector(None, "")  # holds no cache and no account of its own
    hook = getattr(reader, "stored_export", None)
    assert hook is not None
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(599))
        for element_id in ELEMENTS:
            attrs = dict(_tote_nodes(entities, element_id)[0].properties)
            entry = await cache.get(_tote_export_key(account, attrs))
            assert isinstance(entry, dict)
            assert await hook(cache, account, attrs) == entry["value"]
    assert len(router.calls) == 0


def test_the_hook_is_duck_typed_never_on_the_connector_abc() -> None:
    assert not hasattr(Connector, "stored_export")
    assert callable(getattr(OnshapeConnector, "stored_export", None))


def test_the_revision_rule_is_the_twin_id_pattern() -> None:
    assert _OTE_REVISION_RE.pattern == TWIN_ID_PATTERN


@pytest.mark.parametrize(
    ("attr", "value"),
    [
        ("export_revision", None),
        ("export_revision", "a" * 65),
        ("export_revision", "../x"),
        ("export_revision", 12),
        ("export_revision", ""),
        ("export_fingerprint", None),
        ("export_fingerprint", "f" * 129),
        ("export_fingerprint", "\x00doc"),
        ("export_fingerprint", 7),
        ("document_id", None),
        ("document_id", "../x"),
        ("document_id", "a" * 65),
        ("element_id", None),
        ("element_id", "../x"),
        ("element_id", ["e1"]),
    ],
)
async def test_a_missing_or_malformed_attr_reads_no_export(attr: str, value: Any) -> None:
    cache, account, entities = await _tote_synced()
    attrs = dict(_tote_nodes(entities, ELEMENTS[0])[0].properties)
    if value is None:
        attrs.pop(attr)
    else:
        attrs[attr] = value
    assert (
        await OnshapeConnector.stored_export(_tote_connector(None, ""), cache, account, attrs)
        is None
    )


async def test_no_cache_or_no_account_reads_no_export() -> None:
    cache, account, entities = await _tote_synced()
    attrs = dict(_tote_nodes(entities, ELEMENTS[0])[0].properties)
    reader = _tote_connector(None, "")
    assert await reader.stored_export(None, account, attrs) is None
    assert await reader.stored_export(cache, "", attrs) is None
    assert await reader.stored_export(cache, "another-account", attrs) is None


async def test_an_expired_entry_reads_no_export() -> None:
    clock = _ToteClock()
    cache = IntegrationCache(InMemoryCacheStore(clock=clock))
    _, account, entities = await _tote_synced(cache=cache)
    attrs = dict(_tote_nodes(entities, ELEMENTS[0])[0].properties)
    reader = _tote_connector(None, "")
    assert await reader.stored_export(cache, account, attrs) is not None
    clock.now += cache.payload_ttl_seconds + 1
    assert await reader.stored_export(cache, account, attrs) is None


@pytest.mark.parametrize("value", [None, 5, {"step": "text"}], ids=["none", "int", "dict"])
async def test_a_non_str_cached_value_reads_no_export(value: Any) -> None:
    cache, account, entities = await _tote_synced()
    attrs = dict(_tote_nodes(entities, ELEMENTS[0])[0].properties)
    stamp = datetime.now(UTC).isoformat()
    envelope = {"value": value, "fetched_at": stamp, "fetched_ts": 0}
    assert await cache.put(_tote_export_key(account, attrs), envelope, 60)
    assert await _tote_connector(None, "").stored_export(cache, account, attrs) is None


async def test_a_bare_cached_string_is_not_an_export_envelope() -> None:
    cache, account, entities = await _tote_synced()
    attrs = dict(_tote_nodes(entities, ELEMENTS[0])[0].properties)
    assert await cache.put(_tote_export_key(account, attrs), "ISO-10303-21;", 60)
    assert await _tote_connector(None, "").stored_export(cache, account, attrs) is None


@pytest.mark.parametrize("micro", [True, False], ids=["element-microversions", "document-only"])
async def test_a_second_sync_of_an_unchanged_document_keeps_both_attrs(micro: bool) -> None:
    cache, account, first = await _tote_synced(micro)
    second = await _tote_sync(_tote_connector(cache, account), micro)

    def _parts(entities: list[EntityOut]) -> dict[str, tuple[Any, Any]]:
        return {
            e.source_key: (e.properties["export_revision"], e.properties["export_fingerprint"])
            for e in entities
            if "element_id" in e.properties
        }

    assert _parts(first) and _parts(first) == _parts(second)


def test_the_attrs_enter_no_allowlist() -> None:
    assert not set(EXPORT_ATTRS) & set(SOLUS_OWNED_ATTR_KEYS)
    assert not set(EXPORT_ATTRS) & set(CONNECTOR_BLOCKED_ATTR_KEYS)
