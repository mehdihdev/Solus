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
    port.image = CapturedImage(png: Data([0x89, 0x50]), imageWidth: 1000, imageHeight: 800)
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
        let r = drive(port, ["click", "--x", "500", "--y", "300"]) // global (600, 350): inside page
        XCTAssertEqual(r["ok"] as? Bool, true, "\(r)")
        XCTAssertEqual(port.posted.count, 3)
    }

    func testWrongHostRefusesBeforeAnyActionForEveryVerb() {
        for verb in [["click", "--x", "500", "--y", "300"], ["move", "--x", "500", "--y", "300"],
                     ["scroll", "--x", "500", "--y", "300", "--dy", "3"], ["key", "--chord", "cmd+z"],
                     ["type", "--text", "hi"], ["wait", "--ms", "10"],
                     ["drag", "--x", "500", "--y", "300", "--to-x", "600", "--to-y", "400"]] {
            for address in [nil, "evil.io/x", "http://cad.onshape.com/x"] {
                let port = firefoxPort(address: address)
                XCTAssertEqual(code(drive(port, verb)), "wrong_site", "\(verb) \(address ?? "nil")")
                XCTAssertTrue(port.posted.isEmpty)
            }
        }
    }

    func testPointerTargetsOutsideThePageAreRefused() {
        // address bar y=80, tab strip y=60, the page's top edge is 130 (global) = 80 window-relative.
        for (x, y) in [(500, 30), (500, 10), (500, 79), (-1, 300), (1000, 300), (500, 800)] {
            // y 10 is the title bar (window_chrome); the rest are tabs, address bar or off the window.
            let port = firefoxPort()
            let r = drive(port, ["click", "--x", "\(x)", "--y", "\(y)"])
            XCTAssertTrue(["outside_page", "out_of_bounds", "window_chrome"].contains(code(r) ?? ""), "\(x),\(y) \(r)")
            XCTAssertTrue(port.posted.isEmpty)
        }
        let port = firefoxPort()
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "79"])), "outside_page")
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "40"])), "outside_page") // tab strip
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "10"])), "window_chrome") // title bar first
    }

    func testEveryPointerVerbMustStayOnThePage() {
        for verb in [["move", "--x", "500", "--y", "75"], ["scroll", "--x", "500", "--y", "75", "--dy", "3"],
                     ["drag", "--x", "500", "--y", "300", "--to-x", "500", "--to-y", "75"],
                     ["drag", "--x", "500", "--y", "75", "--to-x", "500", "--to-y", "300"]] {
            let port = firefoxPort()
            XCTAssertEqual(code(drive(port, verb)), "outside_page", "\(verb)")
            XCTAssertTrue(port.posted.isEmpty)
        }
    }

    func testAnUnreadablePageAreaRefusesPointerVerbsButNotKeys() {
        let port = firefoxPort()
        port.page = nil
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "300"])), "outside_page")
        XCTAssertEqual(drive(port, ["key", "--chord", "cmd+z"])["ok"] as? Bool, true)
    }

    func testTypingIsRefusedOnSensitivePagesAndStillNeedsASecureCheck() {
        for path in ["signin", "signup", "user/developer", "account/x", "billing", "appstore/y", "oauth/z"] {
            let port = firefoxPort(address: "cad.onshape.com/\(path)")
            for verb in [["type", "--text", "hi"], ["key", "--chord", "return"]] {
                XCTAssertEqual(code(drive(port, verb)), "sensitive_page", "\(path) \(verb)")
            }
            XCTAssertTrue(port.posted.isEmpty)
            XCTAssertEqual(drive(port, ["move", "--x", "500", "--y", "300"])["ok"] as? Bool, true, "pointer is fine")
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
        let r = drive(port, ["click", "--x", "500", "--y", "300"])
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
        XCTAssertEqual(code(drive(port, ["click", "--x", "500", "--y", "300"])), "occluded")
        let busy = firefoxPort()
        busy.idle = 0.5
        XCTAssertEqual(code(drive(busy, ["click", "--x", "500", "--y", "300"])), "user_active")
    }
}
