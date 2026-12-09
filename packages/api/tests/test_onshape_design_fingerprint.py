"""The microversion fingerprint (docs/api/onshape-design.md section 7): the stale-plan guard."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from solus_api.connectors.onshape_design_fingerprint import microversion_fingerprint
from solus_contracts.design.fingerprint import is_fingerprint

BASE: dict[str, Any] = {
    "document_id": "d" * 24,
    "workspace_id": "w" * 24,
    "element_id": "e" * 24,
    "assembly_id": None,
    "microversion": "m" * 24,
}


def _fp(**overrides: Any) -> str:
    return microversion_fingerprint(**{**BASE, **overrides})


def test_it_is_four_sixteen_hex_chunks() -> None:
    assert is_fingerprint(_fp())


def test_it_is_the_sha256_of_the_documented_canonical_json() -> None:
    canonical = json.dumps(
        {"v": 1, "d": "d" * 24, "w": "w" * 24, "e": "e" * 24, "a": None, "m": "m" * 24},
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    expected = ":".join(digest[i : i + 16] for i in range(0, 64, 16))
    assert _fp() == expected


def test_it_is_deterministic() -> None:
    assert _fp() == _fp()


@pytest.mark.parametrize(
    "change",
    [
        {"document_id": "1" * 24},
        {"workspace_id": "2" * 24},
        {"element_id": "3" * 24},
        {"assembly_id": "4" * 24},
        {"microversion": "5" * 24},
    ],
)
def test_every_field_changes_it(change: dict[str, str]) -> None:
    assert _fp(**change) != _fp()


def test_a_missing_assembly_differs_from_an_empty_string() -> None:
    other = _fp(assembly_id="")
    assert other != _fp()


@pytest.mark.parametrize("field", ["document_id", "workspace_id", "element_id", "microversion"])
def test_a_non_string_field_is_refused(field: str) -> None:
    with pytest.raises(ValueError):
        _fp(**{field: 5})
