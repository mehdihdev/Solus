// SOLUSDEV-330 P5 (decision 24): who may open the camera. The default session's
// permission handlers decide media only, and media is granted for one thing:
// video, asked by the main window's own renderer from its top frame. Audio, the
// SOL window, sub-frames and any other URL are refused. Screen capture
// (`display-capture`) is refused to every window and frame. Every other
// permission keeps today's default (granted); denying those app-wide is a
// later ticket.
// The checkout window keeps its own partition's deny-all handlers.
//
// Pure with injected parts: index.ts builds a BrowserWindow at import and
// cannot be unit-tested, so the rule lives here.
import { isAppRendererUrl } from '../diagnostics/diagnosticsIpc'
import { isFromWindow } from '../senderGate'

export interface CameraPermissionDeps {
  /** The main window's webContents, or null when there is none. */
  mainContents: () => Electron.WebContents | null
  /** The renderer's URL base (the dev server, or the packaged index.html). */
  rendererBase: () => string
}

interface CameraRequestInput {
  contents: unknown
  isMainFrame: boolean
  requestingUrl: string
  permission: string
  mediaTypes: readonly string[] | undefined
}

const MEDIA_PERMISSION = 'media'
/** Screen capture from a page: refused everywhere (decision 24). The app's own
 *  capture runs in the main process through desktopCapturer, not this path. */
const SCREEN_CAPTURE_PERMISSION = 'display-capture'

function isVideoOnly(mediaTypes: readonly string[] | undefined): boolean {
  return mediaTypes !== undefined && mediaTypes.length === 1 && mediaTypes[0] === 'video'
}

/** null: neither media nor screen capture (the caller keeps today's
 *  behaviour, grant). true: video only, from the main window's contents
 *  (identity), its main frame, at the app's renderer URL. false: every other
 *  media request, and screen capture for every window and frame. */
export function cameraRequestAllowed(
  input: CameraRequestInput,
  deps: CameraPermissionDeps
): boolean | null {
  if (input.permission === SCREEN_CAPTURE_PERMISSION) return false
  if (input.permission !== MEDIA_PERMISSION) return null
  const main = deps.mainContents()
  return (
    isFromWindow(input.contents, main === null ? null : { webContents: main }) &&
    input.isMainFrame &&
    isAppRendererUrl(input.requestingUrl, deps.rendererBase()) &&
    isVideoOnly(input.mediaTypes)
  )
}

type PermissionSession = Pick<
  Electron.Session,
  'setPermissionRequestHandler' | 'setPermissionCheckHandler'
>

/** Installs the request handler (media by the rule, screen capture refused,
 *  everything else granted) and the check handler (media by the same rule,
 *  video only; screen capture false; anything else true) on `session`. */
export function installCameraPermission(
  session: PermissionSession,
  deps: CameraPermissionDeps
): void {
  session.setPermissionRequestHandler((contents, permission, callback, details) => {
    const rule = cameraRequestAllowed(
      {
        contents,
        permission,
        isMainFrame: details.isMainFrame,
        requestingUrl: details.requestingUrl,
        mediaTypes: 'mediaTypes' in details ? details.mediaTypes : undefined
      },
      deps
    )
    callback(rule === null ? true : rule)
  })
  session.setPermissionCheckHandler((contents, permission, _origin, details) => {
    const rule = cameraRequestAllowed(
      {
        contents,
        permission,
        isMainFrame: details.isMainFrame,
        requestingUrl: details.requestingUrl ?? '',
        mediaTypes: details.mediaType === undefined ? undefined : [details.mediaType]
      },
      deps
    )
    return rule === null ? true : rule
  })
}
