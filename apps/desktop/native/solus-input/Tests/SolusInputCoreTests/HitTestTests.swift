// SOLUSDEV-331: the `occluded` hit test (sol-drive.md §2.3) must not count the
// window server's software cursor, which sits at the pointer while the screen is
// recorded — every drive then stopped as `occluded` after its first move.
import XCTest
@testable import SolusInputCore

final class HitTestTests: XCTestCase {
    func testTheWindowServersCursorDoesNotTakeAClick() {
        XCTAssertFalse(HitTest.takesClicks(owner: "Window Server", name: "Cursor", alpha: 1))
    }

    func testAnOrdinaryOrMenuWindowStillTakesAClick() {
        XCTAssertTrue(HitTest.takesClicks(owner: "Firefox", name: "SO101", alpha: 1))
        XCTAssertTrue(HitTest.takesClicks(owner: "Window Server", name: "Menubar", alpha: 1))
        XCTAssertTrue(HitTest.takesClicks(owner: "Firefox", name: nil, alpha: nil))
        XCTAssertTrue(HitTest.takesClicks(owner: "Some App", name: "Cursor", alpha: 1))
    }

    func testAFullyTransparentWindowDoesNotTakeAClick() {
        XCTAssertFalse(HitTest.takesClicks(owner: "Firefox", name: "overlay", alpha: 0))
    }
}
