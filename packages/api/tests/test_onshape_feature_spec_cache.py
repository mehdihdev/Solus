"""Feature specs are reusable only at a freshly observed immutable revision."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.integration_cache import IntegrationCache
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.onshape_add_feature import add_feature, preview_add_feature
from solus_api.connectors.onshape_confirmation import PreviewBinding
from solus_api.connectors.onshape_ops import _get_feature_specs, _parameter_specs_by_id


@pytest.fixture(autouse=True)
def _fresh_oversized_memo() -> Iterator[None]:
    """The oversized-spec memo is process-wide; no test may see another's table."""
    from solus_api.connectors import onshape_read_cache

    onshape_read_cache._OVERSIZED.clear()
    yield
    onshape_read_cache._OVERSIZED.clear()


SPECS = {"featureSpecs": [{"featureType": "extrude", "parameters": []}]}
ARGS = {
    "document_id": "doc",
    "workspace_id": "workspace",
    "element_id": "element",
    "feature_type": "extrude",
    "name": "Feature",
    "parameters": {},
}


def connector(account: str = "account", cache: IntegrationCache | None = None) -> OnshapeConnector:
    return OnshapeConnector(
        client_id="id",
        client_secret="secret",
        account_ref=account,
        cache=cache or IntegrationCache(InMemoryCacheStore()),
    )


async def fetch(
    subject: OnshapeConnector,
    client: httpx.AsyncClient,
    revision: str = "rev1",
    collection: str = "partstudios",
) -> Any:
    return await subject.immutable_feature_specs(
        client,
        document_id="doc",
        element_id="element",
        microversion_id=revision,
        collection=collection,
    )


async def test_spec_cache_isolates_account_revision_collection_and_mutable_result() -> None:
    cache = IntegrationCache(InMemoryCacheStore())
    first, other = connector(cache=cache), connector("other", cache)
    read = AsyncMock(return_value=SPECS)
    first.get_json = other.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        result = await fetch(first, client)
        result["featureSpecs"].clear()
        assert await fetch(first, client) == SPECS
        await fetch(first, client, "rev2")
        await fetch(first, client, collection="assemblies")
        await fetch(other, client)
    assert read.await_count == 4
    assert all("/m/" in call.args[1] for call in read.await_args_list)


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"featureSpecs": None},
        {"featureSpecs": [None]},
        {"featureSpecs": [], "errorEnum": "BAD"},
        {"featureSpecs": [], "incomplete": True},
        {"featureSpecs": [], "libraryVersion": "bad"},
        {"featureSpecs": [{"featureType": "x", "parameters": None}]},
        {"featureSpecs": [{"featureType": "x", "value": float("nan")}]},
    ],
)
async def test_malformed_specs_never_become_a_sticky_cache_entry(body: Any) -> None:
    subject = connector()
    read = AsyncMock(side_effect=[body, SPECS])
    subject.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConnectorError):
            await fetch(subject, client)
        assert await fetch(subject, client) == SPECS
    assert read.await_count == 2


def _big_specs(size: int) -> dict[str, Any]:
    """A VALID spec table padded to about `size` bytes, like a large imported STEP's."""
    pad = "x" * 1000
    count = size // 1050
    return {
        "featureSpecs": [
            {"featureType": f"f{i}", "featureTypeName": pad, "parameters": []} for i in range(count)
        ]
    }


async def test_a_large_valid_spec_table_is_used_without_caching() -> None:
    """SOLUSDEV-330: a real imported-STEP Part Studio returned a 9.57 MB spec table.
    The 8 MiB acquisition bound refused it as 'invalid values', which broke every
    spec-verified write on that document. A valid table above the shared cache's
    8 MiB storage ceiling is returned and kept in a bounded in-process memo."""
    big = _big_specs(10 * 1024 * 1024)
    subject = connector()
    read = AsyncMock(return_value=big)
    subject.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        assert await fetch(subject, client) == big
        assert await fetch(subject, client) == big
    # Above the shared cache's 8 MiB ceiling, a small in-process memo keeps the
    # immutable table, so decide's locked preview reuses park time's download.
    assert read.await_count == 1


async def test_an_oversized_spec_table_fails_with_a_size_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Above the acquisition ceiling the error names the size, never malformed data
    (onshape-development.md, large immutable payloads)."""
    import solus_api.connectors.onshape_read_cache as read_cache

    monkeypatch.setattr(read_cache, "_MAX_SPEC_BYTES", 50_000)
    subject = connector()
    subject.get_json = AsyncMock(return_value=_big_specs(200_000))  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConnectorError) as caught:
            await fetch(subject, client)
    assert "too large" in caught.value.message
    assert "invalid" not in caught.value.message


@pytest.mark.parametrize("operation", [_get_feature_specs, preview_add_feature])
async def test_standalone_operations_refresh_tree_but_reuse_revision_specs(operation: Any) -> None:
    subject = connector()
    paths: list[str] = []
    revision = "rev1"

    async def read(client: httpx.AsyncClient, path: str, **kwargs: Any) -> Any:
        paths.append(path)
        if path.endswith("/features"):
            return {
                "features": [],
                "sourceMicroversion": revision,
                "serializationVersion": "1",
                "libraryVersion": 1,
            }
        if "/parts/" in path:
            return []
        return SPECS

    subject.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        await operation(subject, client, ARGS)
        await operation(subject, client, ARGS)
        revision = "rev2"
        await operation(subject, client, ARGS)
    assert sum(path.endswith("/features") for path in paths) == 3
    assert [path for path in paths if path.endswith("/featurespecs")] == [
        "/api/v6/partstudios/d/doc/m/rev1/e/element/featurespecs",
        "/api/v6/partstudios/d/doc/m/rev2/e/element/featurespecs",
    ]


@pytest.mark.parametrize(
    "module_name", ["test_onshape_sketch", "test_onshape_cut", "test_onshape_mates"]
)
async def test_geometry_preview_calls_shared_revision_spec_reader(
    module_name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    fixture = importlib.import_module(module_name)
    subject = connector()
    reader = AsyncMock(return_value=fixture.specs())
    subject.immutable_feature_specs = reader  # type: ignore[method-assign]

    async def read(client: httpx.AsyncClient, path: str, **kwargs: Any) -> Any:
        if path.endswith("/features"):
            return fixture.tree()
        if path.endswith("/bodydetails"):
            return fixture.geometry()
        if "/parts/" in path:
            return [{"partId": "part1", "name": "Bracket"}]
        if module_name == "test_onshape_mates":
            return fixture.fastened_frames()
        return fixture.assembly()

    subject.get_json = read  # type: ignore[method-assign]
    if module_name == "test_onshape_mates":
        operation, args = fixture.MATE_OPERATIONS[1], fixture.ARGS[1]
    elif module_name == "test_onshape_cut":
        operation, args = fixture.CUT_OPERATIONS[0], fixture.ARGS
    else:
        operation, args = fixture.SKETCH_OPERATIONS[0], fixture.ARGS
    async with httpx.AsyncClient() as client:
        await operation.preview(subject, client, args)
    reader.assert_awaited_once()
    assert reader.await_args is not None
    assert reader.await_args.kwargs["microversion_id"] == "before"
    assert reader.await_args.kwargs["collection"] == (
        "assemblies" if module_name == "test_onshape_mates" else "partstudios"
    )


@pytest.mark.parametrize(
    "body",
    [
        {"featureSpecs": [], "isComplete": False},
        {"featureSpecs": [{"featureType": "extrude", "parameters": [{}]}]},
        {"featureSpecs": [{"featureType": "extrude", "parameters": [], "parameterIdToSpec": {}}]},
    ],
)
async def test_partial_or_ambiguous_parameter_table_is_refused_before_cache(body: Any) -> None:
    subject = connector()
    read = AsyncMock(side_effect=[body, SPECS])
    subject.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConnectorError):
            await fetch(subject, client)
        assert await fetch(subject, client) == SPECS
    assert read.await_count == 2


async def test_generic_add_reads_fresh_tree_before_shared_specs_and_verifies_write() -> None:
    subject = connector()
    feature = {
        "featureId": "created",
        "featureType": "extrude",
        "name": "Feature",
        "parameters": [],
    }
    before = {
        "features": [],
        "sourceMicroversion": "before",
        "serializationVersion": "1",
        "libraryVersion": 1,
    }
    after = {**before, "features": [feature], "featureStates": {"created": {"featureStatus": "OK"}}}
    order: list[str] = []
    # Preview, then the approved write's own fresh observation, then the readback.
    trees = iter([before, before, after])

    async def tree_read(client: httpx.AsyncClient, path: str, **kwargs: Any) -> Any:
        if "/parts/" in path:
            return []
        order.append("tree")
        return next(trees)

    async def spec_read(*args: Any, **kwargs: Any) -> Any:
        order.append("specs")
        assert kwargs["microversion_id"] == "before"
        return SPECS

    subject.get_json = tree_read  # type: ignore[method-assign]
    subject.immutable_feature_specs = spec_read  # type: ignore[method-assign]
    subject.post_json = AsyncMock(return_value={"feature": feature})  # type: ignore[method-assign]
    binding = PreviewBinding()
    async with httpx.AsyncClient() as client:
        binding.remember(ARGS, await preview_add_feature(subject, client, ARGS))
        assert order == ["tree", "specs"]
        order.clear()
        with binding.execution(ARGS):
            result = await add_feature(subject, client, ARGS)
    assert result["healthy"] is True
    assert order == ["tree", "specs", "tree"]
    subject.post_json.assert_awaited_once()


async def test_vendor_variants_cache_without_weakening_selected_write() -> None:
    from solus_api.connectors.onshape_mates import _spec
    from test_onshape_mates import specs as mate_specs

    # Minimal vendor-shaped replace visibility variants; no customer CAD or generated IDs.
    variants = [
        {
            "parameterId": "replacingPart",
            "btType": "BTParameterSpecReferencePartStudio-1256",
            "visibilityCondition": {"btType": "BTParameterVisibilityCondition-177"},
        },
        {
            "parameterId": "replacingPart",
            "btType": "BTParameterSpecReferenceWithConfiguration-2950",
            "visibilityCondition": None,
        },
    ]
    unrelated = {"featureType": "replace", "parameters": variants}
    library = mate_specs()
    library["featureSpecs"].append(unrelated)
    subject = connector()
    reader = AsyncMock(return_value=library)
    subject.get_json = reader  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        first = await fetch(subject, client, collection="assemblies")
        second = await fetch(subject, client, collection="assemblies")
    assert first == second == library
    assert first["featureSpecs"][-1]["parameters"] == variants
    assert _spec(second, "mate")
    reader.assert_awaited_once()
    with pytest.raises(ConnectorError, match="parameter identities"):
        _parameter_specs_by_id(second["featureSpecs"][-1])


async def test_an_oversized_spec_body_is_refused_before_it_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review M3 (partial): the byte size is checked on the raw body, so an
    oversized table never costs a JSON parse and its copies."""
    import solus_api.connectors.onshape_read_cache as read_cache

    monkeypatch.setattr(read_cache, "_MAX_SPEC_BYTES", 1_000)
    big = httpx.Response(200, content=b'{"featureSpecs": []}' + b" " * 5_000)
    parsed = AsyncMock()
    monkeypatch.setattr(httpx.Response, "json", parsed)
    subject = OnshapeConnector(client_id="id", client_secret="secret")
    subject.request = AsyncMock(return_value=big)  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        with pytest.raises(ConnectorError) as caught:
            await fetch(subject, client)
    assert "too large" in caught.value.message
    parsed.assert_not_called()


async def test_a_timed_out_preview_still_completes_the_spec_download() -> None:
    """Live run: a cold 9.57 MB spec read made the sketch preview hit its locked
    10 s bound, and the cancelled download was thrown away, so every retry was
    cold again. The immutable download is shielded: the caller's timeout cancels
    the wait, not the fetch, and the retry is served from the memo."""
    import asyncio

    big = _big_specs(10 * 1024 * 1024)
    release = asyncio.Event()

    async def slow(*_: Any, **__: Any) -> Any:
        await release.wait()
        return big

    subject = connector()
    read = AsyncMock(side_effect=slow)
    subject.get_json = read  # type: ignore[method-assign]
    async with httpx.AsyncClient() as client:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await fetch(subject, client)
        release.set()
        assert await fetch(subject, client) == big
    assert read.await_count == 1, "the retry reuses the shielded download"
