// SOLUSDEV-330 P5 (ruling 10): a dev-only fake camera fed from a video file,
// for the by-hand proof under a virtual display. Never in a packaged build.
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import { FAKE_CAMERA_ENV, applyFakeCapture, isRegularFile } from './fakeCapture'

interface Appended {
  name: string
  value?: string
}

function recordingCommandLine(): {
  appendSwitch(name: string, value?: string): void
  appended: Appended[]
} {
  const appended: Appended[] = []
  return {
    appended,
    appendSwitch: (name, value) => {
      appended.push(value === undefined ? { name } : { name, value })
    }
  }
}

const FILE = '/home/dev/clips/bench.y4m'

function run(
  value: string | undefined,
  options: { isPackaged?: boolean; isFile?: (path: string) => boolean } = {}
): { applied: boolean; appended: Appended[] } {
  const commandLine = recordingCommandLine()
  const applied = applyFakeCapture(commandLine, {
    isPackaged: options.isPackaged ?? false,
    env: { [FAKE_CAMERA_ENV]: value },
    isFile: options.isFile ?? (() => true)
  })
  return { applied, appended: commandLine.appended }
}

describe('applyFakeCapture', () => {
  it('names the variable it reads', () => {
    expect(FAKE_CAMERA_ENV).toBe('SOLUS_DEV_FAKE_CAMERA_FILE')
  })

  it('appends the fake device and its file for an absolute .y4m file', () => {
    expect(run(FILE)).toEqual({
      applied: true,
      appended: [
        { name: 'use-fake-device-for-media-stream' },
        { name: 'use-file-for-fake-video-capture', value: FILE }
      ]
    })
  })

  it('appends for an absolute .mjpeg file', () => {
    const path = '/home/dev/clips/bench.mjpeg'
    const { applied, appended } = run(path)
    expect(applied).toBe(true)
    expect(appended[1]).toEqual({ name: 'use-file-for-fake-video-capture', value: path })
  })

  it('asks whether the named path is a regular file', () => {
    const asked: string[] = []
    run(FILE, { isFile: (path) => (asked.push(path), true) })
    expect(asked).toEqual([FILE])
  })

  it('appends nothing in a packaged build, whatever the environment says', () => {
    expect(run(FILE, { isPackaged: true })).toEqual({ applied: false, appended: [] })
  })

  it('appends nothing when the variable is unset or empty', () => {
    expect(run(undefined)).toEqual({ applied: false, appended: [] })
    expect(run('')).toEqual({ applied: false, appended: [] })
  })

  it('appends nothing for a relative path', () => {
    expect(run('clips/bench.y4m')).toEqual({ applied: false, appended: [] })
  })

  it('appends nothing for a missing file', () => {
    expect(run(FILE, { isFile: () => false })).toEqual({ applied: false, appended: [] })
  })

  it('appends nothing for another suffix', () => {
    expect(run('/home/dev/clips/bench.mp4')).toEqual({ applied: false, appended: [] })
    expect(run('/home/dev/clips/bench.y4m.txt')).toEqual({ applied: false, appended: [] })
  })
})

describe('isRegularFile', () => {
  let dir: string | null = null

  afterEach(() => {
    if (dir !== null) rmSync(dir, { recursive: true, force: true })
    dir = null
  })

  it('is true for a file, false for its directory and for a missing path', () => {
    dir = mkdtempSync(join(tmpdir(), 'solus-fake-capture-'))
    const file = join(dir, 'bench.y4m')
    writeFileSync(file, 'YUV4MPEG2 W2 H2 F15:1\n')
    expect(isRegularFile(file)).toBe(true)
    expect(isRegularFile(dir)).toBe(false)
    expect(isRegularFile(join(dir, 'missing.y4m'))).toBe(false)
  })
})
