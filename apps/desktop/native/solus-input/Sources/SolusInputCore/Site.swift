// Site-bound driving (ADR-041 amendment 2026-12-06, SOLUSDEV-331; sol-drive.md §2.2):
// Firefox is drivable only while its address field says https://cad.onshape.com.
import Foundation

/// An address-field value reduced to the host and path the policy needs. The value is
/// untrusted display text, so anything but a plain `[https://]allowed-host[/path]` is refused.
public struct SiteAddress: Equatable {
    public let host: String
    public let path: String

    /// Pages where key input is refused: sign-in, account, billing, app store, OAuth.
    static let sensitivePrefixes = ["/signin", "/signup", "/user", "/account", "/billing", "/appstore", "/oauth"]

    /// `requireHttps`: the value is a URL (AXURL), so an explicit `https://` is mandatory; bare
    /// display text is accepted only as the fallback when no URL is readable.
    public static func parse(_ value: String, host allowed: String, requireHttps: Bool = false) -> SiteAddress? {
        let text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.unicodeScalars.allSatisfy(isPlain) else { return nil }
        var rest = Substring(text)
        if requireHttps, !text.lowercased().hasPrefix("https://") { return nil }
        if let marker = rest.range(of: "://"), rest[..<marker.lowerBound].allSatisfy(\.isLetter) {
            guard rest[..<marker.lowerBound].lowercased() == "https" else { return nil }
            rest = rest[marker.upperBound...]
        }
        let end = rest.firstIndex { "/?#".contains($0) } ?? rest.endIndex
        // Exact match on the lowercased authority: userinfo, port, trailing dot, subdomains and
        // lookalikes all differ from the allowed host.
        let authority = rest[..<end].lowercased()
        guard authority == allowed.lowercased() else { return nil }
        return SiteAddress(host: authority, path: String(rest[end...]))
    }

    /// The path, ignoring query and fragment, percent-decoded, dot-segments resolved.
    public var isSensitive: Bool {
        let raw = path.prefix { !"?#".contains($0) }
        guard let decoded = String(raw).removingPercentEncoding else { return true }
        var segments: [Substring] = []
        for segment in decoded.lowercased().split(separator: "/", omittingEmptySubsequences: true) {
            if segment == ".." { _ = segments.popLast() } else if segment != "." { segments.append(segment) }
        }
        let normalized = "/" + segments.joined(separator: "/")
        return Self.sensitivePrefixes.contains { normalized.hasPrefix($0) }
    }

    /// No whitespace, control or format characters anywhere in the value.
    private static func isPlain(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.properties.generalCategory {
        case .control, .format, .privateUse, .unassigned, .surrogate, .lineSeparator, .paragraphSeparator, .spaceSeparator:
            return false
        default: return true
        }
    }
}

/// The apps that are drivable on one site only, by exact bundle id. The host is compiled in.
public enum SiteBoundApps {
    public static let onshapeHost = "cad.onshape.com"
    static let hosts: [String: String] = ["org.mozilla.firefox": onshapeHost]

    public static func host(for bundleId: String) -> String? {
        hosts.first { Array($0.key.utf8) == Array(bundleId.utf8) }?.value
    }
}

/// Firefox exposes its `AXWebArea` with a zero frame on some builds; the page's real rectangle
/// is then its direct `AXScrollArea` parent's. Anything else is unreadable (fail closed).
public enum PageFrame {
    public static func resolve(webArea: Rect?, parentRole: String?, parent: Rect?) -> Rect? {
        if let webArea, isUsable(webArea) { return webArea }
        guard parentRole == "AXScrollArea", let parent, isUsable(parent) else { return nil }
        return parent
    }

    static func isUsable(_ rect: Rect) -> Bool { rect.width > 0 && rect.height > 0 }
}
