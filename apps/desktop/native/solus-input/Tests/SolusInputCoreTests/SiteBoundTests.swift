// SOLUSDEV-331 — browser-hosted Onshape (ADR-041 amendment 2026-12-06; sol-drive.md §2.2):
// Firefox is drivable only as a site-bound window whose address host is cad.onshape.com.
import Foundation
import XCTest
@testable import SolusInputCore

private let firefox = "org.mozilla.firefox"
private let ffWindow = WindowInfo(
    id: 21, title: "Part Studio 1 - Onshape", bounds: Rect(x: 100, y: 50, width: 1000, height: 800),
    ownerBundleId: firefox, ownerPid: 55, onScreen: true)
/// The page starts below the tab strip and address bar (y 50...130).
private let pageRect = Rect(x: 100, y: 130, width: 1000, height: 720)
private let onshape = "cad.onshape.com/documents/abc/w/def/e/ghi"

private func firefoxPort(address: String? = onshape) -> FakePort {
    let port = FakePort()
    port.front = FrontmostInfo(app: AppInfo(bundleId: firefox, pid: 55, name: "Firefox"), window: ffWindow)
    port.windows[21] = ffWindow
    port.address = address
    port.page = pageRect
    port.image = CapturedImage(png: Data([0x89, 0x50]), imageWidth: 1000, imageHeight: 720)
    return port
}

private func front(_ r: [String: Any]) -> [String: Any]? { r["front"] as? [String: Any] }

private func capture(_ port: FakePort, pid: String? = "55") -> [String: Any] {
    invoke(port, ["capture", "--bundle", firefox, "--window", "21"] + (pid.map { ["--pid", $0] } ?? []), within: nil)
}

private func drive(_ port: FakePort, _ verb: [String]) -> [String: Any] {
    invoke(port, ["act", "--bundle", firefox, "--window", "21", "--since", "990", "--pid", "55"] + verb, within: nil)
}

final class SiteAddressTests: XCTestCase {
    private func parse(_ s: String) -> SiteAddress? { SiteAddress.parse(s, host: "cad.onshape.com") }

    func testBareAndHttpsAddressesYieldHostAndPath() {
        XCTAssertEqual(parse("cad.onshape.com")?.host, "cad.onshape.com")
        XCTAssertEqual(parse("cad.onshape.com/documents/a?x=1#f")?.path, "/documents/a?x=1#f")
        XCTAssertEqual(parse("https://cad.onshape.com/documents/a")?.host, "cad.onshape.com")
        XCTAssertEqual(parse("HTTPS://CAD.Onshape.COM/Documents")?.host, "cad.onshape.com")
        XCTAssertEqual(parse("  cad.onshape.com/x  ")?.host, "cad.onshape.com")
        XCTAssertEqual(parse("cad.onshape.com?q=1")?.path, "?q=1")
    }

    func testEveryOtherShapeIsRefused() {
        for value in ["", "   ", "http://cad.onshape.com/x", "ftp://cad.onshape.com", "file://cad.onshape.com/x",
                      "javascript:alert(1)", "about:blank", "data:text/html,cad.onshape.com", "view-source:cad.onshape.com",
                      "cad.onshape.com:8443/x", "https://cad.onshape.com:443/x", "https://user@cad.onshape.com/x",
                      "https://cad.onshape.com@evil.io/", "cad.onshape.com@evil.io", "evil.io/cad.onshape.com",
                      "cad.onshape.com.evil.io", "cad-onshape.com", "xn--cad-onshape.com", "cad.xn--onshape.com",
                      "www.cad.onshape.com", "x.cad.onshape.com", "onshape.com", "cad.onshape.com.", "cad.onshape.co",
                      "https://cad.onshape.com\\@evil.io", "cad.onshape.com\u{0}.evil.io", "cad.onshape.com evil.io",
                      "cad.onshape.com\nevil.io", "сad.onshape.com", "https:/cad.onshape.com", "https:///cad.onshape.com",
                      "https://https://cad.onshape.com", "cad.onshape.com\t/x", "Search with Google or enter address"] {
            XCTAssertNil(parse(value), value.debugDescription)
        }
    }

    func testAUrlNeedsAnExplicitHttpsScheme() {
        let host = "cad.onshape.com"
        XCTAssertEqual(SiteAddress.parse("https://cad.onshape.com/documents/a", host: host, requireHttps: true)?.path,
                       "/documents/a")
        for value in ["cad.onshape.com/documents/a", "http://cad.onshape.com/", "https://evil.io/", ""] {
            XCTAssertNil(SiteAddress.parse(value, host: host, requireHttps: true), value)
        }
    }

    func testSensitivePathsAreRecognisedBeforeAnyQuery() {
        for value in ["cad.onshape.com/signin", "cad.onshape.com/SignUp?x=1", "cad.onshape.com/user/developer",
                      "cad.onshape.com/account", "cad.onshape.com/accounts/x", "cad.onshape.com/billing/plan",
                      "cad.onshape.com/appstore", "cad.onshape.com/oauth/authorize", "https://cad.onshape.com/user",
                      "cad.onshape.com//signin", "cad.onshape.com/%73ignin", "cad.onshape.com/./signin",
                      "cad.onshape.com/x/../account"] {
            XCTAssertEqual(parse(value)?.isSensitive, true, value)
        }
        for value in ["cad.onshape.com", "cad.onshape.com/documents/abc/w/d/e/e", "cad.onshape.com/documents?q=/signin",
                      "cad.onshape.com/documents/user"] {
            XCTAssertEqual(parse(value)?.isSensitive, false, value)
        }
    }
}

final class SitePolicyTests: XCTestCase {
    func testOnlyStockFirefoxIsSiteBoundAndTheHostIsACompiledConstant() {
        XCTAssertEqual(AppPolicy.classify(firefox), .siteBound(host: "cad.onshape.com"))
        for id in ["org.mozilla.firefoxdeveloperedition", "org.mozilla.nightly", "com.apple.Safari",
                   "com.google.Chrome", "com.google.Chrome.canary", "company.thebrowser.Browser",
                   "company.thebrowser.dia", "com.microsoft.edgemac", "com.brave.Browser",
                   "com.operasoftware.Opera", "app.zen-browser.zen", "org.chromium.Chromium"] {
            XCTAssertEqual(AppPolicy.classify(id), .denied, id)
        }
        XCTAssertNotEqual(AppPolicy.classify("org.mozilla.Firefox"), .siteBound(host: "cad.onshape.com"))
        XCTAssertNotEqual(AppPolicy.classify("org.mozilla.firefox.evil"), .siteBound(host: "cad.onshape.com"))
    }
}

final class SiteIdentifyTests: XCTestCase {
    func testOnshapeInFirefoxReportsASiteBinding() throws {
        let f = try XCTUnwrap(front(invoke(firefoxPort(), ["identify"], within: nil)))
        XCTAssertEqual(f["drivable"] as? Bool, true)
        XCTAssertEqual(f["binding"] as? String, "site")
        XCTAssertEqual(f["site"] as? String, "cad.onshape.com")
        XCTAssertEqual(f["bundleId"] as? String, firefox)
        XCTAssertEqual(f["name"] as? String, "Firefox")
        XCTAssertEqual(f["pid"] as? Int, 55)
        XCTAssertEqual(f["windowId"] as? Int, 21)
        XCTAssertEqual(f["title"] as? String, "Part Studio 1 - Onshape")
        XCTAssertEqual(f["bounds"] as? [String: Int], ["x": 100, "y": 50, "width": 1000, "height": 800])
    }

    func testAnyOtherAddressIsNotDrivableAndHidesTheWindow() throws {
        for address in [nil, "", "mail.example.com/inbox", "http://cad.onshape.com/x", "cad.onshape.com.evil.io"] {
            let f = try XCTUnwrap(front(invoke(firefoxPort(address: address), ["identify"], within: nil)))
            XCTAssertEqual(f["drivable"] as? Bool, false, address ?? "nil")
            XCTAssertEqual(f["binding"] as? String, "site")
            XCTAssertEqual(f["reason"] as? String, "wrong_site")
            XCTAssertNil(f["title"], "never another site's page title")
            XCTAssertNil(f["pid"])
        }
    }

    func testFirefoxWithoutAnOrdinaryWindowIsNotDrivable() throws {
        let port = firefoxPort()
        port.front = FrontmostInfo(app: AppInfo(bundleId: firefox, pid: 55, name: "Firefox"), window: nil)
        XCTAssertEqual(front(invoke(port, ["identify"], within: nil))?["reason"] as? String, "wrong_site")
    }

    func testOtherBrowsersStayDenied() throws {
        let port = firefoxPort()
        port.front = FrontmostInfo(app: AppInfo(bundleId: "com.google.Chrome", pid: 9, name: "Chrome"), window: ffWindow)
        port.address = onshape
        XCTAssertEqual(front(invoke(port, ["identify"], within: nil))?["reason"] as? String, "denied")
    }
}

final class SiteCaptureTests: XCTestCase {
    func testCapturesWhenTheHostMatches() {
        let r = capture(firefoxPort())
        XCTAssertEqual(r["ok"] as? Bool, true)
        XCTAssertEqual(r["pointsWidth"] as? Int, 1000)
    }

    func testWrongOrUnreadableHostCapturesNothing() {
        for address in [nil, "", "evil.io", "http://cad.onshape.com", "cad.onshape.com:1/x"] {
            let r = capture(firefoxPort(address: address))
            XCTAssertEqual(code(r), "wrong_site", address ?? "nil")
            XCTAssertNil(r["png"])
        }
    }

    func testASiteBoundBundleNeedsAPidAndCannotBeBoundByWorkspace() {
        XCTAssertEqual(code(capture(firefoxPort(), pid: nil)), "usage")
    }

    func testTheSiteIsReReadOnEveryCapture() {
        let port = firefoxPort()
        XCTAssertEqual(capture(port)["ok"] as? Bool, true)
        port.address = "evil.io"
        XCTAssertEqual(code(capture(port)), "wrong_site")
    }
}

final class SiteActTests: XCTestCase {
    func testAClickInsideThePagePostsToThePointer() {
        let port = firefoxPort()
        let r = drive(port, ["click", "--x", "500", "--y", "100"]) // page-relative: global (600, 230)
        XCTAssertEqual(r["ok"] as? Bool, true, "\(r)")
        XCTAssertEqual(port.posted.count, 3)
    }

    func testWrongHostRefusesBeforeAnyActionForEveryVerb() {
        for verb in [["click", "--x", "500", "--y", "100"], ["move", "--x", "500", "--y", "100"],
                     ["scroll", "--x", "500", "--y", "100", "--dy", "3"], ["key", "--chord", "cmd+z"],
                     ["type", "--text", "hi"], ["wait", "--ms", "10"],
                     ["drag", "--x", "500", "--y", "100", "--to-x", "600", "--to-y", "200"]] {
            for address in [nil, "evil.io/x", "http://cad.onshape.com/x"] {
                let port = firefoxPort(address: address)
                XCTAssertEqual(code(drive(port, verb)), "wrong_site", "\(verb) \(address ?? "nil")")
                XCTAssertTrue(port.posted.isEmpty)
            }
        }
    }

    func testPointerTargetsAreRelativeToThePageAndMustStayOnIt() {
        // (x, y) are page-relative: negative y is the address bar or tabs, past the width is off the page.
        for (x, y) in [(500, -1), (500, -50), (500, -120), (-1, 100), (1000, 100), (500, 720), (2000, 100)] {
            let port = firefoxPort()
            let r = drive(port, ["click", "--x", "\(x)", "--y", "\(y)"])
            XCTAssertTrue(["outside_page", "out_of_bounds", "window_chrome"].contains(code(r) ?? ""), "\(x),\(y) \(r)")
            XCTAssertTrue(port.posted.isEmpty)
        }
        let port = firefoxPort()
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "-1"])), "outside_page")
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "-40"])), "outside_page") // tab strip
        XCTAssertEqual(drive(port, ["click", "--x", "0", "--y", "0"])["ok"] as? Bool, true)
        XCTAssertEqual(port.posted.first, .mouseMove(Point(x: 100, y: 130)), "origin is the page's top-left")
    }

    func testEveryPointerVerbMustStayOnThePage() {
        for verb in [["move", "--x", "500", "--y", "-5"], ["scroll", "--x", "500", "--y", "-5", "--dy", "3"],
                     ["drag", "--x", "500", "--y", "100", "--to-x", "500", "--to-y", "-5"],
                     ["drag", "--x", "500", "--y", "-5", "--to-x", "500", "--to-y", "100"]] {
            let port = firefoxPort()
            XCTAssertEqual(code(drive(port, verb)), "outside_page", "\(verb)")
            XCTAssertTrue(port.posted.isEmpty)
        }
    }

    func testAnUnreadablePageAreaRefusesPointerVerbsButNotKeys() {
        let port = firefoxPort()
        port.page = nil
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "100"])), "outside_page")
        XCTAssertEqual(drive(port, ["key", "--chord", "cmd+z"])["ok"] as? Bool, true)
    }

    func testTypingIsRefusedOnSensitivePagesAndStillNeedsASecureCheck() {
        for path in ["signin", "signup", "user/developer", "account/x", "billing", "appstore/y", "oauth/z"] {
            let port = firefoxPort(address: "cad.onshape.com/\(path)")
            for verb in [["type", "--text", "hi"], ["key", "--chord", "return"]] {
                XCTAssertEqual(code(drive(port, verb)), "sensitive_page", "\(path) \(verb)")
            }
            XCTAssertTrue(port.posted.isEmpty)
            XCTAssertEqual(drive(port, ["move", "--x", "500", "--y", "100"])["ok"] as? Bool, true, "pointer is fine")
        }
        let secure = firefoxPort()
        secure.secure = true
        XCTAssertEqual(code(drive(secure, ["type", "--text", "hi"])), "secure_field")
        let unknown = firefoxPort()
        unknown.secure = nil
        XCTAssertEqual(code(drive(unknown, ["type", "--text", "hi"])), "secure_field")
    }

    func testTypingOnADocumentPostsToTheFirefoxPid() {
        let port = firefoxPort()
        XCTAssertEqual(drive(port, ["type", "--text", "10 mm"])["ok"] as? Bool, true)
        XCTAssertEqual(port.postedPids.compactMap { $0 }, [55])
    }

    func testBrowserChromeChordsAreRefused() {
        for chord in ["cmd+l", "cmd+t", "cmd+n", "cmd+w", "cmd+r", "cmd+y", "cmd+j", "cmd+d", "cmd+p", "cmd+s",
                      "cmd+option+i", "cmd+shift+t", "cmd+shift+n", "cmd+option+j", "cmd+k", "cmd+shift+r",
                      "cmd+q", "cmd+shift+a", "cmd+option+s", "cmd+shift+delete", "cmd+[", "cmd+]", "ctrl+tab",
                      "cmd+1", "f6", "f12"] {
            let port = firefoxPort()
            XCTAssertEqual(code(drive(port, ["key", "--chord", chord])), "chord_denied", chord)
            XCTAssertTrue(port.posted.isEmpty, chord)
        }
    }

    func testNavigatingAwayMidVerbStopsBeforeTheNextEffectiveEvent() {
        let port = firefoxPort()
        port.afterPost = { p in if p.posted.count == 1 { p.address = "evil.io/x" } }
        let r = drive(port, ["click", "--x", "500", "--y", "100"])
        XCTAssertEqual(code(r), "wrong_site")
        XCTAssertEqual(r["postedEvents"] as? Int, 1) // only the move landed
        XCTAssertEqual(port.posted.count, 1)
    }

    func testAKeyReleaseIsNeverWithheldAfterTheSiteChanges() {
        let port = firefoxPort()
        port.afterPost = { p in if p.posted.count == 1 { p.address = "evil.io/x" } }
        XCTAssertEqual(drive(port, ["key", "--chord", "cmd+z"])["ok"] as? Bool, true)
        XCTAssertEqual(port.posted.count, 2, "key down and up both land")
    }

    func testOtherGuardsStillApplyToTheSiteBoundWindow() {
        let port = firefoxPort()
        port.windowAt = { _ in 999 }
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "100"])), "occluded")
        let busy = firefoxPort()
        busy.idle = 0.5
        XCTAssertEqual(code(drive(busy, ["click", "--x", "500", "--y", "100"])), "user_active")
    }
}

final class SiteUrlAndFocusTests: XCTestCase {
    func testAReadableUrlDecidesOverTheAddressText() throws {
        let port = firefoxPort(address: "evil.io/x")
        port.pageURLText = "https://cad.onshape.com/documents/a"
        XCTAssertEqual(front(invoke(port, ["identify"], within: nil))?["drivable"] as? Bool, true)
        XCTAssertEqual(capture(port)["ok"] as? Bool, true)
    }

    func testAReadableUrlThatIsNotHttpsOnTheHostRefusesEvenWhenTheTextLooksRight() {
        for url in ["http://cad.onshape.com/documents/a", "https://evil.io/", "https://cad.onshape.com.evil.io/",
                    "cad.onshape.com/documents/a", "https://user@cad.onshape.com/", "https://cad.onshape.com:8443/",
                    "about:blank", ""] {
            let port = firefoxPort() // the display text says cad.onshape.com
            port.pageURLText = url
            XCTAssertEqual(code(capture(port)), "wrong_site", url)
            XCTAssertEqual(code(drive(port, ["click", "--x", "5", "--y", "5"])), "wrong_site", url)
            XCTAssertEqual(front(invoke(port, ["identify"], within: nil))?["reason"] as? String, "wrong_site", url)
        }
    }

    func testSensitivityComesFromTheUrlWhenReadable() {
        let port = firefoxPort() // text: a document
        port.pageURLText = "https://cad.onshape.com/signin"
        XCTAssertEqual(code(drive(port, ["type", "--text", "x"])), "sensitive_page")
    }

    func testKeyboardNeedsFocusInsideThePage() {
        for focus in [false, nil] as [Bool?] {
            let port = firefoxPort()
            port.focusInPage = { focus }
            XCTAssertEqual(code(drive(port, ["type", "--text", "x"])), "focus_outside_page")
            XCTAssertEqual(code(drive(port, ["key", "--chord", "cmd+z"])), "focus_outside_page")
            XCTAssertTrue(port.posted.isEmpty)
            XCTAssertEqual(drive(port, ["click", "--x", "5", "--y", "5"])["ok"] as? Bool, true, "pointer needs no focus")
        }
    }

    func testFocusIsReReadBeforeEachKeyDownAndText() {
        let port = firefoxPort()
        var reads = 0
        port.focusInPage = { reads += 1; return reads == 1 } // fine at plan time, in the address bar by post time
        let r = drive(port, ["type", "--text", "x"])
        XCTAssertEqual(code(r), "focus_outside_page")
        XCTAssertEqual(r["postedEvents"] as? Int, 0)
        XCTAssertTrue(port.posted.isEmpty)
    }
}

final class SiteCropTests: XCTestCase {
    func testCaptureIsCroppedToThePageAndReportsPageGeometry() {
        let port = firefoxPort()
        let r = capture(port)
        XCTAssertEqual(r["ok"] as? Bool, true, "\(r)")
        XCTAssertEqual(port.crops, [pageRect])
        XCTAssertEqual(r["bounds"] as? [String: Int], ["x": 100, "y": 130, "width": 1000, "height": 720])
        XCTAssertEqual(r["pointsWidth"] as? Int, 1000)
        XCTAssertEqual(r["pointsHeight"] as? Int, 720)
    }

    func testAnUnreadablePageAreaCapturesNothing() {
        let port = firefoxPort()
        port.page = nil
        XCTAssertEqual(code(capture(port)), "capture_failed")
        XCTAssertTrue(port.crops.isEmpty)
    }

    func testTheImageIsDiscardedWhenTheAddressChangedDuringCapture() {
        let port = firefoxPort()
        port.onCapture = { $0.address = "evil.io/x" }
        let r = capture(port)
        XCTAssertEqual(code(r), "wrong_site")
        XCTAssertNil(r["png"])
    }

    func testTheImageIsDiscardedWhenThePageMovedDuringCapture() {
        let port = firefoxPort()
        port.onCapture = { $0.page = Rect(x: 100, y: 200, width: 1000, height: 650) }
        let r = capture(port)
        XCTAssertEqual(code(r), "capture_failed")
        XCTAssertNil(r["png"])
    }

    func testAMismatchedCropShapeIsRefused() {
        let port = firefoxPort()
        port.image = CapturedImage(png: Data([1]), imageWidth: 1000, imageHeight: 800) // whole window, not the page
        XCTAssertEqual(code(capture(port)), "capture_failed")
    }

    func testActsOnAPageUseAPageSizedResizeCheck() {
        let port = firefoxPort()
        let ok = invoke(port, ["act", "--bundle", firefox, "--window", "21", "--since", "990", "--pid", "55",
                               "click", "--x", "5", "--y", "5", "--expect-width", "1000", "--expect-height", "720"],
                        within: nil)
        XCTAssertEqual(ok["ok"] as? Bool, true, "\(ok)")
        let bad = invoke(port, ["act", "--bundle", firefox, "--window", "21", "--since", "990", "--pid", "55",
                                "click", "--x", "5", "--y", "5", "--expect-width", "1000", "--expect-height", "800"],
                         within: nil)
        XCTAssertEqual(code(bad), "window_resized")
    }
}

final class PageFrameTests: XCTestCase {
    private let area = Rect(x: 100, y: 130, width: 1000, height: 720)
    private let scroll = Rect(x: 100, y: 130, width: 990, height: 700)

    func testANonEmptyWebAreaFrameIsUsedAsIs() {
        XCTAssertEqual(PageFrame.resolve(webArea: area, parentRole: "AXScrollArea", parent: scroll), area)
        XCTAssertEqual(PageFrame.resolve(webArea: area, parentRole: nil, parent: nil), area)
    }

    func testAnEmptyWebAreaFallsBackToItsScrollAreaParent() {
        let zero = Rect(x: 0, y: 0, width: 0, height: 0)
        XCTAssertEqual(PageFrame.resolve(webArea: zero, parentRole: "AXScrollArea", parent: scroll), scroll)
        XCTAssertEqual(PageFrame.resolve(webArea: nil, parentRole: "AXScrollArea", parent: scroll), scroll)
        XCTAssertEqual(PageFrame.resolve(webArea: Rect(x: 5, y: 5, width: 0, height: 9), parentRole: "AXScrollArea",
                                         parent: scroll), scroll)
    }

    func testTheFallbackNeedsAScrollAreaWithARealFrame() {
        let zero = Rect(x: 0, y: 0, width: 0, height: 0)
        XCTAssertNil(PageFrame.resolve(webArea: zero, parentRole: "AXGroup", parent: scroll))
        XCTAssertNil(PageFrame.resolve(webArea: zero, parentRole: nil, parent: scroll))
        XCTAssertNil(PageFrame.resolve(webArea: zero, parentRole: "AXScrollArea", parent: zero))
        XCTAssertNil(PageFrame.resolve(webArea: zero, parentRole: "AXScrollArea", parent: nil))
        XCTAssertNil(PageFrame.resolve(webArea: nil, parentRole: "AXScrollArea",
                                       parent: Rect(x: 0, y: 0, width: -3, height: 10)))
        XCTAssertNil(PageFrame.resolve(webArea: nil, parentRole: nil, parent: nil))
    }
}
