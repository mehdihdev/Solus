// The real `SystemPort`: Accessibility, CoreGraphics event posting and window
// lists, ScreenCaptureKit capture. Kept thin — every decision is in
// SolusInputCore.Runner, which is unit-tested against a fake of this.
import AppKit
import ApplicationServices
import CoreGraphics
import ImageIO
import ScreenCaptureKit
import Security
import SolusInputCore
import UniformTypeIdentifiers

/// Stamped into `eventSourceUserData` on every event we post ("SOLUS").
let solusEventMarker: Int64 = 0x534F_4C55_53
/// A short gap between posted events so the target app sees each one.
let interEventMicros: useconds_t = 8_000
let captureTimeout: DispatchTimeInterval = .seconds(10)
/// HID event types that count as the user touching the machine.
let physicalInputTypes: [CGEventType] = [
    .mouseMoved, .leftMouseDown, .leftMouseUp, .rightMouseDown, .rightMouseUp, .otherMouseDown,
    .otherMouseUp, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged, .scrollWheel,
    .keyDown, .keyUp, .flagsChanged, .tabletPointer, .tabletProximity,
]
/// Fallback when a window's close button cannot be read.
let defaultTitleBarHeight = 28.0
/// Room below the traffic-light buttons that still belongs to the title bar.
let titleBarMargin = 4.0

/// Private HIServices call: the CG window id of an AX window element (the long-standing way to
/// tie the two together; there is no public API).
@_silgen_name("_AXUIElementGetWindow")
private func _AXUIElementGetWindow(_ element: AXUIElement, _ id: UnsafeMutablePointer<CGWindowID>) -> AXError

struct MacSystem: SystemPort {
    private let source = CGEventSource(stateID: .privateState)

    func accessibilityTrusted() -> Bool { AXIsProcessTrusted() }
    func screenRecordingAllowed() -> Bool { CGPreflightScreenCaptureAccess() }
    /// Monotonic (system uptime), like the HID idle counter it is compared with.
    func now() -> Double { ProcessInfo.processInfo.systemUptime }
    func stopRequested() -> Bool { StopSignal.shared.isRaised }

    func secondsSinceLastPhysicalInput() -> Double {
        physicalInputTypes
            .map { CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: $0) }
            .min() ?? .greatestFiniteMagnitude
    }

    /// The owner of the front-most ordinary (layer 0) window, read live from the
    /// window server — NSWorkspace.frontmostApplication is notification-backed
    /// and goes stale in a process with no run loop.
    func frontmost() -> FrontmostInfo? {
        guard let front = windowList([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
            .first(where: { ($0[kCGWindowLayer as String] as? Int) == 0 }),
            let pid = front[kCGWindowOwnerPID as String] as? pid_t,
            let app = NSRunningApplication(processIdentifier: pid), let bundle = app.bundleIdentifier
        else { return nil }
        return FrontmostInfo(
            app: AppInfo(bundleId: bundle, pid: Int(pid), name: app.localizedName ?? bundle),
            window: windowInfo(front))
    }

    /// The kernel's record of the process's cwd (PROC_PIDVNODEPATHINFO) — the
    /// same answer `lsof` gives, without running it. Same-user processes only.
    func workingDirectory(pid: Int) -> String? {
        var info = proc_vnodepathinfo()
        let size = Int32(MemoryLayout<proc_vnodepathinfo>.size)
        guard proc_pidinfo(pid_t(pid), PROC_PIDVNODEPATHINFO, 0, &info, size) == size else { return nil }
        let path = withUnsafeBytes(of: info.pvi_cdir.vip_path) { raw in
            String(decoding: raw.prefix { $0 != 0 }, as: UTF8.self)
        }
        return path.hasPrefix("/") ? resolvedPath(path) : nil
    }

    // MARK: agent (sol-drive.md §2.1)

    func ownCodeSatisfies(requirement: String) -> Bool {
        var parsed: SecRequirement?
        var code: SecCode?
        guard SecRequirementCreateWithString(requirement as CFString, [], &parsed) == errSecSuccess, let parsed,
              SecCodeCopySelf([], &code) == errSecSuccess, let code else { return false }
        return SecCodeCheckValidity(code, [], parsed) == errSecSuccess
    }

    func homeDirectory() -> String? {
        guard let entry = getpwuid(getuid()), let dir = entry.pointee.pw_dir else { return nil }
        let home = String(cString: dir)
        return home.hasPrefix("/") ? home : nil
    }

    func requestTrust() {
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue(): true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
        _ = CGRequestScreenCaptureAccess()
    }

    func resolvedPath(_ path: String) -> String? {
        guard let resolved = realpath(path, nil) else { return nil }
        defer { free(resolved) }
        return String(cString: resolved)
    }

    func window(id: UInt32) -> WindowInfo? {
        windowList([.optionIncludingWindow], CGWindowID(id)).first.flatMap(windowInfo)
    }

    /// The bound process's focused element, not the system-wide one. "No focused
    /// element" is not secure; any other AX failure is unknown (nil → secure).
    func focusedElementIsSecure(pid: Int) -> Bool? {
        let app = AXUIElementCreateApplication(pid_t(pid))
        var focused: CFTypeRef?
        let status = AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &focused)
        if status == .noValue { return false }
        guard status == .success, let element = focused, CFGetTypeID(element) == AXUIElementGetTypeID() else {
            return nil
        }
        let ax = element as! AXUIElement // type id checked above
        return [kAXRoleAttribute, kAXSubroleAttribute].contains { attribute in
            var value: CFTypeRef?
            AXUIElementCopyAttributeValue(ax, attribute as CFString, &value)
            return (value as? String) == kAXSecureTextFieldSubrole as String
        }
    }

    // MARK: browser page (ADR-041 amendment 2026-12-06)

    /// Firefox's URL bar: the toolbar text field whose DOM id is `urlbar-input`. Without
    /// any such id the window's only toolbar text field counts; two candidates, an
    /// unreadable value or a field being edited (focused) all read as nil. The title,
    /// the localized description and the page's content are never used.
    func addressFieldText(window: WindowInfo) -> String? {
        guard let ax = axWindow(for: window) else { return nil }
        var tagged: [AXUIElement] = [], toolbar: [AXUIElement] = []
        collect(ax, depth: 0, inToolbar: false, tagged: &tagged, toolbar: &toolbar)
        let candidates = tagged.isEmpty ? toolbar : tagged
        guard candidates.count == 1, let field = candidates.first,
              boolAttribute(field, kAXFocusedAttribute) != true else { return nil }
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(field, kAXValueAttribute as CFString, &value) == .success else { return nil }
        return value as? String
    }

    func pageBounds(window: WindowInfo) -> Rect? {
        guard let area = singleWebArea(window) else { return nil }
        var parent: CFTypeRef?
        let parentElement: AXUIElement? =
            AXUIElementCopyAttributeValue(area, kAXParentAttribute as CFString, &parent) == .success
            && parent.map({ CFGetTypeID($0) == AXUIElementGetTypeID() }) == true
            ? (parent as! AXUIElement) : nil // type id checked above
        func rect(_ element: AXUIElement?) -> Rect? {
            element.flatMap(frame).map { Rect(x: $0.minX, y: $0.minY, width: $0.width, height: $0.height) }
        }
        return PageFrame.resolve(webArea: rect(area),
                                 parentRole: parentElement.flatMap { stringAttribute($0, kAXRoleAttribute) },
                                 parent: rect(parentElement))
    }

    /// `AXURL` of the page; an `AXURL` (CFURL) or string value both read.
    func pageURL(window: WindowInfo) -> String? {
        guard let area = singleWebArea(window) else { return nil }
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(area, kAXURLAttribute as CFString, &value) == .success else { return nil }
        if let url = value as? URL { return url.absoluteString }
        return value as? String
    }

    /// The app's focused element has the window's single `AXWebArea` among its ancestors (or is it).
    func focusInsidePage(window: WindowInfo) -> Bool? {
        guard let area = singleWebArea(window) else { return nil }
        var focused: CFTypeRef?
        guard AXUIElementCopyAttributeValue(AXUIElementCreateApplication(pid_t(window.ownerPid)),
                                            kAXFocusedUIElementAttribute as CFString, &focused) == .success,
              let element = focused, CFGetTypeID(element) == AXUIElementGetTypeID() else { return nil }
        var current = element as! AXUIElement // type id checked above
        for _ in 0..<Self.maxAxDepth * 3 {
            if CFEqual(current, area) { return true }
            var parent: CFTypeRef?
            guard AXUIElementCopyAttributeValue(current, kAXParentAttribute as CFString, &parent) == .success,
                  let next = parent, CFGetTypeID(next) == AXUIElementGetTypeID() else { return false }
            current = next as! AXUIElement
        }
        return false
    }

    private func singleWebArea(_ window: WindowInfo) -> AXUIElement? {
        guard let ax = axWindow(for: window) else { return nil }
        var areas: [AXUIElement] = []
        collectWebAreas(ax, depth: 0, into: &areas)
        return areas.count == 1 ? areas.first : nil
    }

    private static let urlbarDomId = "urlbar-input"
    private static let maxAxDepth = 14
    private static let maxAxNodes = 4000

    private func stringAttribute(_ element: AXUIElement, _ name: String) -> String? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value as? String
    }

    private func boolAttribute(_ element: AXUIElement, _ name: String) -> Bool? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value as? Bool
    }

    private func children(_ element: AXUIElement) -> [AXUIElement] {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &value) == .success else { return [] }
        return value as? [AXUIElement] ?? []
    }

    /// Chrome only: the walk never descends into the page (`AXWebArea`).
    private func collect(_ element: AXUIElement, depth: Int, inToolbar: Bool,
                         tagged: inout [AXUIElement], toolbar: inout [AXUIElement]) {
        guard depth <= Self.maxAxDepth, tagged.count + toolbar.count < 8 else { return }
        let role = stringAttribute(element, kAXRoleAttribute)
        if role == "AXWebArea" { return }
        if role == "AXTextField" || role == "AXComboBox" {
            let id = stringAttribute(element, "AXDOMIdentifier") ?? stringAttribute(element, "AXIdentifier")
            if id == Self.urlbarDomId { tagged.append(element) } else if inToolbar { toolbar.append(element) }
        }
        let nested = inToolbar || role == "AXToolbar"
        for child in children(element) {
            collect(child, depth: depth + 1, inToolbar: nested, tagged: &tagged, toolbar: &toolbar)
        }
    }

    private func collectWebAreas(_ element: AXUIElement, depth: Int, into areas: inout [AXUIElement]) {
        guard depth <= Self.maxAxDepth, areas.count < 2 else { return }
        if stringAttribute(element, kAXRoleAttribute) == "AXWebArea" { areas.append(element); return }
        for child in children(element) { collectWebAreas(child, depth: depth + 1, into: &areas) }
    }

    /// The matching AX window's `AXDocument` (a file URL string) as a POSIX path.
    func documentPath(window: WindowInfo) -> String? {
        guard let ax = axWindow(for: window) else { return nil }
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(ax, kAXDocumentAttribute as CFString, &value) == .success,
              let text = value as? String, let url = URL(string: text), url.isFileURL else { return nil }
        let path = url.path
        return path.hasPrefix("/") ? path : nil
    }

    /// From the window's real close button when AX can find it; else 28 pt.
    func titleBarHeight(window: WindowInfo) -> Double {
        if let candidate = axWindow(for: window) {
            var button: CFTypeRef?
            guard AXUIElementCopyAttributeValue(candidate, kAXCloseButtonAttribute as CFString, &button) == .success,
                  let close = button, CFGetTypeID(close) == AXUIElementGetTypeID(),
                  let closeFrame = frame(close as! AXUIElement) // type id checked above
            else { return defaultTitleBarHeight }
            return max(defaultTitleBarHeight, closeFrame.maxY - window.bounds.y + titleBarMargin)
        }
        return defaultTitleBarHeight
    }

    func capture(window: WindowInfo, maxEdge: Int) throws -> CapturedImage {
        try capture(window: window, crop: nil, maxEdge: maxEdge)
    }

    func capturePage(window: WindowInfo, page: Rect, maxEdge: Int) throws -> CapturedImage {
        try capture(window: window, crop: page, maxEdge: maxEdge)
    }

    /// `crop` is in global points; the stream's `sourceRect` is relative to the window's top-left.
    private func capture(window: WindowInfo, crop: Rect?, maxEdge: Int) throws -> CapturedImage {
        let done = DispatchSemaphore(value: 0)
        var outcome: Result<CGImage, Error> = .failure(CaptureError("capture timed out"))
        Task {
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
                guard let target = content.windows.first(where: { $0.windowID == window.id }) else {
                    throw CaptureError("the window is not shareable")
                }
                let filter = SCContentFilter(desktopIndependentWindow: target)
                let scale = Double(filter.pointPixelScale)
                let area = crop.map { CGRect(x: $0.x - window.bounds.x, y: $0.y - window.bounds.y,
                                             width: $0.width, height: $0.height) }
                let width = Double(area?.width ?? target.frame.width) * scale
                let height = Double(area?.height ?? target.frame.height) * scale
                let fit = min(1, Double(maxEdge) / max(width, height, 1))
                let config = SCStreamConfiguration()
                config.width = max(1, Int(width * fit))
                config.height = max(1, Int(height * fit))
                if let area { config.sourceRect = area }
                config.showsCursor = false
                config.ignoreShadowsSingleWindow = true // the image must be exactly the window
                outcome = .success(try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config))
            } catch {
                outcome = .failure(error)
            }
            done.signal()
        }
        guard done.wait(timeout: .now() + captureTimeout) == .success else { throw CaptureError("capture timed out") }
        let image = try outcome.get()
        return CapturedImage(png: try png(image), imageWidth: image.width, imageHeight: image.height)
    }

    func topWindow(at point: Point) -> UInt32? {
        // Front-to-back, every layer (menus, floating panels, Solus's own
        // windows): the first visible window containing the point is the one a
        // click would hit. Fully transparent windows and the software cursor are not hit.
        let probe = CGPoint(x: point.x, y: point.y)
        return windowList([.optionOnScreenOnly], kCGNullWindowID).first { entry in
            guard let dict = entry[kCGWindowBounds as String] as? NSDictionary,
                  let rect = CGRect(dictionaryRepresentation: dict as CFDictionary),
                  rect.contains(probe),
                  HitTest.takesClicks(owner: entry[kCGWindowOwnerName as String] as? String,
                                      name: entry[kCGWindowName as String] as? String,
                                      alpha: entry[kCGWindowAlpha as String] as? Double,
                                      ownedByWindowServer: isWindowServer(entry[kCGWindowOwnerPID as String] as? Int32),
                                      size: (Double(rect.width), Double(rect.height)))
            else { return false }
            return true
        }.flatMap { $0[kCGWindowNumber as String] as? UInt32 }
    }

    func post(_ event: SyntheticEvent, toPid pid: Int?) {
        switch event {
        case .sleep(let ms):
            usleep(useconds_t(ms) * 1_000)
            return
        case .text(let text):
            // Unicode text in small chunks (one key-down/up pair each), split on
            // character boundaries so a surrogate pair or emoji is never cut.
            for chunk in textChunks(text) {
                for down in [true, false] {
                    let e = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: down)
                    e?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
                    send(e, toPid: pid)
                }
            }
            return
        default:
            send(cgEvent(for: event), toPid: pid)
        }
    }

    // MARK: private

    private func cgEvent(for event: SyntheticEvent) -> CGEvent? {
        func mouse(_ type: CGEventType, _ p: Point, _ button: CGMouseButton = .left) -> CGEvent? {
            CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: CGPoint(x: p.x, y: p.y),
                    mouseButton: button)
        }
        switch event {
        case .mouseMove(let p): return mouse(.mouseMoved, p)
        case .mouseDrag(let p): return mouse(.leftMouseDragged, p)
        case .mouseDown(let b, let p, let clicks):
            let e = b == .left ? mouse(.leftMouseDown, p) : mouse(.rightMouseDown, p, .right)
            e?.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
            return e
        case .mouseUp(let b, let p, let clicks):
            let e = b == .left ? mouse(.leftMouseUp, p) : mouse(.rightMouseUp, p, .right)
            e?.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
            return e
        case .scroll(let at, let dx, let dy):
            let e = CGEvent(scrollWheelEvent2Source: source, units: .line, wheelCount: 2,
                            wheel1: Int32(dy), wheel2: Int32(dx), wheel3: 0)
            e?.location = CGPoint(x: at.x, y: at.y) // the hit-tested point, not wherever the cursor is
            return e
        case .keyDown(let code, let modifiers), .keyUp(let code, let modifiers):
            let down: Bool
            if case .keyDown = event { down = true } else { down = false }
            let e = CGEvent(keyboardEventSource: source, virtualKey: CGKeyCode(code), keyDown: down)
            e?.flags = flags(modifiers)
            return e
        case .text, .sleep:
            return nil
        }
    }

    /// Keyboard and text go straight to the bound process, so a focus change
    /// between the check and the post cannot redirect a keystroke.
    private func send(_ event: CGEvent?, toPid pid: Int?) {
        guard let event else { return }
        event.setIntegerValueField(.eventSourceUserData, value: solusEventMarker)
        if let pid { event.postToPid(pid_t(pid)) } else { event.post(tap: .cghidEventTap) }
        usleep(interEventMicros)
    }

    private func flags(_ modifiers: Set<Modifier>) -> CGEventFlags {
        var flags: CGEventFlags = []
        if modifiers.contains(.command) { flags.insert(.maskCommand) }
        if modifiers.contains(.shift) { flags.insert(.maskShift) }
        if modifiers.contains(.option) { flags.insert(.maskAlternate) }
        if modifiers.contains(.control) { flags.insert(.maskControl) }
        return flags
    }

    private func windowList(_ options: CGWindowListOption, _ relativeTo: CGWindowID) -> [[String: Any]] {
        (CGWindowListCopyWindowInfo(options, relativeTo) as? [[String: Any]]) ?? []
    }

    private func windowInfo(_ entry: [String: Any]) -> WindowInfo? {
        guard let number = entry[kCGWindowNumber as String] as? UInt32,
              let pid = entry[kCGWindowOwnerPID as String] as? pid_t,
              let boundsDict = entry[kCGWindowBounds as String] as? NSDictionary,
              let rect = CGRect(dictionaryRepresentation: boundsDict as CFDictionary)
        else { return nil }
        return WindowInfo(
            id: number,
            title: entry[kCGWindowName as String] as? String ?? "",
            bounds: Rect(x: rect.minX, y: rect.minY, width: rect.width, height: rect.height),
            ownerBundleId: NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? "",
            ownerPid: Int(pid),
            onScreen: entry[kCGWindowIsOnscreen as String] as? Bool ?? false)
    }

    private func textChunks(_ text: String) -> [[UniChar]] {
        var chunks: [[UniChar]] = []
        var current: [UniChar] = []
        for character in text {
            let units = Array(String(character).utf16)
            if !current.isEmpty, current.count + units.count > 16 {
                chunks.append(current)
                current = []
            }
            current += units
        }
        if !current.isEmpty { chunks.append(current) }
        return chunks
    }

    private func frame(_ element: AXUIElement) -> CGRect? {
        var position: CFTypeRef?
        var size: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXPositionAttribute as CFString, &position) == .success,
              AXUIElementCopyAttributeValue(element, kAXSizeAttribute as CFString, &size) == .success,
              let p = position, let s = size else { return nil }
        var origin = CGPoint.zero
        var extent = CGSize.zero
        guard AXValueGetValue(p as! AXValue, .cgPoint, &origin), // AX position/size are AXValues
              AXValueGetValue(s as! AXValue, .cgSize, &extent) else { return nil }
        return CGRect(origin: origin, size: extent)
    }

    /// The process's AX window whose private window id equals the CG window id exactly. Two windows
    /// at the same spot are never confused; no exact match (or an unreadable id) is nil.
    private func axWindow(for window: WindowInfo) -> AXUIElement? {
        var windows: CFTypeRef?
        guard AXUIElementCopyAttributeValue(AXUIElementCreateApplication(pid_t(window.ownerPid)),
                                            kAXWindowsAttribute as CFString, &windows) == .success,
              let list = windows as? [AXUIElement] else { return nil }
        let matches = list.filter { element in
            var id: CGWindowID = 0
            return _AXUIElementGetWindow(element, &id) == .success && id == window.id
        }
        return matches.count == 1 ? matches.first : nil
    }

    private func png(_ image: CGImage) throws -> Data {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil)
        else { throw CaptureError("png encoder unavailable") }
        CGImageDestinationAddImage(destination, image, nil)
        guard CGImageDestinationFinalize(destination) else { throw CaptureError("png encoding failed") }
        return data as Data
    }
}

/// The window server's own binary: a window's owner name is the app's to choose, its pid is not.
/// (`Resources` is a symlink into `Versions/A`, which is what the kernel reports.)
private let windowServerPath = URL(fileURLWithPath: "/System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer")
    .resolvingSymlinksInPath().path

private func isWindowServer(_ pid: Int32?) -> Bool {
    guard let pid else { return false }
    var buffer = [CChar](repeating: 0, count: Int(MAXPATHLEN))
    guard proc_pidpath(pid, &buffer, UInt32(buffer.count)) > 0 else { return false }
    return String(cString: buffer) == windowServerPath
}
