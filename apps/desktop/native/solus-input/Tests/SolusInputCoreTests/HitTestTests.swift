// SOLUSDEV-331: the `occluded` hit test (sol-drive.md §2.3) must not count the
// window server's software cursor, which sits at the pointer while the screen is
// recorded — every drive then stopped as `occluded` after its first move.
import XCTest
@testable import SolusInputCore

final class HitTestTests: XCTestCase {
    private let cursorSize = (width: 32.0, height: 32.0)

    func testTheWindowServersCursorDoesNotTakeAClick() {
        XCTAssertFalse(HitTest.takesClicks(owner: "Window Server", name: "Cursor", alpha: 1,
                                           ownedByWindowServer: true, size: cursorSize))
    }

    func testAnOrdinaryOrMenuWindowStillTakesAClick() {
        XCTAssertTrue(HitTest.takesClicks(owner: "Firefox", name: "SO101", alpha: 1,
                                          ownedByWindowServer: false, size: (1540, 1402)))
        XCTAssertTrue(HitTest.takesClicks(owner: "Window Server", name: "Menubar", alpha: 1,
                                          ownedByWindowServer: true, size: (3024, 38)))
        XCTAssertTrue(HitTest.takesClicks(owner: "Firefox", name: nil, alpha: nil,
                                          ownedByWindowServer: false, size: (100, 100)))
        XCTAssertTrue(HitTest.takesClicks(owner: "Some App", name: "Cursor", alpha: 1,
                                          ownedByWindowServer: false, size: cursorSize))
    }

    func testAnAppNamingItselfLikeTheCursorStillTakesAClick() {
        // Security review: owner and window names are chosen by the app; only the real
        // WindowServer process and a cursor-sized window are passed through.
        XCTAssertTrue(HitTest.takesClicks(owner: "Window Server", name: "Cursor", alpha: 1,
                                          ownedByWindowServer: false, size: cursorSize))
        XCTAssertTrue(HitTest.takesClicks(owner: "Window Server", name: "Cursor", alpha: 1,
                                          ownedByWindowServer: true, size: (800, 600)))
    }

    func testAFullyTransparentWindowDoesNotTakeAClick() {
        XCTAssertFalse(HitTest.takesClicks(owner: "Firefox", name: "overlay", alpha: 0,
                                           ownedByWindowServer: false, size: (100, 100)))
    }
}
