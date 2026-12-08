// SOLUSDEV-331 (sol-drive.md §2.3 `occluded`): which on-screen windows a click
// at their point would land on. The window server's software cursor sits at the
// pointer while the screen is recorded and passes every click through.
public enum HitTest {
    public static func takesClicks(owner: String?, name: String?, alpha: Double?) -> Bool {
        if (alpha ?? 1) <= 0 { return false }
        return !(owner == "Window Server" && name == "Cursor")
    }
}
