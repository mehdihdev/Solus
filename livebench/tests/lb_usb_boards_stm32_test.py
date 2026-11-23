"""SOLUSDEV-326 P9-T6: STM32 USB identities are classified; a bridge never names an MCU."""

from livebench.definitions.usb_boards import BOARD_TABLE, VENDOR_FAMILY_TABLE, BoardClass


def test_both_stm32_usb_ids_are_a_family_level_board() -> None:
    for pid in (0x5740, 0xDF11):
        board = BOARD_TABLE[(0x0483, pid)]
        assert board.kind is BoardClass.MCU_BOARD
        assert board.headline == "an STM32"


def test_a_usb_bridge_never_names_an_mcu() -> None:
    bridges = [b for b in BOARD_TABLE.values() if b.kind is BoardClass.USB_BRIDGE]
    assert bridges and all(b.headline != "an STM32" for b in bridges)
    assert 0x0483 not in VENDOR_FAMILY_TABLE  # a vendor id alone claims no family here
