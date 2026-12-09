// SOLUSDEV-331 (sol-drive.md §2.3 `occluded`): which on-screen windows a click
// at their point would land on. The window server's software cursor sits at the
// pointer while the screen is recorded and passes every click through.
public enum HitTest {
    /// The largest window still taken for the cursor (macOS cursors reach 256 pt when enlarged).
    static let maxCursorEdge = 256.0

    /// Names are chosen by the app, so the cursor is passed through only when the real
    /// WindowServer process owns it and it is cursor-sized (security review, SOLUSDEV-331).
    public static func takesClicks(owner: String?, name: String?, alpha: Double?,
                                   ownedByWindowServer: Bool, size: (width: Double, height: Double)) -> Bool {
        if (alpha ?? 1) <= 0 { return false }
        let isCursor = ownedByWindowServer && owner == "Window Server" && name == "Cursor"
            && size.width <= maxCursorEdge && size.height <= maxCursorEdge
        return !isCursor
    }
}
