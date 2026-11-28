// SOLUSDEV-330 P5 (decision 24): the main window's permission handler decides
// media only — the camera, video only, for the app's own renderer in its main
// window's top frame. Screen capture is refused to every window and frame.
// Every other permission keeps today's default (granted).
import { describe, expect, it } from 'vitest'
import {
  cameraRequestAllowed,
  installCameraPermission,
  type CameraPermissionDeps
} from './cameraPermission'

const DEV_BASE = 'http://localhost:5173'
const PACKAGED_BASE = 'file:///opt/app/resources/app.asar/out/renderer/index.html'

const mainContents = { id: 1 } as unknown as Electron.WebContents
const solContents = { id: 2 } as unknown as Electron.WebContents

function deps(
  base = DEV_BASE,
  main: Electron.WebContents | null = mainContents
): CameraPermissionDeps {
  return { mainContents: () => main, rendererBase: () => base }
}

type CameraInput = Parameters<typeof cameraRequestAllowed>[0]

function camera(overrides: Partial<CameraInput> = {}): CameraInput {
  return {
    contents: mainContents as unknown,
    isMainFrame: true,
    requestingUrl: `${DEV_BASE}/#/bench`,
    permission: 'media',
    mediaTypes: ['video'] as readonly string[] | undefined,
    ...overrides
  }
}

describe('cameraRequestAllowed', () => {
  it('grants video to the main window on the dev URL', () => {
    expect(cameraRequestAllowed(camera(), deps())).toBe(true)
  })

  it('grants video to the main window on the packaged URL', () => {
    const input = camera({ requestingUrl: `${PACKAGED_BASE}#/bench` })
    expect(cameraRequestAllowed(input, deps(PACKAGED_BASE))).toBe(true)
  })

  it('denies the SOL window by identity though its URL passes', () => {
    const input = camera({ contents: solContents, requestingUrl: `${DEV_BASE}/#/sol-window` })
    expect(cameraRequestAllowed(input, deps())).toBe(false)
  })

  it('denies audio', () => {
    expect(cameraRequestAllowed(camera({ mediaTypes: ['audio'] }), deps())).toBe(false)
  })

  it('denies video and audio together', () => {
    expect(cameraRequestAllowed(camera({ mediaTypes: ['video', 'audio'] }), deps())).toBe(false)
  })

  it('denies an empty media list', () => {
    expect(cameraRequestAllowed(camera({ mediaTypes: [] }), deps())).toBe(false)
  })

  it('denies when the media types are not stated', () => {
    expect(cameraRequestAllowed(camera({ mediaTypes: undefined }), deps())).toBe(false)
  })

  it('denies a sub-frame', () => {
    expect(cameraRequestAllowed(camera({ isMainFrame: false }), deps())).toBe(false)
  })

  it('denies another URL that only starts like the renderer', () => {
    const input = camera({ requestingUrl: 'http://localhost:5173.evil.test/#/bench' })
    expect(cameraRequestAllowed(input, deps())).toBe(false)
  })

  it('denies an empty URL', () => {
    expect(cameraRequestAllowed(camera({ requestingUrl: '' }), deps())).toBe(false)
  })

  it('denies every media request when there is no main window', () => {
    expect(cameraRequestAllowed(camera(), deps(DEV_BASE, null))).toBe(false)
    expect(cameraRequestAllowed(camera({ contents: null }), deps(DEV_BASE, null))).toBe(false)
  })

  it('answers null for a permission that is neither media nor screen capture', () => {
    expect(cameraRequestAllowed(camera({ permission: 'notifications' }), deps())).toBeNull()
  })

  it('refuses screen capture to every window and frame (decision 24)', () => {
    const asked = { permission: 'display-capture', mediaTypes: undefined }
    expect(cameraRequestAllowed(camera(asked), deps())).toBe(false)
    expect(cameraRequestAllowed(camera({ ...asked, contents: solContents }), deps())).toBe(false)
    expect(cameraRequestAllowed(camera({ ...asked, isMainFrame: false }), deps())).toBe(false)
    expect(cameraRequestAllowed(camera({ ...asked, mediaTypes: ['video'] }), deps())).toBe(false)
  })
})

type RequestHandler = (
  contents: unknown,
  permission: string,
  callback: (granted: boolean) => void,
  details: Record<string, unknown>
) => void
type CheckHandler = (
  contents: unknown,
  permission: string,
  requestingOrigin: string,
  details: Record<string, unknown>
) => boolean

/** A fake session that keeps the two handlers it is given. */
function installed(d: CameraPermissionDeps = deps()): {
  request: RequestHandler
  check: CheckHandler
} {
  const kept: { request?: RequestHandler; check?: CheckHandler } = {}
  const session = {
    setPermissionRequestHandler: (handler: RequestHandler | null) => {
      kept.request = handler ?? undefined
    },
    setPermissionCheckHandler: (handler: CheckHandler | null) => {
      kept.check = handler ?? undefined
    }
  }
  installCameraPermission(session as unknown as Parameters<typeof installCameraPermission>[0], d)
  if (!kept.request || !kept.check) throw new Error('both handlers must be installed')
  return { request: kept.request, check: kept.check }
}

function requestAnswer(
  request: RequestHandler,
  contents: unknown,
  permission: string,
  details: Record<string, unknown>
): boolean[] {
  const answers: boolean[] = []
  request(contents, permission, (granted) => answers.push(granted), details)
  return answers
}

const mediaDetails = {
  isMainFrame: true,
  requestingUrl: `${DEV_BASE}/#/bench`,
  mediaTypes: ['video']
}

describe('installCameraPermission: the request handler', () => {
  it('grants the main window its camera', () => {
    const { request } = installed()
    expect(requestAnswer(request, mainContents, 'media', mediaDetails)).toEqual([true])
  })

  it('refuses the SOL window its camera', () => {
    const { request } = installed()
    const details = { ...mediaDetails, requestingUrl: `${DEV_BASE}/#/sol-window` }
    expect(requestAnswer(request, solContents, 'media', details)).toEqual([false])
  })

  it('refuses the microphone', () => {
    const { request } = installed()
    const details = { ...mediaDetails, mediaTypes: ['audio'] }
    expect(requestAnswer(request, mainContents, 'media', details)).toEqual([false])
  })

  it('refuses a media request whose details carry no media types', () => {
    const { request } = installed()
    const details = { isMainFrame: true, requestingUrl: `${DEV_BASE}/#/bench` }
    expect(requestAnswer(request, mainContents, 'media', details)).toEqual([false])
  })

  it('keeps granting a permission that is not media', () => {
    const { request } = installed()
    const details = { isMainFrame: false, requestingUrl: 'https://elsewhere.test/' }
    expect(requestAnswer(request, solContents, 'notifications', details)).toEqual([true])
  })

  it('refuses media with no main window', () => {
    const { request } = installed(deps(DEV_BASE, null))
    expect(requestAnswer(request, mainContents, 'media', mediaDetails)).toEqual([false])
  })

  it('refuses screen capture, even to the main window', () => {
    const { request } = installed()
    const details = { isMainFrame: true, requestingUrl: `${DEV_BASE}/#/bench` }
    expect(requestAnswer(request, mainContents, 'display-capture', details)).toEqual([false])
    expect(requestAnswer(request, solContents, 'display-capture', details)).toEqual([false])
  })
})

describe('installCameraPermission: the check handler', () => {
  const origin = DEV_BASE
  const videoCheck = { isMainFrame: true, requestingUrl: `${DEV_BASE}/#/bench`, mediaType: 'video' }

  it('answers true for the main window checking video', () => {
    const { check } = installed()
    expect(check(mainContents, 'media', origin, videoCheck)).toBe(true)
  })

  it('answers false for audio and for an unknown media type', () => {
    const { check } = installed()
    expect(check(mainContents, 'media', origin, { ...videoCheck, mediaType: 'audio' })).toBe(false)
    expect(check(mainContents, 'media', origin, { ...videoCheck, mediaType: 'unknown' })).toBe(
      false
    )
  })

  it('answers false when no media type is stated', () => {
    const { check } = installed()
    const details = { isMainFrame: true, requestingUrl: `${DEV_BASE}/#/bench` }
    expect(check(mainContents, 'media', origin, details)).toBe(false)
  })

  it('answers false for the SOL window, a sub-frame, another URL and a missing URL', () => {
    const { check } = installed()
    expect(check(solContents, 'media', origin, videoCheck)).toBe(false)
    expect(check(mainContents, 'media', origin, { ...videoCheck, isMainFrame: false })).toBe(false)
    const evil = { ...videoCheck, requestingUrl: 'http://localhost:5173.evil.test/' }
    expect(check(mainContents, 'media', origin, evil)).toBe(false)
    expect(check(mainContents, 'media', origin, { isMainFrame: true, mediaType: 'video' })).toBe(
      false
    )
  })

  it('answers false for a null webContents', () => {
    const { check } = installed()
    expect(check(null, 'media', origin, videoCheck)).toBe(false)
  })

  it('answers false for media with no main window', () => {
    const { check } = installed(deps(DEV_BASE, null))
    expect(check(mainContents, 'media', origin, videoCheck)).toBe(false)
  })

  it('answers true for any other permission', () => {
    const { check } = installed()
    expect(check(solContents, 'clipboard-read', origin, { isMainFrame: false })).toBe(true)
  })

  it('answers false for screen capture, even for the main window', () => {
    const { check } = installed()
    const details = { isMainFrame: true, requestingUrl: `${DEV_BASE}/#/bench` }
    expect(check(mainContents, 'display-capture', origin, details)).toBe(false)
    expect(check(solContents, 'display-capture', origin, { isMainFrame: false })).toBe(false)
  })
})
