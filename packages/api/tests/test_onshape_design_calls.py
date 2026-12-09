"""The executor's transport seam: counting, and the connector adapter with its own rollback path."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.onshape import ONSHAPE_API_BASE, OnshapeConnector
from solus_api.connectors.onshape_design_calls import ConnectorCalls, CountingCalls


class Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.log: list[tuple[str, str, bool]] = []
        self.fail = fail

    async def get(self, path: str, *, what: str) -> Any:
        self.log.append(("GET", path, False))
        if self.fail:
            raise ConnectorError("api_error", "boom")
        return {"ok": True}

    async def post(self, path: str, body: dict[str, Any], *, what: str, allow_empty: bool) -> Any:
        self.log.append(("POST", path, allow_empty))
        return {}

    async def delete(self, path: str, *, what: str, rollback: bool) -> None:
        self.log.append(("DELETE", path, rollback))


async def test_counting_counts_only_calls_that_succeeded() -> None:
    inner = Recorder()
    counting = CountingCalls(inner)
    await counting.get("/a", what="x")
    await counting.post("/b", {}, what="x", allow_empty=True)
    await counting.delete("/c", what="x", rollback=True)
    assert counting.count == 3
    inner.fail = True
    with pytest.raises(ConnectorError):
        await counting.get("/a", what="x")
    assert counting.count == 3
    assert inner.log[1] == ("POST", "/b", True) and inner.log[2] == ("DELETE", "/c", True)


def _client(seen: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    return httpx.AsyncClient(base_url=ONSHAPE_API_BASE, transport=httpx.MockTransport(handler))


async def test_rollback_deletes_use_the_rollback_connector_when_given() -> None:
    seen: list[httpx.Request] = []
    main = OnshapeConnector(client_id="c", client_secret="s")
    rollback = OnshapeConnector(client_id="c", client_secret="s")
    used: list[str] = []

    calls = ConnectorCalls(main, _client(seen), rollback_connector=rollback)
    for connector, name in ((main, "main"), (rollback, "rollback")):
        original = connector.request

        async def wrapped(*args: Any, _o: Any = original, _n: str = name, **kwargs: Any) -> Any:
            used.append(_n)
            return await _o(*args, **kwargs)

        connector.request = wrapped  # type: ignore[method-assign]
    await calls.delete("/x/features/featureid/F1", what="rollback", rollback=True)
    await calls.delete("/x/features/featureid/F2", what="normal", rollback=False)
    assert used == ["rollback", "main"]
    assert [r.method for r in seen] == ["DELETE", "DELETE"]


async def test_without_a_rollback_connector_deletes_use_the_main_one() -> None:
    seen: list[httpx.Request] = []
    calls = ConnectorCalls(OnshapeConnector(client_id="c", client_secret="s"), _client(seen))
    await calls.delete("/x", what="rollback", rollback=True)
    assert [r.url.path for r in seen] == ["/x"]


async def test_post_allows_an_empty_body_only_when_asked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"")

    client = httpx.AsyncClient(base_url=ONSHAPE_API_BASE, transport=httpx.MockTransport(handler))
    calls = ConnectorCalls(OnshapeConnector(client_id="c", client_secret="s"), client)
    assert await calls.post("/x", {}, what="t", allow_empty=True) == {}
    with pytest.raises(ConnectorError):
        await calls.post("/x", {}, what="t", allow_empty=False)
