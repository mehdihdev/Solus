// SOLUSDEV-330 P5C-03: the bench's media install in the main process. Decision
// 24's permission handlers first, unchanged; then one IPC channel that answers
// the main window's bench page which cameras answer the bindings it holds.
// Gated, input-checked, rate-bounded, never thrown across IPC, and nothing
// from the renderer ever becomes a path. Everything is injected: no Electron,
// no real /sys.
import { describe, expect, it } from 'vitest'
import { installCameraPermission } from './cameraPermission'
import {
  CP_ASK_WINDOW_MS,
  CP_FRESH_MS,
  CP_REUSE_MS,
  benchSenderAllowed,
  installBenchMedia,
  type BenchMediaDeps
} from './benchMedia'
import { answerOf, readCameraFacts, type SysfsReader } from './cameraPorts'
import { CAMERAS_HERE_CHANNEL } from './cameraPorts.types'

const BMT_BASE = 'http://localhost:5173'
const BMT_ROOT = '/fake/sys'
const BMT_CLASS = `${BMT_ROOT}/class/video4linux`
const BMT_USB = `${BMT_ROOT}/devices/usb1/1-2`
const BMT_NODE = `${BMT_USB}/1-2:1.0/video4linux/video0`
const BMT_FILES: Readonly<Record<string, string>> = {
  [`${BMT_NODE}/name`]: 'Desk Cam\n',
  [`${BMT_USB}/idVendor`]: '046d\n',
  [`${BMT_USB}/idProduct`]: '0825\n',
  [`${BMT_USB}/serial`]: 'SN123\n'
}
const BMT_DIRS: ReadonlySet<string> = new Set([BMT_ROOT, BMT_CLASS, BMT_USB, BMT_NODE])

interface BmtReader extends SysfsReader {
  seen: string[]
  reads: () => number
  hold: () => () => void
  failWith: (err: unknown) => void
}

/** An in-memory sysfs tree with one camera; records every path; can hold or fail a read. */
function bmtReader(): BmtReader {
  const seen: string[] = []
  let reads = 0
  let gate: Promise<void> | null = null
  let failure: unknown = null
  return {
    seen,
    reads: () => reads,
    hold: () => {
      let release = (): void => undefined
      gate = new Promise((resolve) => (release = resolve))
      return () => {
        gate = null
        release()
      }
    },
    failWith: (err) => (failure = err),
    list: async (dir) => {
      seen.push(dir)
      reads += 1
      if (gate) await gate
      if (failure !== null) throw failure
      return dir === BMT_CLASS ? ['video0'] : []
    },
    resolve: async (path) => {
      seen.push(path)
      if (path === `${BMT_CLASS}/video0`) return BMT_NODE
      return path in BMT_FILES || BMT_DIRS.has(path) ? path : null
    },
    read: async (path, max) => (seen.push(path), BMT_FILES[path]?.slice(0, max) ?? null),
    isFile: async (path) => (seen.push(path), path in BMT_FILES)
  }
}

const bmtMainFrame = { url: `${BMT_BASE}/#/bench` }
const bmtMain = { id: 1, mainFrame: bmtMainFrame } as unknown as Electron.WebContents
const bmtOk = { sender: bmtMain, senderFrame: bmtMainFrame }

type BmtHandler = (event: unknown, ...args: unknown[]) => Promise<unknown>
type BmtPermission = (...args: unknown[]) => unknown

interface BmtRig {
  ask: (input: unknown, event?: unknown, ...extra: unknown[]) => Promise<unknown>
  reader: BmtReader
  warned: string[]
  order: string[]
  request: BmtPermission
  check: BmtPermission
  clock: { t: number }
}

function bmtFakeSession(order: string[], kept: Record<string, BmtPermission>): unknown {
  return {
    setPermissionRequestHandler: (h: BmtPermission) => (order.push('request'), (kept.request = h)),
    setPermissionCheckHandler: (h: BmtPermission) => (order.push('check'), (kept.check = h))
  }
}

function bmtInstall(overrides: Partial<BenchMediaDeps> = {}): BmtRig {
  const order: string[] = []
  const kept: Record<string, BmtPermission> = {}
  const handlers = new Map<string, BmtHandler>()
  const reader = bmtReader()
  const warned: string[] = []
  const clock = { t: 10_000 }
  const ipc = {
    handle: (channel: string, fn: BmtHandler) => (order.push('handle'), handlers.set(channel, fn))
  }
  installBenchMedia(bmtFakeSession(order, kept) as never, ipc as never, {
    mainContents: () => bmtMain,
    rendererBase: () => BMT_BASE,
    platform: 'linux',
    sysRoot: BMT_ROOT,
    sysfs: reader,
    now: () => clock.t,
    warn: (line) => warned.push(line),
    ...overrides
  })
  const handler = handlers.get(CAMERAS_HERE_CHANNEL)
  if (!handler || handlers.size !== 1) throw new Error('one handler on the channel')
  return {
    ask: (input, event = bmtOk, ...extra) => handler(event, input, ...extra),
    reader,
    warned,
    order,
    request: kept.request as BmtPermission,
    check: kept.check as BmtPermission,
    clock
  }
}

const BMT_REFUSED = { ok: false, reason: 'refused' }
const BMT_SN = { bindings: ['SN123'] }
const BMT_DESK = {
  ok: true,
  cameras: [{ label: 'Desk Cam (046d:0825)', port: '1-2', claims: [0], sameLabel: 1 }],
  unclaimed: 0
}

function bmtRequestAnswer(request: BmtPermission, permission: string, media: string): unknown[] {
  const answers: unknown[] = []
  const details = { isMainFrame: true, requestingUrl: `${BMT_BASE}/#/bench`, mediaTypes: [media] }
  request(bmtMain, permission, (granted: unknown) => answers.push(granted), details)
  return answers
}

describe('installBenchMedia: decision 24 first, unchanged', () => {
  it('installs the same two permission handlers before the one channel', () => {
    const rig = bmtInstall()
    expect(rig.order).toEqual(['request', 'check', 'handle'])
    const kept: Record<string, BmtPermission> = {}
    installCameraPermission(bmtFakeSession([], kept) as never, {
      mainContents: () => bmtMain,
      rendererBase: () => BMT_BASE
    })
    for (const media of ['video', 'audio']) {
      const expected = bmtRequestAnswer(kept.request as BmtPermission, 'media', media)
      expect(bmtRequestAnswer(rig.request, 'media', media)).toEqual(expected)
      const details = { isMainFrame: true, requestingUrl: `${BMT_BASE}/#/bench`, mediaType: media }
      expect(rig.check(bmtMain, 'media', '', details)).toBe(
        (kept.check as BmtPermission)(bmtMain, 'media', '', details)
      )
    }
    expect(bmtRequestAnswer(rig.request, 'media', 'video')).toEqual([true])
    expect(bmtRequestAnswer(rig.request, 'media', 'audio')).toEqual([false])
  })

  it('keeps both permission handlers when the channel cannot be registered', () => {
    const order: string[] = []
    const kept: Record<string, BmtPermission> = {}
    const ipc = {
      handle: () => {
        throw new Error('second handler')
      }
    }
    const deps = { mainContents: () => bmtMain, rendererBase: () => BMT_BASE }
    expect(() => installBenchMedia(bmtFakeSession(order, kept) as never, ipc, deps)).toThrow(
      'second handler'
    )
    expect(order).toEqual(['request', 'check'])
    expect(typeof kept.request).toBe('function')
    expect(typeof kept.check).toBe('function')
  })
})

describe('the channel: who may ask', () => {
  const other = { id: 2, mainFrame: bmtMainFrame }
  it.each([
    ['another webContents', { sender: other, senderFrame: bmtMainFrame }],
    ['a sub-frame', { sender: bmtMain, senderFrame: { url: `${BMT_BASE}/#/bench` } }],
    ['a null sender frame', { sender: bmtMain, senderFrame: null }],
    ['a page off the renderer', { sender: bmtMain, senderFrame: bmtMainFrame }]
  ])('refuses %s and reads nothing', async (label, event) => {
    const base = label === 'a page off the renderer' ? 'https://evil.test' : BMT_BASE
    const rig = bmtInstall({ rendererBase: () => base })
    expect(await rig.ask(BMT_SN, event)).toEqual(BMT_REFUSED)
    expect(rig.reader.seen).toEqual([])
  })

  it('refuses every ask when there is no main window', async () => {
    const rig = bmtInstall({ mainContents: () => null })
    expect(await rig.ask(BMT_SN)).toEqual(BMT_REFUSED)
    expect(rig.reader.seen).toEqual([])
  })

  it('answers the gate from the sender, its frame and its URL', () => {
    const deps = { mainContents: () => bmtMain, rendererBase: () => BMT_BASE }
    expect(benchSenderAllowed(bmtOk as never, deps)).toBe(true)
    const gone = {
      sender: bmtMain,
      get senderFrame(): never {
        throw new Error('frame disposed')
      }
    }
    expect(benchSenderAllowed(gone as never, deps)).toBe(false)
  })
})

describe('the channel: platform and input', () => {
  it.each(['darwin', 'win32'] as const)('answers unsupported on %s with no read', async (os) => {
    const rig = bmtInstall({ platform: os })
    expect(await rig.ask(BMT_SN)).toEqual({ ok: false, reason: 'unsupported' })
    expect(rig.reader.seen).toEqual([])
  })

  it.each([
    ['nothing', undefined],
    ['a path', '/etc/passwd'],
    ['a path key', { bindings: [], path: '/etc/passwd' }],
    ['a slash binding', { bindings: ['../../etc'] }],
    ['a non-array', { bindings: 'SN123' }]
  ])('refuses %s with no read', async (_label, input) => {
    const rig = bmtInstall()
    expect(await rig.ask(input)).toEqual(BMT_REFUSED)
    expect(rig.reader.seen).toEqual([])
    expect(rig.warned).toEqual([])
  })
})

describe('the channel: reading and reuse', () => {
  it('answers allowed input with answerOf of the facts', async () => {
    const rig = bmtInstall()
    const facts = await readCameraFacts(bmtReader(), BMT_ROOT)
    expect(await rig.ask(BMT_SN)).toEqual(answerOf(facts, ['SN123']))
    expect(await rig.ask({ bindings: ['port-1-2', 'NOPE'] })).toEqual(
      answerOf(facts, ['port-1-2', 'NOPE'])
    )
    expect(rig.warned).toEqual([])
  })

  it('reuses a read for 500 ms from its start, then reads again', async () => {
    const rig = bmtInstall()
    expect(await rig.ask(BMT_SN)).toEqual(BMT_DESK)
    rig.clock.t += 100
    await rig.ask(BMT_SN)
    expect(rig.reader.reads()).toBe(1)
    rig.clock.t += CP_REUSE_MS
    await rig.ask(BMT_SN)
    expect(rig.reader.reads()).toBe(2)
  })

  it('shares one read between concurrent asks, fresh or not', async () => {
    const rig = bmtInstall()
    const release = rig.reader.hold()
    const asks = [rig.ask(BMT_SN), rig.ask(BMT_SN), rig.ask({ ...BMT_SN, fresh: true })]
    release()
    expect(await Promise.all(asks)).toEqual([BMT_DESK, BMT_DESK, BMT_DESK])
    expect(rig.reader.reads()).toBe(1)
  })

  it('lets a fresh ask reuse a read for 100 ms only', async () => {
    const rig = bmtInstall()
    await rig.ask(BMT_SN)
    rig.clock.t += CP_FRESH_MS / 2
    await rig.ask({ ...BMT_SN, fresh: true })
    expect(rig.reader.reads()).toBe(1)
    rig.clock.t += CP_FRESH_MS
    await rig.ask({ ...BMT_SN, fresh: true })
    expect(rig.reader.reads()).toBe(2)
  })
})

describe('the channel: a read that fails', () => {
  it('answers unreadable, logs the code once, and reads again next time', async () => {
    const rig = bmtInstall()
    rig.reader.failWith(
      Object.assign(new Error(`EACCES ${BMT_ROOT} SN123 1-2`), { code: 'EACCES' })
    )
    expect(await rig.ask(BMT_SN)).toEqual({ ok: false, reason: 'unreadable' })
    expect(rig.warned).toEqual(['[bench] the camera list could not be read (EACCES)'])
    rig.reader.failWith(null)
    expect(await rig.ask(BMT_SN)).toEqual(BMT_DESK)
    expect(rig.reader.reads()).toBe(2)
    expect(rig.warned).toHaveLength(1)
  })

  it.each([
    ['a path-like code', { code: '../x' }],
    ['no code', new Error('/fake/sys/devices SN123')],
    ['a thrown string', 'SN123']
  ])('logs (error) for %s and nothing of the tree', async (_label, err) => {
    const rig = bmtInstall()
    rig.reader.failWith(err)
    expect(await rig.ask(BMT_SN)).toEqual({ ok: false, reason: 'unreadable' })
    expect(rig.warned).toEqual(['[bench] the camera list could not be read (error)'])
    for (const secret of ['SN123', '1-2', BMT_ROOT]) expect(rig.warned[0]).not.toContain(secret)
  })
})

describe('the channel: the ask budget', () => {
  const bmtNames = (from: number, count: number): string[] =>
    Array.from({ length: count }, (_, i) => `guess${from + i}`)

  it('answers 64 distinct bindings a minute, refuses the 65th, and resets after it', async () => {
    const rig = bmtInstall()
    for (const from of [0, 32]) {
      expect(await rig.ask({ bindings: bmtNames(from, 32) })).toMatchObject({ ok: true })
      rig.clock.t += 1_000
    }
    const reads = rig.reader.reads()
    expect(await rig.ask({ bindings: [...bmtNames(0, 31), 'guess64'] })).toEqual(BMT_REFUSED)
    expect(rig.reader.reads()).toBe(reads)
    expect(await rig.ask({ bindings: bmtNames(0, 32) })).toMatchObject({ ok: true })
    expect(await rig.ask({ bindings: bmtNames(16, 32) })).toMatchObject({ ok: true })
    rig.clock.t += CP_ASK_WINDOW_MS
    expect(await rig.ask({ bindings: bmtNames(64, 32) })).toMatchObject({ ok: true })
  })
})

describe('the channel: nothing from the renderer becomes a path', () => {
  it('reads the same fixed paths for hostile bindings as for none', async () => {
    const hostile = ['.', '..', 'port-..', 'port-1-1..', 'class', 'x'.repeat(128)]
    const plain = bmtInstall()
    await plain.ask({ bindings: [] })
    const rig = bmtInstall()
    const answer = await rig.ask({ bindings: hostile }, bmtOk, '/etc/passwd', { path: '/dev' })
    expect(answer).toEqual({ ok: true, cameras: [], unclaimed: 1 })
    expect(rig.reader.seen.every((path) => path.startsWith(BMT_ROOT))).toBe(true)
    expect(new Set(rig.reader.seen)).toEqual(new Set(plain.reader.seen))
  })
})
