"""Safe reading of a FreeCAD `.FCStd` (SOLUSDEV-331 T6).

An `.FCStd` is a zip. The connector needs one member of it, `Document.xml` (the object list and
their properties); the shape files (`*.brp`), thumbnails and GUI state are never opened. The file
comes from a user's machine and is untrusted input (CLAUDE.md section 7), so:

* the archive is read in memory, never extracted: no member name is ever used as a path;
* every member name is checked, read or not: an absolute name, a drive letter, a backslash, a NUL
  or a `..` segment refuses the whole file;
* caps: compressed size, member count, `Document.xml` uncompressed size and compression ratio. The
  uncompressed size is enforced by a bounded read, not by the header, which a hostile zip can lie
  about;
* only stored/deflated, unencrypted members are read;
* XML is parsed by expat with DTDs and entity declarations refused by handler, whatever the
  document's encoding, so XXE and entity-expansion documents never expand.

Pure functions: bytes in, text or element tree out. Every refusal is a `FreecadDocumentError`
carrying a connector error code (`export_invalid` or `export_too_large`).
"""

from __future__ import annotations

import io
import zipfile
from typing import Final
from xml.etree import ElementTree as ET  # noqa: S405 - only Element objects, never its parser
from xml.parsers import expat  # noqa: S408

#: The compressed `.FCStd` bound (docs/api/freecad-development.md: export cap 64 MiB).
MAX_FCSTD_BYTES: int = 64 * 1024 * 1024
#: `Document.xml` after decompression. A 500-object document is a few MiB at most.
MAX_DOCUMENT_XML_BYTES: int = 16 * 1024 * 1024
#: Uncompressed / compressed for `Document.xml`. Repetitive XML deflates well, ordinary
#: documents sit near 10-30; a bomb sits near 1000.
MAX_COMPRESSION_RATIO: int = 200
#: Members in the archive, read or not. Real documents hold one pair of files per object.
MAX_MEMBERS: int = 4096
#: XML element nesting. FreeCAD's own files nest under ten levels; a deeper document is refused
#: before any recursive consumer (or the tree builder's own stack) can be driven to exhaustion.
MAX_XML_DEPTH: int = 64

DOCUMENT_MEMBER: Final = "Document.xml"
_READ_CHUNK: Final = 64 * 1024
_ALLOWED_METHODS: Final = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_ENCRYPTED_FLAG: Final = 0x1


class FreecadDocumentError(ValueError):
    """A refused `.FCStd`; `code` is the `ConnectorError` code the connector reports."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _invalid(message: str) -> FreecadDocumentError:
    return FreecadDocumentError("export_invalid", message)


def _too_large(message: str) -> FreecadDocumentError:
    return FreecadDocumentError("export_too_large", message)


def _unsafe_name(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return True
    if len(name) > 1 and name[1] == ":":
        return True
    return ".." in name.split("/")


def _document_member(archive: zipfile.ZipFile) -> zipfile.ZipInfo:
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise _too_large(f"the archive has more than {MAX_MEMBERS} members")
    for info in infos:
        if _unsafe_name(info.filename):
            raise _invalid("the archive holds a member with an unsafe name")
    found = [info for info in infos if info.filename == DOCUMENT_MEMBER]
    if not found:
        raise _invalid(f"the archive has no {DOCUMENT_MEMBER}; it is not a FreeCAD document")
    if len(found) > 1:
        raise _invalid(f"the archive holds {DOCUMENT_MEMBER} more than once")
    return found[0]


def _check_member(info: zipfile.ZipInfo) -> None:
    if info.flag_bits & _ENCRYPTED_FLAG:
        raise _invalid(f"{DOCUMENT_MEMBER} is encrypted")
    if info.compress_type not in _ALLOWED_METHODS:
        raise _invalid(f"{DOCUMENT_MEMBER} uses an unsupported compression method")
    if info.file_size > MAX_DOCUMENT_XML_BYTES:
        raise _too_large(f"{DOCUMENT_MEMBER} exceeds {MAX_DOCUMENT_XML_BYTES // (1024 * 1024)} MiB")
    if info.file_size > max(info.compress_size, 1) * MAX_COMPRESSION_RATIO:
        raise _too_large(f"{DOCUMENT_MEMBER} compresses suspiciously well")


def _bounded_read(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with archive.open(info) as member:
        while chunk := member.read(_READ_CHUNK):
            total += len(chunk)
            if total > MAX_DOCUMENT_XML_BYTES:
                raise _too_large(f"{DOCUMENT_MEMBER} exceeds the size bound")
            chunks.append(chunk)
    return b"".join(chunks)


def read_document_xml(data: bytes) -> str:
    """The text of `Document.xml` inside an `.FCStd`, or a `FreecadDocumentError`."""
    if len(data) > MAX_FCSTD_BYTES:
        raise _too_large(f"the file exceeds {MAX_FCSTD_BYTES // (1024 * 1024)} MiB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = _document_member(archive)
            _check_member(info)
            raw = _bounded_read(archive, info)
    except FreecadDocumentError:
        raise
    except (zipfile.BadZipFile, NotImplementedError, EOFError, OSError, RuntimeError, ValueError):
        raise _invalid("the file is not a readable FreeCAD archive") from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _invalid(f"{DOCUMENT_MEMBER} is not UTF-8 text") from None


def _refuse(*_: object) -> None:
    raise _invalid("the document declares a DTD or entity, which is refused")


def _refuse_external(*_: object) -> int:
    raise _invalid("the document references an external entity, which is refused")


class _TreeBuilder:
    """Builds an `Element` tree from expat events (the stdlib C parser exposes no hooks)."""

    def __init__(self) -> None:
        self.root: ET.Element | None = None
        self._stack: list[ET.Element] = []

    def start(self, tag: str, attrs: dict[str, str]) -> None:
        if len(self._stack) >= MAX_XML_DEPTH:
            raise _invalid(f"{DOCUMENT_MEMBER} nests elements deeper than {MAX_XML_DEPTH}")
        element = ET.Element(tag, attrs)
        if self._stack:
            self._stack[-1].append(element)
        elif self.root is None:
            self.root = element
        self._stack.append(element)

    def end(self, _tag: str) -> None:
        self._stack.pop()

    def text(self, data: str) -> None:
        if not self._stack:
            return
        top = self._stack[-1]
        if len(top):
            last = top[-1]
            last.tail = (last.tail or "") + data
        else:
            top.text = (top.text or "") + data


def parse_document_xml(text: str) -> ET.Element:
    """Parse `Document.xml` text into an element tree; DTDs and entities are refused."""
    builder = _TreeBuilder()
    parser = expat.ParserCreate("utf-8")
    parser.buffer_text = True
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.text
    parser.StartDoctypeDeclHandler = _refuse
    parser.EntityDeclHandler = _refuse
    parser.UnparsedEntityDeclHandler = _refuse
    parser.ExternalEntityRefHandler = _refuse_external
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(text.encode("utf-8"), True)
    except FreecadDocumentError:
        raise
    except (expat.ExpatError, ValueError):
        raise _invalid(f"{DOCUMENT_MEMBER} is not well-formed XML") from None
    root = builder.root
    if root is None or root.tag != "Document":
        raise _invalid(f"{DOCUMENT_MEMBER} root element is not Document")
    return root
