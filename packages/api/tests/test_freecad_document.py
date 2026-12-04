"""Document.xml parse happy path and the module's published bounds (SOLUSDEV-331 T6).

Refusals live in test_freecad_document_zip.py.
"""

from __future__ import annotations

from solus_api.connectors import freecad_document as fd
from test_freecad_document_fixture import MOUNT, document_xml, fcstd_bytes


def test_round_trip_reads_every_declared_object() -> None:
    root = fd.parse_document_xml(fd.read_document_xml(fcstd_bytes(document_xml(MOUNT))))
    declared = root.findall("./Objects/Object")
    assert [o.get("name") for o in declared] == [o.name for o in MOUNT]


def test_bounds_are_conservative_and_documented() -> None:
    assert fd.MAX_FCSTD_BYTES == 64 * 1024 * 1024
    assert fd.MAX_DOCUMENT_XML_BYTES <= fd.MAX_FCSTD_BYTES
    assert fd.MAX_COMPRESSION_RATIO >= 50
