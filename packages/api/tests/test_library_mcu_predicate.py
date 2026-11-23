"""The programmable-chip predicate (SOLUSDEV-326 P9-T2): one rule for Python and SQL callers."""

from __future__ import annotations

import pytest
from solus_api.hardware.library import is_programmable_chip, programmable_chip_clause
from solus_api.models import GraphEntity
from sqlalchemy.dialects import postgresql


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        ({"libsource": "MCU_ST_STM32G4:STM32G431CBTx"}, True),
        ({"libsource": "MCU_Microchip_ATmega:ATmega328P-A"}, True),
        ({"libsource": "Device:R"}, False),
        ({"libsource": "Driver_Motor:DRV8701"}, False),
        ({"libsource": "my_MCU_lib:X"}, False),
        ({"libsource": None}, False),
        ({"libsource": 7}, False),
        ({}, False),
    ],
)
def test_python_predicate(attrs: dict[str, object], expected: bool) -> None:
    assert is_programmable_chip(attrs) is expected


def test_sql_twin_filters_on_the_same_prefix() -> None:
    sql = str(
        programmable_chip_clause(GraphEntity.attrs).compile(
            dialect=postgresql.asyncpg.dialect(),  # type: ignore[no-untyped-call]
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "libsource" in sql
    assert "LIKE" in sql
    assert "MCU" in sql
