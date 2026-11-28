// SOLUSDEV-330 P5 (ruling 10): a dev-only fake camera. When the app is not
// packaged and SOLUS_DEV_FAKE_CAMERA_FILE names an absolute path to a regular
// .y4m or .mjpeg file, Chromium's fake capture device plays that file as the
// camera (the by-hand proof under a virtual display). A packaged build never
// takes it, whatever the environment says. Must run before app ready.
import { statSync } from 'node:fs'
import { extname, isAbsolute } from 'node:path'

export const FAKE_CAMERA_ENV = 'SOLUS_DEV_FAKE_CAMERA_FILE'

const FAKE_CAMERA_SUFFIXES: readonly string[] = ['.y4m', '.mjpeg']

interface FakeCaptureInput {
  isPackaged: boolean
  env: Record<string, string | undefined>
  isFile: (path: string) => boolean
}

/** The file the fake camera may play, or null when none may be used. */
function fakeCameraFile(input: FakeCaptureInput): string | null {
  if (input.isPackaged) return null
  const path = input.env[FAKE_CAMERA_ENV]
  if (!path || !isAbsolute(path)) return null
  if (!FAKE_CAMERA_SUFFIXES.includes(extname(path).toLowerCase())) return null
  return input.isFile(path) ? path : null
}

/** Appends Chromium's fake-capture switches when allowed; returns whether it did. */
export function applyFakeCapture(
  commandLine: { appendSwitch(name: string, value?: string): void },
  input: FakeCaptureInput
): boolean {
  const path = fakeCameraFile(input)
  if (path === null) return false
  commandLine.appendSwitch('use-fake-device-for-media-stream')
  commandLine.appendSwitch('use-file-for-fake-video-capture', path)
  return true
}

/** True for a regular file; false for a directory, a missing path or any error. */
export function isRegularFile(path: string): boolean {
  try {
    return statSync(path).isFile()
  } catch {
    return false
  }
}
