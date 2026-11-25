"""SOLUSDEV-330: every card preview keeps the 10 s bound (SEC-M3).

A 30 s park-time bound was tried for a real model's slow sketch preview and
reverted: the park-time preview also runs after `_pending_duplicate` takes the
conversation's FOR UPDATE row lock, so a longer bound holds that lock across
network I/O. Slow previews of large models are addressed by reusing immutable
spec downloads instead, never by widening the bound.
"""

from solus_api.agent import confirmations


def test_every_preview_keeps_the_locked_bound() -> None:
    assert confirmations._PREVIEW_TIMEOUT_SECONDS == 10.0
    assert not hasattr(confirmations, "_PARK_PREVIEW_TIMEOUT_SECONDS")
