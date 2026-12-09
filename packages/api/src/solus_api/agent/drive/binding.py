"""The window a `front` drive step is bound to (sol-drive.md §2.2, ADR-041 2026-10-31).

`FrontAppBinding` is the turn's `front_app` (docs/api/API-implementation.md,
streaming turn): the app the user summoned SOL over, from desktop main's summon
snapshot. `WindowBinding` is what Solus code copies from it into a parked
`drive.step`'s stored arguments — never from model arguments — so the card's
rows, the decide-time staleness re-check and the executor's bind all read the
same five values. Titles and names are untrusted data from the machine.
"""

import unicodedata
from typing import Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BUNDLE_ID_PATTERN: Final = r"^[A-Za-z0-9][A-Za-z0-9.-]{0,127}$"
PID_MAX: Final = 2**31 - 1
WINDOW_ID_MAX: Final = 2**32 - 1
NAME_MAX: Final = 64
TITLE_MAX: Final = 256
#: The API's "visible text only" rule for names and titles.
_HIDDEN: Final = frozenset({"Cc", "Cf", "Co", "Cn", "Cs", "Zl", "Zp"})
#: Solus itself as the helper denies it (sol-drive.md §2.2 "Solus itself"):
#: while one of these is in front the pill still has focus, so a bind waits.
_SOLUS_FAMILIES: Final = ("com.solusforge.solus", "com.github.Electron")
#: ADR-041 amendment 2026-12-06: the one site-bound app and the one site it may drive.
SITE_HOST: Final = "cad.onshape.com"
SITE_BUNDLE: Final = "org.mozilla.firefox"
Site = Literal["cad.onshape.com"]


def is_solus(bundle_id: str) -> bool:
    return any(bundle_id == f or bundle_id.startswith(f"{f}.") for f in _SOLUS_FAMILIES)


def _visible(text: str | None) -> str | None:
    if text is not None and any(unicodedata.category(ch) in _HIDDEN for ch in text):
        raise ValueError("visible text only")
    return text


def _no_window(window_id: object) -> bool:
    """The helper's "no ordinary window in front": null, or the never-valid id 0."""
    return window_id is None or (type(window_id) is int and window_id == 0)


class WindowBinding(BaseModel):
    """The stored `window` of a parked `drive.step {app: "front"}`."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    bundle_id: str = Field(pattern=BUNDLE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=NAME_MAX)
    title: str | None = Field(max_length=TITLE_MAX)
    pid: int = Field(ge=1, le=PID_MAX)
    window_id: int = Field(ge=1, le=WINDOW_ID_MAX)
    #: Set for Onshape in Firefox only (site-bound); the helper re-checks the host.
    site: Site | None = None

    _visible_text = field_validator("name", "title")(_visible)

    @model_validator(mode="after")
    def _site_in_firefox(self) -> Self:
        if self.site is not None and self.bundle_id != SITE_BUNDLE:
            raise ValueError("only Firefox is site-bound")
        return self


class FrontAppBinding(BaseModel):
    """The turn's `front_app`, with the API doc's shape and consistency rules —
    usable directly as the request-body field type."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    bundle_id: str = Field(pattern=BUNDLE_ID_PATTERN)
    name: str = Field(min_length=1, max_length=NAME_MAX)
    title: str | None = Field(max_length=TITLE_MAX)
    pid: int | None = Field(ge=1, le=PID_MAX)
    window_id: int | None = Field(ge=1, le=WINDOW_ID_MAX)
    drivable: bool
    binding: Literal["project", "window", "site"] | None
    #: Optional for clients older than the site binding; required with `binding: "site"`.
    site: Site | None = None

    _visible_text = field_validator("name", "title")(_visible)

    @model_validator(mode="before")
    @classmethod
    def _windowless_is_not_drivable(cls, data: Any) -> Any:
        """A window-bound app with no window in front (the helper's `windowId` null,
        e.g. only minimized windows; or 0) has nothing to bind: it is sent on as not
        drivable instead of refusing the whole turn. An absent key is still refused."""
        if not (
            isinstance(data, dict)
            and data.get("drivable") is True
            and data.get("binding") in ("window", "site")
            and "window_id" in data
            and _no_window(data["window_id"])
        ):
            return data
        return {
            **data,
            "drivable": False,
            "binding": None,
            "title": None,
            "pid": None,
            "window_id": None,
            "site": None,
        }

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.drivable:
            if (self.title, self.pid, self.window_id) != (None, None, None):
                raise ValueError("a non-drivable app carries no title, pid or window id")
            if self.binding in ("window", "site") or self.site is not None:
                raise ValueError("a non-drivable app is never window- or site-bound")
            return self
        if self.binding is None:
            raise ValueError("a drivable app has a binding")
        if (self.binding == "site") != (self.site is not None):
            raise ValueError("a site belongs to a site-bound app, and only there")
        if self.binding == "site" and self.bundle_id != SITE_BUNDLE:
            raise ValueError("only Firefox is site-bound")
        if self.binding in ("window", "site") and (self.pid is None or self.window_id is None):
            raise ValueError("a window- or site-bound app has a pid and a window id")
        return self

    def window(self) -> WindowBinding | None:
        """The window `drive.step {app: "front"}` (window-bound) or `{app: "onshape"}`
        (site-bound) binds to, or None when there is none (then neither is offered)."""
        if not (self.drivable and self.binding in ("window", "site")):
            return None
        assert self.pid is not None and self.window_id is not None
        return WindowBinding(
            bundle_id=self.bundle_id,
            name=self.name,
            title=self.title,
            pid=self.pid,
            window_id=self.window_id,
            site=self.site,
        )
