"""`.FCStd` zip reader and Document.xml parser refusals (SOLUSDEV-331 T6).

An `.FCStd` is untrusted: the reader opens the zip in memory, reads only `Document.xml`, and
refuses anything that could amplify, escape, or reach outside (CLAUDE.md section 7).
"""

from __future__ import annotations

import io
import struct
import warnings
import zipfile

import pytest
from solus_api.connectors import freecad_document as fd
from solus_api.connectors.freecad_document import (
    FreecadDocumentError,
    parse_document_xml,
    read_document_xml,
)
from test_freecad_document_fixture import MOUNT, document_xml, fcstd_bytes


def _zip(members: dict[str, bytes | str], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def test_reads_document_xml_only() -> None:
    xml = document_xml(MOUNT)
    data = fcstd_bytes(xml, {"PartShape.brp": b"\x00" * 1024})
    assert read_document_xml(data) == xml


def test_ignores_other_members_without_decompressing_them() -> None:
    # A bomb parked in an UNREAD member must not matter: only Document.xml is ever opened.
    bomb = b"\x00" * (fd.MAX_DOCUMENT_XML_BYTES * 4)
    data = fcstd_bytes(document_xml(MOUNT), {"Shape.brp": bomb})
    assert "<Document" in read_document_xml(data)


@pytest.mark.parametrize("payload", [b"", b"not a zip at all", b"PK\x03\x04truncated"])
def test_refuses_non_zip(payload: bytes) -> None:
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(payload)
    assert err.value.code == "export_invalid"


def test_refuses_missing_document_xml() -> None:
    members: dict[str, bytes | str] = {"GuiDocument.xml": "<a/>", "sub/Document.xml": "<a/>"}
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(_zip(members))
    assert err.value.code == "export_invalid"


def test_refuses_duplicate_document_xml() -> None:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns on the duplicate name
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Document.xml", "<Document/>")
            archive.writestr("Document.xml", "<Document><x/></Document>")
    with pytest.raises(FreecadDocumentError):
        read_document_xml(buffer.getvalue())


@pytest.mark.parametrize(
    "name",
    ["../evil.xml", "/etc/passwd", "a/../../b", "C:/x", "a\\..\\b", "dir/../Document.xml"],
)
def test_refuses_path_traversal_member_names_even_when_unread(name: str) -> None:
    data = _zip({"Document.xml": document_xml(MOUNT), name: "x"})
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(data)
    assert err.value.code == "export_invalid"


def test_refuses_compression_ratio_bomb() -> None:
    # 20 MiB of spaces deflates roughly 1000:1.
    xml = "<Document>" + " " * (20 * 1024 * 1024) + "</Document>"
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(_zip({"Document.xml": xml}))
    assert err.value.code == "export_too_large"


def test_refuses_oversize_uncompressed_even_at_low_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fd, "MAX_DOCUMENT_XML_BYTES", 2048)
    monkeypatch.setattr(fd, "MAX_COMPRESSION_RATIO", 10_000)
    xml = "<Document>" + "a" * 4096 + "</Document>"
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(_zip({"Document.xml": xml}))
    assert err.value.code == "export_too_large"


def test_refuses_oversize_compressed_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    data = fcstd_bytes(document_xml(MOUNT))
    monkeypatch.setattr(fd, "MAX_FCSTD_BYTES", len(data) - 1)
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(data)
    assert err.value.code == "export_too_large"


def test_refuses_too_many_members(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fd, "MAX_MEMBERS", 5)
    members: dict[str, bytes | str] = {"Document.xml": document_xml(MOUNT)}
    members.update({f"s{i}.brp": b"x" for i in range(6)})
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(_zip(members))
    assert err.value.code == "export_too_large"


def test_refuses_header_that_lies_about_the_size() -> None:
    # Declared size patched far below the real one: the bounded read must not trust it.
    xml = "<Document>" + " " * (20 * 1024 * 1024) + "</Document>"
    data = bytearray(_zip({"Document.xml": xml}))
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = data.index(signature)
        data[at + offset : at + offset + 4] = struct.pack("<I", 100)
    with pytest.raises(FreecadDocumentError):
        read_document_xml(bytes(data))


def test_refuses_encrypted_member() -> None:
    data = bytearray(_zip({"Document.xml": document_xml(MOUNT)}))
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.index(signature)
        flags = struct.unpack("<H", data[at + offset : at + offset + 2])[0] | 1
        data[at + offset : at + offset + 2] = struct.pack("<H", flags)
    with pytest.raises(FreecadDocumentError):
        read_document_xml(bytes(data))


def test_refuses_unsupported_compression_method() -> None:
    data = _zip({"Document.xml": document_xml(MOUNT)}, compression=zipfile.ZIP_BZIP2)
    with pytest.raises(FreecadDocumentError):
        read_document_xml(data)


def test_refuses_non_utf8_document_xml() -> None:
    xml = document_xml(MOUNT).encode("utf-16")
    with pytest.raises(FreecadDocumentError) as err:
        read_document_xml(_zip({"Document.xml": xml}))
    assert err.value.code == "export_invalid"


# ------------------------------------------------------------------ XML safety

XXE = (
    '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
    "<Document>&x;</Document>"
)
LAUGHS = (
    '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "lol">'
    '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><Document>&c;</Document>'
)
DTD_ONLY = (
    '<?xml version="1.0"?><!DOCTYPE Document SYSTEM "http://example.invalid/x.dtd"><Document/>'
)
PARAM_ENTITY = (
    '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY % p SYSTEM "http://example.invalid/p">%p;]>'
    "<Document/>"
)


@pytest.mark.parametrize("xml", [XXE, LAUGHS, DTD_ONLY, PARAM_ENTITY])
def test_parse_refuses_dtd_and_entities(xml: str) -> None:
    with pytest.raises(FreecadDocumentError) as err:
        parse_document_xml(xml)
    assert err.value.code == "export_invalid"


@pytest.mark.parametrize("xml", [XXE, LAUGHS])
def test_zip_carrying_hostile_xml_is_refused_at_parse(xml: str) -> None:
    text = read_document_xml(_zip({"Document.xml": xml}))
    with pytest.raises(FreecadDocumentError):
        parse_document_xml(text)


def test_parse_refuses_malformed_xml() -> None:
    with pytest.raises(FreecadDocumentError):
        parse_document_xml("<Document><unclosed></Document>")


def test_parse_refuses_wrong_root() -> None:
    with pytest.raises(FreecadDocumentError):
        parse_document_xml("<html/>")


def test_parse_accepts_comments() -> None:
    root = parse_document_xml("<Document><!-- c --><Objects/></Document>")
    assert root.tag == "Document"
