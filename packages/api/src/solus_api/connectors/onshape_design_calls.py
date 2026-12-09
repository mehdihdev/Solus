"""The executor's transport seam (docs/api/onshape-design.md section 5).

`DesignCalls` is the three verbs the executor needs. `ConnectorCalls` runs them through an
`OnshapeConnector` (so every call is metered, retried on 429 and error-mapped exactly like the
other Onshape tools). Rollback deletes may go through a second connector whose meter has the
`user` purpose: a rollback must never be refused halfway by the degrade band (ADR-047.9), while
the build's own calls (agent purpose) still are.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from solus_api.connectors.onshape import OnshapeConnector


class DesignCalls(Protocol):
    async def get(self, path: str, *, what: str) -> Any: ...

    async def post(
        self, path: str, body: dict[str, Any], *, what: str, allow_empty: bool
    ) -> Any: ...

    async def delete(self, path: str, *, what: str, rollback: bool) -> None: ...


class ConnectorCalls:
    def __init__(
        self,
        connector: OnshapeConnector,
        client: httpx.AsyncClient,
        *,
        rollback_connector: OnshapeConnector | None = None,
    ) -> None:
        self._connector = connector
        self._client = client
        self._rollback = rollback_connector or connector

    async def get(self, path: str, *, what: str) -> Any:
        return await self._connector.get_json(self._client, path, what=what)

    async def post(
        self, path: str, body: dict[str, Any], *, what: str, allow_empty: bool = False
    ) -> Any:
        return await self._connector.post_json(
            self._client, path, body, what=what, allow_empty=allow_empty
        )

    async def delete(self, path: str, *, what: str, rollback: bool = False) -> None:
        connector = self._rollback if rollback else self._connector
        await connector.request(self._client, "DELETE", path, what=what)


class CountingCalls:
    """Counts the calls that succeeded (Onshape bills only 2xx/3xx), rollback deletes included."""

    def __init__(self, inner: DesignCalls) -> None:
        self._inner = inner
        self.count = 0

    async def get(self, path: str, *, what: str) -> Any:
        result = await self._inner.get(path, what=what)
        self.count += 1
        return result

    async def post(
        self, path: str, body: dict[str, Any], *, what: str, allow_empty: bool = False
    ) -> Any:
        result = await self._inner.post(path, body, what=what, allow_empty=allow_empty)
        self.count += 1
        return result

    async def delete(self, path: str, *, what: str, rollback: bool = False) -> None:
        await self._inner.delete(path, what=what, rollback=rollback)
        self.count += 1
