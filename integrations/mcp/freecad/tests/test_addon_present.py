"""SOLUSDEV-331 demo finding: a design built into a NEW document was shown in FreeCAD's default
top view, flat-on. A new document now opens isometric and fitted; an edit keeps the person's
camera and is only fitted. Cosmetic: a GUI failure never fails the committed build."""

from typing import Any

from ..solus.addon.SolusFreeCAD import present


class FakeView:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def viewIsometric(self) -> None:  # noqa: N802 - FreeCAD's API name
        self.log.append("isometric")


class FakeGui:
    def __init__(self, broken: bool = False) -> None:
        self.log: list[str] = []
        self.broken = broken

    def getDocument(self, name: str) -> Any:  # noqa: N802 - FreeCAD's API name
        if self.broken:
            raise RuntimeError("no view")
        log = self.log

        class Doc:
            def activeView(self) -> FakeView:  # noqa: N802
                return FakeView(log)

        self.log.append(f"doc:{name}")
        return Doc()

    def SendMsgToActiveView(self, message: str) -> None:  # noqa: N802
        self.log.append(message)


def test_a_new_document_is_shown_isometric_and_fitted() -> None:
    gui = FakeGui()

    present.show_result(gui, "Mount", created=True)

    assert gui.log == ["doc:Mount", "isometric", "ViewFit"]


def test_an_edited_document_keeps_its_camera_and_is_fitted() -> None:
    gui = FakeGui()

    present.show_result(gui, "Mount", created=False)

    assert gui.log == ["ViewFit"]


def test_headless_and_broken_guis_are_ignored() -> None:
    present.show_result(None, "Mount", created=True)
    present.show_result(FakeGui(broken=True), "Mount", created=True)
