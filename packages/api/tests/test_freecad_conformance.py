"""The shared connector contract suite against the FreeCAD connector (SOLUSDEV-331 T6)."""

from __future__ import annotations

from solus_api.connectors import assert_connector_contract
from solus_api.connectors.contracts import Credentials, SyncContext
from solus_api.connectors.freecad import FreecadConnector
from test_freecad_document_fixture import MOUNT, document_xml, fcstd_b64


async def test_freecad_connector_passes_the_contract_suite() -> None:
    ctx = SyncContext(
        credentials=Credentials(token="unused"),
        config={"export": fcstd_b64(document_xml(MOUNT))},
    )
    result = await assert_connector_contract(FreecadConnector(), ctx)
    assert result.entities
    assert result.relations


async def test_contract_holds_for_an_empty_document() -> None:
    ctx = SyncContext(
        credentials=Credentials(token="unused"),
        config={"export": fcstd_b64(document_xml([]))},
    )
    result = await assert_connector_contract(FreecadConnector(), ctx)
    assert result.entities == []
