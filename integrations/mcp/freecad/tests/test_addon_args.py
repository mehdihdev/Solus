"""SOLUSDEV-331 T3 - strict RPC argument parsing (unknown fields rejected, bounds checked)."""

import math
from typing import Any

import pytest

from ..solus.addon.SolusFreeCAD import args, protocol

GOOD_FP = "0123456789abcdef:0123456789abcdef:0123456789abcdef:0123456789abcdef"


def _issue(raised: pytest.ExceptionInfo[protocol.AddonError]) -> tuple[str, str]:
    assert raised.value.code == "invalid_plan"
    first = raised.value.details["issues"][0]
    return first["path"], first["code"]


def test_unknown_and_missing_keys() -> None:
    with pytest.raises(protocol.AddonError) as unknown:
        args.check_keys({"a": 1, "b": 2}, ("a",))
    with pytest.raises(protocol.AddonError) as missing:
        args.check_keys({}, ("a",))

    assert _issue(unknown) == ("$.b", "unknown_field")
    assert _issue(missing) == ("$.a", "missing_field")
    args.check_keys({"a": 1}, ("a",), ("b",))


@pytest.mark.parametrize("value", [None, 1, "", "9x", "a b", "a" * 65, "a/b"])
def test_doc_name_rejects_bad_values(value: Any) -> None:
    with pytest.raises(protocol.AddonError):
        args.doc_name({"document": value})


def test_doc_name_accepts_a_freecad_name() -> None:
    assert args.doc_name({"document": "Wrist_Mount2"}) == "Wrist_Mount2"


@pytest.mark.parametrize("value", [True, "3", 1.5, 0, 501])
def test_integer_rejects(value: Any) -> None:
    with pytest.raises(protocol.AddonError):
        args.integer({"n": value}, "n", 1, 500)


def test_integer_default_and_required() -> None:
    assert args.integer({}, "n", 1, 500, 200) == 200
    with pytest.raises(protocol.AddonError) as raised:
        args.integer({}, "n", 1, 500)
    assert _issue(raised) == ("$.n", "missing_field")


@pytest.mark.parametrize("value", [math.nan, math.inf, True, "1", -1.0, 101.0])
def test_number_rejects(value: Any) -> None:
    with pytest.raises(protocol.AddonError):
        args.number({"x": value}, "x", 0.0, 100.0, 0.0)


def test_choice_boolean_string_and_fingerprint() -> None:
    assert args.choice({}, "what", ("a", "b"), "a") == "a"
    with pytest.raises(protocol.AddonError):
        args.choice({"what": "c"}, "what", ("a", "b"))
    assert args.boolean({}, "flag", False) is False
    with pytest.raises(protocol.AddonError):
        args.boolean({"flag": 1}, "flag", False)
    with pytest.raises(protocol.AddonError):
        args.string({"s": "x" * 600}, "s")
    assert args.fingerprint_value({"f": GOOD_FP}, "f") == GOOD_FP
    with pytest.raises(protocol.AddonError):
        args.fingerprint_value({"f": "nope"}, "f")


def test_string_list_bounds_and_uniqueness() -> None:
    assert args.string_list({"o": ["a", "b"]}, "o", 2, 16, unique=True) == ["a", "b"]
    for bad in (["a"], ["a", "a"], ["a", 1], "ab", ["a", ""]):
        with pytest.raises(protocol.AddonError):
            args.string_list({"o": bad}, "o", 2, 16, unique=True)
