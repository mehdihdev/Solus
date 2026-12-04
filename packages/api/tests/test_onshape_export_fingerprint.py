"""SOLUSDEV-330: an assembly's export key covers only the elements it uses (ADR-038 §3).

A document imported from STEP can hold dozens of assemblies. With one document-wide
assembly fingerprint, a single mate edit in one of them re-keyed every assembly's
export, so one SOL write cost a full document re-export. Each assembly's
fingerprint now covers itself, the sub-assemblies it instances (recursively) and,
when it instances parts, the studio set a Part Studio's own fingerprint covers.
Whatever cannot be proven falls back to the old document-wide key: never under-
invalidate.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
import respx
from conftest import requires_occt as _requires_occt
from fixtures.onshape_sample import (
    PARTS_METADATA,
    STEP_EXPORT,
    TRANSLATION_ACTIVE,
    TRANSLATION_DONE,
    TRANSLATION_STARTED,
)
from solus_api.connectors.contracts import Credentials, SyncContext
from solus_api.connectors.export_common import ErrorRecorder
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.integration_cache import IntegrationCache
from solus_api.connectors.onshape import OnshapeConnector

requires_occt: pytest.MarkDecorator = _requires_occt

DID, WID = "dA", "wA"
PS = "ps1"

_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("microversion", re.compile(r"^/api/v6/documents/d/[^/]+/w/[^/]+/currentmicroversion$")),
    ("elements", re.compile(r"^/api/v6/documents/d/[^/]+/m/[^/]+/elements$")),
    ("definition", re.compile(r"^/api/v6/assemblies/d/[^/]+/m/[^/]+/e/(?P<eid>[^/]+)$")),
    ("translations_start", re.compile(r"^/api/v6/(?:assemblies|partstudios)/d/.+/translations$")),
    ("translations_poll", re.compile(r"^/api/v8/translations/[^/]+$")),
    ("externaldata", re.compile(r"^/api/v6/documents/d/[^/]+/externaldata/[^/]+$")),
    ("parts", re.compile(r"^/api/v6/parts/d/[^/]+/m/[^/]+/e/[^/]+$")),
    ("document", re.compile(r"^/api/v6/documents/[^/]+$")),
)


@dataclass
class FakeDoc:
    """One Onshape document: element kinds and microversions plus each assembly's
    direct instances. `edit(element)` moves that element's and the document's
    microversion, exactly as an Onshape edit does."""

    kinds: dict[str, str]
    instances: dict[str, list[dict[str, Any]]]
    poll_depth: int = 3
    #: element id -> a raw definition body to serve instead of the scripted one.
    raw: dict[str, Any] = field(default_factory=dict)
    failing: set[str] = field(default_factory=set)
    calls: Counter[str] = field(default_factory=Counter)
    exported: list[str] = field(default_factory=list)
    _micros: dict[str, int] = field(default_factory=dict)
    _doc: int = 1
    _polls: Counter[str] = field(default_factory=Counter)
    _seq: int = 0

    def edit(self, element: str) -> None:
        self._micros[element] = self._micros.get(element, 1) + 1
        self._doc += 1

    def micro(self, element: str) -> str:
        return f"m{element}v{self._micros.get(element, 1)}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        for name, pattern in _ROUTES:
            match = pattern.match(request.url.path)
            if match:
                if request.method == "GET" or name == "translations_start":
                    self.calls[name] += 1
                handler: Callable[[httpx.Request, re.Match[str]], httpx.Response] = getattr(
                    self, f"_{name}"
                )
                return handler(request, match)
        raise AssertionError(f"unrouted {request.method} {request.url.path}")

    def _microversion(self, _r: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        return httpx.Response(200, json={"microversion": f"doc{self._doc}"})

    def _document(self, _r: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        return httpx.Response(200, json={"id": DID, "defaultWorkspace": {"id": WID}})

    def _elements(self, _r: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        rows = [
            {"id": e, "name": e, "elementType": k, "microversionId": self.micro(e)}
            for e, k in self.kinds.items()
        ]
        return httpx.Response(200, json=rows)

    def _definition(self, _r: httpx.Request, match: re.Match[str]) -> httpx.Response:
        element = match["eid"]
        if element in self.failing:
            return httpx.Response(500, json={"message": "boom"})
        if element in self.raw:
            return httpx.Response(200, json=self.raw[element])
        return httpx.Response(200, json={"rootAssembly": {"instances": self.instances[element]}})

    def _translations_start(self, request: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        self.exported.append(request.url.path.split("/e/")[1].split("/")[0])
        self._seq += 1
        return httpx.Response(200, json={**TRANSLATION_STARTED, "id": f"tr{self._seq}"})

    def _translations_poll(self, request: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        self._polls[request.url.path] += 1
        done = self._polls[request.url.path] > self.poll_depth
        return httpx.Response(200, json=TRANSLATION_DONE if done else TRANSLATION_ACTIVE)

    def _externaldata(self, _r: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        return httpx.Response(200, text=STEP_EXPORT)

    def _parts(self, _r: httpx.Request, _m: re.Match[str]) -> httpx.Response:
        return httpx.Response(200, json=PARTS_METADATA)


def part(element: str = PS, document: str = DID) -> dict[str, Any]:
    return {"type": "Part", "documentId": document, "elementId": element, "partId": "JHD"}


def sub(element: str, document: str = DID) -> dict[str, Any]:
    return {"type": "Assembly", "documentId": document, "elementId": element}


def small_doc() -> FakeDoc:
    """top -> {sub, part}, sub -> {part}, other -> {part}, empty -> {}."""
    return FakeDoc(
        kinds={
            PS: "PARTSTUDIO",
            "top": "ASSEMBLY",
            "sub": "ASSEMBLY",
            "other": "ASSEMBLY",
            "empty": "ASSEMBLY",
            "blb": "BLOB",
        },
        instances={"top": [sub("sub"), part()], "sub": [part()], "other": [part()], "empty": []},
    )


@pytest.fixture
async def router() -> AsyncIterator[respx.Router]:
    async with respx.mock(assert_all_called=False) as mocked:
        yield mocked


def _connector(cache: IntegrationCache | None) -> OnshapeConnector:
    return OnshapeConnector(
        client_id="cid", client_secret="sec", poll_interval=0.0, cache=cache, account_ref="acct"
    )


def _ctx(cursor: dict[str, Any] | None = None) -> SyncContext:
    return SyncContext(
        credentials=Credentials(token="at"),
        config={"documents": [DID]},
        cursor={"workspaces": {DID: WID}, **(cursor or {})},
    )


async def _keys(
    connector: OnshapeConnector, doc: FakeDoc, router: respx.Router
) -> dict[str, tuple[str | None, str | None]]:
    router.route().mock(side_effect=doc)
    async with connector.http(Credentials(token="at")) as client:
        plans = await connector._plan(client, _ctx(), ErrorRecorder())
    return {t.element_id: (t.revision, t.fingerprint) for p in plans for t in p.targets}


def _changed(
    before: dict[str, tuple[str | None, str | None]],
    after: dict[str, tuple[str | None, str | None]],
) -> set[str]:
    return {element for element in before if before[element] != after[element]}


@pytest.fixture
def cache() -> IntegrationCache:
    return IntegrationCache(InMemoryCacheStore())


async def test_a_sub_assembly_edit_rekeys_its_parents_only(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    before = await _keys(connector, doc, router)
    doc.edit("sub")
    assert _changed(before, await _keys(connector, doc, router)) == {"sub", "top"}


async def test_a_part_studio_edit_rekeys_only_assemblies_that_use_a_studio(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    before = await _keys(connector, doc, router)
    doc.edit(PS)
    # A Part Studio may derive from any studio (invisible without its features), so
    # an assembly that instances parts keeps the whole studio set: `empty` alone
    # uses no studio and keeps its key.
    assert _changed(before, await _keys(connector, doc, router)) == {PS, "top", "sub", "other"}


async def test_a_studio_side_edit_still_rekeys_every_part_user(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    before = await _keys(connector, doc, router)
    doc.edit("blb")  # imported geometry a Part Studio may consume
    assert _changed(before, await _keys(connector, doc, router)) == {PS, "top", "sub", "other"}


async def test_a_mate_edit_in_one_assembly_rekeys_only_that_assembly(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    before = await _keys(connector, doc, router)
    doc.edit("top")
    assert _changed(before, await _keys(connector, doc, router)) == {"top"}


async def test_the_dependency_read_is_cached_per_element_microversion(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    await _keys(connector, doc, router)
    assert doc.calls["definition"] == 4  # each assembly once, on first sight
    doc.calls.clear()
    await _keys(connector, doc, _fresh_router(router))
    assert doc.calls["definition"] == 0
    doc.edit("top")
    await _keys(connector, doc, _fresh_router(router))
    assert doc.calls["definition"] == 1  # only the assembly that changed


def _fresh_router(router: respx.Router) -> respx.Router:
    router.routes.clear()
    return router


@pytest.mark.parametrize(
    "raw",
    [
        {"rootAssembly": {"instances": [sub("sub", document="dOther")]}},  # cross-document
        {"rootAssembly": {"instances": [{"type": "Part", "documentId": DID}]}},  # no element
        {"rootAssembly": {"instances": [{**part(), "type": "Mystery"}]}},  # unknown kind
        {"rootAssembly": {"instances": [part("ghost")]}},  # not in the listing
        {"rootAssembly": {"instances": [part("bad/../id")]}},  # unsafe id
        {"rootAssembly": {}},  # no instances
        ["not", "a", "definition"],  # malformed body
    ],
)
async def test_unknown_dependencies_fall_back_to_the_document_key(
    router: respx.Router, cache: IntegrationCache, raw: Any
) -> None:
    doc, connector = small_doc(), _connector(cache)
    doc.raw["other"] = raw
    narrowed = await _keys(connector, doc, router)
    whole = await _keys(_connector(None), doc, _fresh_router(router))
    assert narrowed["other"] == whole["other"]
    doc.edit("sub")  # unrelated to `other`, but it cannot prove that
    after = await _keys(connector, doc, _fresh_router(router))
    assert "other" in _changed(narrowed, after)


async def test_a_fallback_in_a_sub_assembly_falls_back_its_parents(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    doc.raw["sub"] = {"rootAssembly": {"instances": [part(document="dOther")]}}
    narrowed = await _keys(connector, doc, router)
    whole = await _keys(_connector(None), doc, _fresh_router(router))
    assert narrowed["top"] == whole["top"]
    assert narrowed["other"] != whole["other"]


async def test_a_failed_definition_read_falls_back_and_is_not_cached(
    router: respx.Router, cache: IntegrationCache
) -> None:
    doc, connector = small_doc(), _connector(cache)
    doc.failing.add("other")
    narrowed = await _keys(connector, doc, router)
    whole = await _keys(_connector(None), doc, _fresh_router(router))
    assert narrowed["other"] == whole["other"]
    doc.failing.clear()
    doc.calls.clear()
    healed = await _keys(connector, doc, _fresh_router(router))
    assert doc.calls["definition"] == 1  # retried, never pinned as a fallback
    assert healed["other"] != whole["other"]


async def test_without_a_cache_no_definition_is_read(router: respx.Router) -> None:
    doc = small_doc()
    keys = await _keys(_connector(None), doc, router)
    assert doc.calls["definition"] == 0
    assert len({keys[a][1] for a in ("top", "sub", "other", "empty")}) == 1


# ---------------------------------------------------------------- measurement


def imported_assembly(subassemblies: int = 71) -> FakeDoc:
    """The SO101 shape: one Part Studio, a top assembly over N sub-assemblies."""
    subs = [f"as{i:02d}" for i in range(subassemblies)]
    return FakeDoc(
        kinds={PS: "PARTSTUDIO", "top": "ASSEMBLY", **dict.fromkeys(subs, "ASSEMBLY")},
        instances={"top": [sub(s) for s in subs], **{s: [part()] for s in subs}},
    )


async def _mate_edit_cost(router: respx.Router, *, narrow: bool) -> tuple[int, Counter[str]]:
    doc, connector = imported_assembly(), _connector(IntegrationCache(InMemoryCacheStore()))
    if not narrow:

        async def whole(*_a: Any, **_k: Any) -> None:
            return None

        connector._narrow_assembly_print = whole  # type: ignore[method-assign]
    router.route().mock(side_effect=doc)
    first = await connector.sync(_ctx())
    doc.edit("top")  # one SOL mate or move in the top assembly
    doc.calls.clear()
    doc.exported.clear()
    await connector.sync(_ctx(first.cursor))
    return len(doc.exported), Counter(doc.calls)


@requires_occt
async def test_one_mate_edit_in_a_72_assembly_document(
    router: respx.Router, capsys: pytest.CaptureFixture[str]
) -> None:
    before_exports, before = await _mate_edit_cost(router, narrow=False)
    after_exports, after = await _mate_edit_cost(_fresh_router(router), narrow=True)
    with capsys.disabled():
        print(
            f"\nmate edit, 72 assemblies: before {before.total()} calls ({before_exports} "
            f"exports) {dict(before)}\n                          after  {after.total()} "
            f"calls ({after_exports} exports) {dict(after)}"
        )
    assert before_exports == 72
    assert after_exports == 1
    assert after.total() < before.total() / 20
